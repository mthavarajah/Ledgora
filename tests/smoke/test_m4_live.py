"""Actual M4 providers through MCP, never replayed or mocked HTTP."""

import json
import os
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from ledgora_mcp.config import Settings
from ledgora_mcp.models import (
    Activity,
    Balance,
    ChainStatus,
    Page,
    TokenHolder,
    TokenInfo,
    TransactionInfo,
)
from ledgora_mcp.server import create_server

pytestmark = [pytest.mark.live, pytest.mark.m4]


def payload(result):
    assert not result.isError, result.content
    value = json.loads(result.content[0].text)
    assert "error" not in value, value
    return value


@pytest.mark.parametrize("chain", ["near", "tron"])
async def test_m4_core_live(tmp_path, chain):
    addresses = json.loads(os.getenv("SMOKE_ADDRESSES", "{}"))
    address = addresses.get(chain)
    if not address:
        pytest.skip(f"Set SMOKE_ADDRESSES.{chain} for real account reads")
    config = replace(Settings.from_env(), db_path=tmp_path / (chain + ".db"), log_level="WARNING")
    if chain == "tron" and not config.tronscan_api_key:
        pytest.skip("TRONSCAN_API_KEY pending; authenticated balances are not mocked")
    app = create_server(config)
    async with create_connected_server_and_client_session(app) as session:
        saved = payload(
            await session.call_tool(
                "save_wallet", {"label": "public-check", "address": address, "chains": [chain]}
            )
        )
        assert saved["address"] == address
        balance_args = {"wallet": "public-check", "chains": [chain], "limit": 2}
        balances = Page[Balance].model_validate(
            payload(await session.call_tool("get_balances", balance_args))
        )
        assert balances.items and any(r.asset.id == "native" for r in balances.items)
        assert not any("incomplete" in w for w in balances.warnings), balances.warnings
        if balances.next_cursor:
            more = Page[Balance].model_validate(
                payload(
                    await session.call_tool(
                        "get_balances", {**balance_args, "cursor": balances.next_cursor}
                    )
                )
            )
            assert not ({b.asset.id for b in balances.items} & {b.asset.id for b in more.items})
        args = {"wallet": "public-check", "chains": [chain], "start": "90d", "limit": 2}
        activity = Page[Activity].model_validate(
            payload(await session.call_tool("get_activity", args))
        )
        for _ in range(12):
            if activity.items or not activity.next_cursor:
                break
            activity = Page[Activity].model_validate(
                payload(
                    await session.call_tool(
                        "get_activity", {**args, "cursor": activity.next_cursor}
                    )
                )
            )
        assert activity.items, activity.warnings
        assert not any("incomplete" in w for w in activity.warnings), activity.warnings
        assert [r.time for r in activity.items] == sorted(
            (r.time for r in activity.items), reverse=True
        )
        if activity.next_cursor:
            more = Page[Activity].model_validate(
                payload(
                    await session.call_tool(
                        "get_activity", {**args, "cursor": activity.next_cursor}
                    )
                )
            )
            assert not ({r.id for r in activity.items} & {r.id for r in more.items})
            if more.items:
                assert activity.items[-1].time >= more.items[0].time
        hashed = activity.items[0].tx_hash
        for tool in ["get_transaction", "explain_transaction"]:
            tx = TransactionInfo.model_validate(
                payload(await session.call_tool(tool, {"chain": chain, "tx_hash": hashed}))
            )
            assert tx.tx_hash.lower() == hashed.lower() and tx.chain == chain
            if tool == "explain_transaction":
                assert tx.summary
            if chain == "near":
                assert tx.details["receipts"]
            fees = [r for r in tx.movements if r.type == "fee"]
            assert len(fees) <= 1
        status = ChainStatus.model_validate(
            payload(await session.call_tool("get_chain_status", {"chain": chain}))
        )
        assert status.block > 0
        assert abs((datetime.now(UTC) - status.time).total_seconds()) < 3600
        invalid = await session.call_tool("get_transaction", {"chain": chain, "tx_hash": "invalid"})
        assert invalid.isError


