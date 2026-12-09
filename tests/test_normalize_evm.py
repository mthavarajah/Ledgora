import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ledgora_mcp.chains import resolve_chain
from ledgora_mcp.models import Provenance
from ledgora_mcp.normalize.evm import SourceRow, normalize_activity

A, B = "0x" + "1" * 40, "0x" + "2" * 40
CASES = json.loads((Path(__file__).parent / "fixtures/evm/scenarios.json").read_text())
PROVENANCE = Provenance(
    provider="etherscan_v2",
    endpoint="account/txlist",
    fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
    explorer_url=None,
)


def normalize(case, chain="ethereum"):
    return normalize_activity(
        resolve_chain(chain),
        A,
        "treasury",
        [SourceRow(s["action"], s["row"], PROVENANCE) for s in CASES[case]],
        {A: "treasury", B: "other saved wallet"},
        {A, B},
    )


def test_native_and_internal_transfers():
    outgoing = normalize("native_out")
    assert outgoing[0].type == "transfer_out"
    assert outgoing[0].amount.value == "1.000000000000000000"
    assert outgoing[0].is_internal
    assert outgoing[0].counterparty_label == "other saved wallet"
    assert outgoing[0].fee is None
    assert outgoing[1].type == "fee"
    assert outgoing[1].amount.raw == "21000000000000"
    assert outgoing[0].provenance.explorer_url.endswith(CASES["native_out"][0]["row"]["hash"])
    incoming = normalize("native_in")
    assert len(incoming) == 1 and incoming[0].type == "transfer_in"
    assert normalize("internal")[0].type == "internal_out"
    assert normalize("internal")[0].details["trace_id"] == "0_1"


def test_failed_transfer_does_not_move_value_and_still_pays_fee():
    rows = normalize("failed")
    assert [r.type for r in rows] == ["contract_call", "fee"]
    assert rows[0].amount.raw == "0"
    assert rows[0].details["attempted_raw"] == "1000000000000000000"
    assert all(r.status == "failed" for r in rows)
    assert rows[1].amount.raw == "21000000000000"


def test_self_transfer_single_effect_and_single_fee():
    rows = normalize("self")
    assert [r.type for r in rows] == ["self_transfer", "fee"]
    assert not rows[0].is_internal


def test_swap_uses_contract_identity_and_exact_decimals():
    rows = normalize("swap")
    swaps = [r for r in rows if r.type == "swap"]
    assert len(swaps) == 2
    assert len({r.details["swap_group"] for r in swaps}) == 1
    assert {r.details["direction"] for r in swaps} == {"in", "out"}
    assert {r.amount.value for r in swaps} == {"1.250000", "2.500000000000000000"}
    assert len({r.asset.id for r in swaps}) == 2
    assert len({r.id for r in rows}) == len(rows)


def test_l2_fees_effective_price_and_no_double_counting():
    rows = normalize("l2_fee", "base")
    fee = next(r for r in rows if r.type == "fee")
    assert fee.amount.raw == "42000000000100"
    assert fee.details["fee_partial"] is False
    assert normalize("native_out", "base")[1].details["fee_partial"] is True
    assert all(r.fee is None for r in rows)


@pytest.mark.parametrize("case,quantity", [("nft", "1"), ("1155", "3")])
def test_nft_quantity_and_identity(case, quantity):
    rows = normalize(case)
    assert rows[0].asset.kind == "nft"
    assert rows[0].amount.value == quantity
    assert rows[0].details["token_id"] in {"123", "42"}


def test_approval_is_not_a_transfer():
    rows = normalize("approval")
    assert rows[0].type == "approval"
    assert rows[0].amount.raw == "0"


def test_official_example_token_transfer_fixture():
    data = json.loads(
        (Path(__file__).parent / "fixtures/etherscan/token_transfer.json").read_text()
    )
    row = data["result"][0]
    normalized = normalize_activity(
        resolve_chain("ethereum"),
        row["to"].lower(),
        None,
        [SourceRow("tokentx", row, PROVENANCE)],
        {},
        set(),
    )
    assert len(normalized) == 1
    assert normalized[0].type == "transfer_in"
    assert normalized[0].asset.id == row["contractAddress"].lower()
    assert normalized[0].amount.raw == row["value"]


def test_recorded_routescan_responses_normalize_without_network():
    root = Path(__file__).parent / "fixtures/routescan"
    for action in ("txlist", "tokentx"):
        recorded = json.loads((root / f"{action}.json").read_text())
        provenance = Provenance.model_validate(recorded["provenance"])
        for row in recorded["data"]:
            wallet = row["to"].lower()
            output = normalize_activity(
                resolve_chain("avalanche"),
                wallet,
                None,
                [SourceRow(action, row, provenance)],
                {},
                set(),
            )
            assert output and output[0].amount.raw == row["value"]
            assert output[0].time.tzinfo == UTC
