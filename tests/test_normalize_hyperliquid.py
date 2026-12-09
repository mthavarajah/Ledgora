"""Pure normalization checks over unmodified responses captured from the real API."""

import json
from datetime import UTC
from decimal import Decimal, localcontext
from pathlib import Path

import pytest

from ledgora_mcp.errors import ProviderError
from ledgora_mcp.models import Provenance
from ledgora_mcp.normalize.hyperliquid import (
    amount,
    decimal,
    ms_time,
    normalize_event,
    positions,
    product,
    spot_assets,
    spot_balances,
)
from ledgora_mcp.rate_limits import hyperliquid_budget

ROOT = Path(__file__).parent / "fixtures/hyperliquid"


def recorded(name):
    return json.loads((ROOT / f"{name}.json").read_text())


def test_real_fill_amounts_fees_and_stable_ids():
    sample = recorded("userFillsByTime")
    meta = recorded("spotMeta")
    catalog = spot_assets(meta["data"])
    source = Provenance.model_validate(sample["provenance"])
    wallet = sample["request"]["user"]
    for row in sample["data"]:
        # Captured strategy fills are default-DEX perps; collateral index is in real metadata.
        collateral = recorded("metaAndAssetCtxs")["data"][0]["collateralToken"]
        quotes = {row["coin"]: catalog[collateral]}
        events, warnings = normalize_event(
            "userFillsByTime", row, wallet, None, source, quotes, {}, set()
        )
        assert not warnings
        assert events[0].type == "perp_fill"
        with localcontext() as context:
            context.prec = 1024
            assert Decimal(events[0].amount.value) == Decimal(row["px"]) * Decimal(row["sz"])
        assert events[0].fee is None
        assert events[0].time.tzinfo == UTC
        assert int(events[0].time.timestamp() * 1000) == row["time"]
        assert events[0].provenance.explorer_url.endswith(row["hash"])
        again, _ = normalize_event("userFillsByTime", row, wallet, None, source, quotes, {}, set())
        assert [e.id for e in events] == [e.id for e in again]
        if Decimal(row["fee"]) != 0:
            assert len(events) == 2 and events[1].type == "fee"
            assert Decimal(events[1].amount.value) == abs(Decimal(row["fee"]))
            assert events[1].details["direction"] == ("in" if Decimal(row["fee"]) < 0 else "out")


def test_real_funding_keeps_sign_in_direction():
    sample = recorded("userFunding")
    source = Provenance.model_validate(sample["provenance"])
    assert sample["data"]
    for row in sample["data"]:
        events, warnings = normalize_event(
            "userFunding", row, sample["request"]["user"], None, source, {}, {}, set()
        )
        assert not warnings and len(events) == 1
        assert events[0].type == "funding"
        number = Decimal(row["delta"]["usdc"])
        assert Decimal(events[0].amount.value) == abs(number)
        assert events[0].details["direction"] == ("in" if number >= 0 else "out")


def test_real_vault_ledger_is_relative_to_queried_wallet():
    sample = recorded("userNonFundingLedgerUpdates")
    source = Provenance.model_validate(sample["provenance"])
    kinds = set()
    for row in sample["data"]:
        events, warnings = normalize_event(
            "userNonFundingLedgerUpdates",
            row,
            sample["request"]["user"],
            None,
            source,
            {},
            {},
            set(),
        )
        assert not warnings
        delta = row["delta"]
        kinds.add(delta["type"])
        if delta["type"] == "vaultDeposit":
            expected = (
                "in" if delta["vault"].lower() == sample["request"]["user"].lower() else "out"
            )
            assert events[0].type == ("deposit" if expected == "in" else "withdrawal")
            assert events[0].details["direction"] == expected
            assert Decimal(events[0].amount.value) == Decimal(delta["usdc"])
        elif delta["type"] == "vaultWithdraw":
            expected = (
                "out" if delta["vault"].lower() == sample["request"]["user"].lower() else "in"
            )
            assert events[0].type == ("withdrawal" if expected == "out" else "deposit")
            assert events[0].details["direction"] == expected
            assert Decimal(events[0].amount.value) == Decimal(delta["netWithdrawnUsd"])
    assert {"vaultDeposit", "vaultWithdraw"} <= kinds


def test_real_positions_and_spot_metadata():
    sample = recorded("clearinghouseState")
    source = Provenance.model_validate(sample["provenance"])
    result = positions(sample["data"], source)
    assert len(result) == len(sample["data"]["assetPositions"]) > 0
    for position, raw in zip(result, sample["data"]["assetPositions"], strict=True):
        assert Decimal(position.size) == Decimal(raw["position"]["szi"])
        assert Decimal(position.unrealized_pnl) == Decimal(raw["position"]["unrealizedPnl"])
    catalog = spot_assets(recorded("spotMeta")["data"])
    assert catalog and all(asset.id.startswith("0x") for asset in catalog.values())
    spot = recorded("spotClearinghouseState")
    balances, warnings = spot_balances(
        sample["request"]["user"],
        None,
        spot["data"],
        catalog,
        Provenance.model_validate(spot["provenance"]),
    )
    assert not warnings
    assert len(balances) == len(spot["data"]["balances"])


@pytest.mark.parametrize("value", [1.2, True, "NaN", "Infinity", "1e999", None])
def test_decimal_validation_rejects_floats_and_nonfinite_inputs(value):
    with pytest.raises(ProviderError):
        decimal(value)


def test_exact_arithmetic_and_milliseconds():
    assert (
        amount(product("0.000000123456789", "99999999999999999999999")).value
        == "12345678899999999.999999876543211"
    )
    assert amount(Decimal("0.00000001"), 8).raw == "1"
    assert ms_time(1700000000123).microsecond == 123000


async def test_weighted_budget_reservation_refunds_without_http_simulation():
    budget = hyperliquid_budget()
    assert budget is hyperliquid_budget()
    before = budget.charged
    reservation = await budget.reserve(120)
    await budget.settle(reservation, 45)
    assert budget.charged - before == 45
    assert sum(entry.weight for entry in budget.entries) <= 1200
    with pytest.raises(ValueError):
        await budget.reserve(1201)