@pytest.mark.parametrize("chain", ["near", "tron"])
async def test_m4_token_reads_live(tmp_path, chain):
    tokens = json.loads(os.getenv("M4_SMOKE_TOKENS", "{}"))
    token = tokens.get(chain)
    if not token:
        pytest.skip(f"Set M4_SMOKE_TOKENS.{chain}")
    config = replace(
        Settings.from_env(), db_path=tmp_path / (chain + "-token.db"), log_level="WARNING"
    )
    app = create_server(config)
    async with create_connected_server_and_client_session(app) as session:
        info = TokenInfo.model_validate(
            payload(await session.call_tool("get_token_info", {"chain": chain, "token": token}))
        )
        assert info.asset.chain == chain and info.asset.id
        args = {"chain": chain, "token": token, "limit": 2}
        holders = Page[TokenHolder].model_validate(
            payload(await session.call_tool("get_token_holders", args))
        )
        assert holders.items and holders.items[0].rank == 1
        if holders.next_cursor:
            more = Page[TokenHolder].model_validate(
                payload(
                    await session.call_tool(
                        "get_token_holders", {**args, "cursor": holders.next_cursor}
                    )
                )
            )
            assert not ({r.address for r in holders.items} & {r.address for r in more.items})
            assert more.items[0].rank > holders.items[-1].rank


async def test_tron_public_reads_live(tmp_path):
    address = json.loads(os.getenv("SMOKE_ADDRESSES", "{}")).get("tron")
    if not address:
        pytest.skip("Set SMOKE_ADDRESSES.tron for public transfer reads")
    app = create_server(
        replace(Settings.from_env(), db_path=tmp_path / "tron-public.db", log_level="WARNING")
    )
    async with create_connected_server_and_client_session(app) as session:
        args = {"wallet": address, "chains": ["tron"], "start": "90d", "limit": 2}
        page = Page[Activity].model_validate(payload(await session.call_tool("get_activity", args)))
        for _ in range(8):
            if page.items or not page.next_cursor:
                break
            page = Page[Activity].model_validate(
                payload(
                    await session.call_tool("get_activity", {**args, "cursor": page.next_cursor})
                )
            )
        assert page.items, page.warnings
        incomplete = [w for w in page.warnings if "incomplete" in w]
        if not Settings.from_env().tronscan_api_key:
            assert incomplete and all(
                "tron/tronfees" in w and "missing_api_key" in w for w in incomplete
            ), incomplete
        else:
            assert not incomplete, incomplete
        tx = TransactionInfo.model_validate(
            payload(
                await session.call_tool(
                    "get_transaction", {"chain": "tron", "tx_hash": page.items[0].tx_hash}
                )
            )
        )
        assert tx.chain == "tron" and tx.tx_hash == page.items[0].tx_hash
        assert all(r.status != "success" or tx.status == "success" for r in tx.movements)


async def test_m4_mixed_wallets_live(tmp_path):
    addresses = json.loads(os.getenv("SMOKE_ADDRESSES", "{}"))
    if not Settings.from_env().tronscan_api_key or not all(
        addresses.get(c) for c in ["tron", "near"]
    ):
        pytest.skip("Set TRON and NEAR public accounts with a Tronscan key")
    app = create_server(
        replace(Settings.from_env(), db_path=tmp_path / "mixed.db", log_level="WARNING")
    )
    async with create_connected_server_and_client_session(app) as session:
        for chain in ["tron", "near"]:
            payload(
                await session.call_tool(
                    "save_wallet",
                    {"label": chain + "-public", "address": addresses[chain], "chains": [chain]},
                )
            )
        balances = Page[Balance].model_validate(
            payload(await session.call_tool("get_balances", {"wallet": "all", "limit": 200}))
        )
        assert {"tron", "near"} <= {r.chain for r in balances.items}
        assert not any("incomplete" in w for w in balances.warnings), balances.warnings
        args = {"wallet": "all", "start": "90d", "limit": 4}
        activity = Page[Activity].model_validate(
            payload(await session.call_tool("get_activity", args))
        )
        assert activity.items, activity.warnings
        assert [r.time for r in activity.items] == sorted(
            (r.time for r in activity.items), reverse=True
        )
        assert not any("incomplete" in w for w in activity.warnings), activity.warnings
        if activity.next_cursor:
            more = Page[Activity].model_validate(
                payload(
                    await session.call_tool(
                        "get_activity", {**args, "cursor": activity.next_cursor}
                    )
                )
            )
            assert not ({r.id for r in activity.items} & {r.id for r in more.items})
            if more.items:
                assert activity.items[-1].time >= more.items[0].time
