"""Normalize actual captured RPC responses without an HTTP mock or replay server."""

import json
from collections import defaultdict
from datetime import UTC
from pathlib import Path

import pytest

from ledgora_mcp.models import Provenance
from ledgora_mcp.normalize import solana
from ledgora_mcp.providers.solana_rpc import TOKEN_2022_PROGRAM

FIXTURES = Path(__file__).parent / "fixtures" / "solana"
TRANSACTIONS = sorted(p.name for p in FIXTURES.glob("transaction*.json"))


def captured(name):
    return json.loads((FIXTURES / name).read_text())


@pytest.mark.parametrize("name", TRANSACTIONS)
def test_real_transaction_deltas_and_exact_fees(name):
    envelope = captured(name)
    tx = envelope["data"]
    meta = tx["meta"]
    keys = solana.keys(tx)
    wallets = set(keys) | set(solana.token_owners(meta, keys).values())
    all_rows = []
    for wallet in wallets:
        rows, warnings = solana.movements(
            tx,
            envelope["request"]["address"],
            wallet,
            Provenance.model_validate(envelope["provenance"]),
        )
        all_rows.extend(rows)
        assert warnings  # Net changes explicitly identify rent/trace limitations.
        assert all(r.time.tzinfo == UTC and r.block == tx["slot"] for r in rows)
        assert all(r.fee is None and r.provenance.explorer_url for r in rows)
        assert all(isinstance(r.amount.value, str) for r in rows)
        fees = [r for r in rows if r.type == "fee"]
        assert len(fees) == (1 if wallet == keys[0] and meta["fee"] else 0)
        if fees:
            assert fees[0].amount.raw == str(meta["fee"])
        if meta["err"] is not None:
            assert all(r.type == "fee" and r.status == "failed" for r in rows)
            continue
        if wallet in keys:
            i = keys.index(wallet)
            delta = meta["postBalances"][i] - meta["preBalances"][i]
            if wallet == keys[0]:
                delta += meta["fee"]
            native = [
                r for r in rows if r.asset.id == "native" and r.type not in {"fee", "self_transfer"}
            ]
            assert (
                sum(
                    int(r.amount.raw) * (-1 if r.details["direction"] == "out" else 1)
                    for r in native
                )
                == delta
            )
        expected = defaultdict(int)
        for field, sign in (("preTokenBalances", -1), ("postTokenBalances", 1)):
            for token in meta.get(field, []):
                if token.get("owner") == wallet:
                    expected[token["mint"]] += sign * int(token["uiTokenAmount"]["amount"])
        actual = defaultdict(int)
        for r in rows:
            if r.asset.kind == "fungible" and r.type != "self_transfer":
                actual[r.asset.id] += int(r.amount.raw) * (
                    -1 if r.details["direction"] == "out" else 1
                )
        assert {k: v for k, v in expected.items() if v} == dict(actual)
    assert len({r.id for r in all_rows}) == len(all_rows)


def test_real_token2022_holdings_aggregate_by_mint():
    envelope = captured("tokens2022.json")
    wallet = envelope["request"]["address"]
    rows = solana.balances(
        envelope["data"],
        wallet,
        "public-account",
        Provenance.model_validate(envelope["provenance"]),
    )
    assert envelope["request"]["program"] == TOKEN_2022_PROGRAM
    expected = defaultdict(int)
    for item in envelope["data"]["value"]:
        info = item["account"]["data"]["parsed"]["info"]
        expected[info["mint"]] += int(info["tokenAmount"]["amount"])
    assert {r.asset.id: int(r.amount.raw) for r in rows} == {m: v for m, v in expected.items() if v}
    assert all(r.asset.symbol is None and r.wallet == wallet for r in rows)


def test_real_solana_variants_are_present():
    transactions = [captured(name)["data"] for name in TRANSACTIONS]
    assert {t["version"] for t in transactions} >= {"legacy", 0, 1}
    assert any(t["meta"]["err"] is not None for t in transactions)
    assert any(
        any(
            b.get("programId") == TOKEN_2022_PROGRAM for b in t["meta"].get("postTokenBalances", [])
        )
        for t in transactions
    )


def test_saved_counterparty_labels_on_real_movements():
    for name in TRANSACTIONS:
        envelope = captured(name)
        tx = envelope["data"]
        if tx["meta"]["err"]:
            continue
        for transfer in solana.parsed_transfers(tx):
            rows, _ = solana.movements(
                tx,
                envelope["request"]["address"],
                transfer.source,
                Provenance.model_validate(envelope["provenance"]),
                labels={transfer.destination: "saved-counterparty"},
                saved={transfer.destination},
            )
            matches = [r for r in rows if r.counterparty == transfer.destination]
            if matches:
                assert all(
                    r.is_internal and r.counterparty_label == "saved-counterparty" for r in matches
                )
                return
    pytest.fail("Recorded transactions need an attributable real counterparty")
