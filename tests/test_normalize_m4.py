"""Actual recorded M4 data and adversarial validation; no HTTP transport mocks."""

import copy
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ledgora_mcp.errors import ProviderError
from ledgora_mcp.models import Provenance
from ledgora_mcp.normalize import near, tron
from ledgora_mcp.normalize.exact import epoch_time, magnitude

ROOT = Path(__file__).parent / "fixtures"


def fixture(chain, name):
    e = json.loads((ROOT / chain / (name + ".json")).read_text())
    return e["data"], Provenance.model_validate(e["provenance"]), e["request"]


@pytest.mark.parametrize("name", ["trc20", "trc20_usdt"])
def test_tron_recorded_six_and_eighteen_decimal_tokens(name):
    data, p, request = fixture("tron", name)
    rows = [tron.transfer(r, request["address"], p, token=True) for r in data["token_transfers"]]
    rows = [r for r in rows if r]
    assert rows
    assert {r.amount.decimals for r in rows} <= {6, 18}
    for raw, row in zip(data["token_transfers"], rows, strict=True):
        assert row.amount.raw == raw["quant"]
        assert row.asset.id == raw["contract_address"]
        assert row.time == epoch_time(raw["block_ts"], 1000)
        assert row.fee is None


def test_tron_recorded_internal_and_self_transfers():
    data, p, request = fixture("tron", "trx")
    rows = [tron.transfer(r, request["address"], p) for r in data["data"]]
    assert any(r and r.type == "self_transfer" for r in rows)
    assert any(r and r.type in {"internal_in", "internal_out"} for r in rows)
    assert len({r.id for r in rows if r}) == len([r for r in rows if r])


def test_tron_execution_backed_transfers_and_resource_fee():
    tx, p, _ = fixture("tron", "transaction")
    amount = tron.network_fee(tx)
    assert int(amount.raw) == sum(tx["cost"][k] for k in ["fee", "net_fee", "energy_fee"])
    rows = tron.transaction_movements(tx, p)
    assert rows and all(r.status == "success" for r in rows)
    # Failed execution must not turn intended call-data transfers into settled movements.
    failed = copy.deepcopy(tx)
    failed["revert"] = True
    failed["contractRet"] = "REVERT"
    assert all(r.type == "fee" for r in tron.transaction_movements(failed, p))


def test_near_recorded_ft_signs_identity_and_nanoseconds():
    data, p, request = fixture("near", "fts")
    for raw in data["data"]:
        row = near.event(raw, request["address"], p, stream="fts")
        assert row.asset.id == raw["contract_account_id"]
        assert row.amount.raw == str(abs(int(raw["delta_amount"])))
        assert row.time == epoch_time(raw["block_timestamp"], 10**9)
        assert row.details["direction"] == ("out" if int(raw["delta_amount"]) < 0 else "in")


def test_near_actual_receipt_tree_and_fee_stream():
    tx, p, _ = fixture("near", "transaction")
    tx = tx["data"]
    tree, _, _ = fixture("near", "tree")
    events, summaries = near.receipt_tree(tree["data"], tx["transaction_hash"])
    assert len(events) == len(summaries) > 1
    assert len({r["receipt_id"] for r in summaries}) == len(summaries)
    assert all("args" not in summary for summary in summaries)
    flows = []
    for event in events:
        for wallet in {event["predecessor_account_id"], event["receiver_account_id"]}:
            row = near.event(event, wallet, p, stream="receipts")
            if row:
                flows.append(row)
    assert flows
    assert all(int(r.amount.raw) > 0 for r in flows)
    fee = near.event(tx, tx["signer_account_id"], p, stream="txns")
    assert fee.amount.raw == tx["outcomes_agg"]["transaction_fee"]
    assert near.event(tx, tx["receiver_account_id"] + "-not-signer", p, stream="txns") is None


@pytest.mark.parametrize("value", [1.25, float("inf"), True, None])
def test_exact_decimal_paths_reject_floats_and_non_amounts(value):
    with pytest.raises(ProviderError):
        magnitude(value)


def test_integer_epoch_scales_without_float_rounding():
    expected = datetime(2026, 1, 1, tzinfo=UTC)
    seconds = 1767225600
    assert epoch_time(seconds * 1000, 1000) == expected
    assert epoch_time(str(seconds * 10**9 + 123456789), 10**9) == expected.replace(
        microsecond=123456
    )
