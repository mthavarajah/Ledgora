"""Real Solana RPC calls through MCP; credentials and test addresses stay in env."""

import json
import os
from dataclasses import replace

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

pytestmark = [pytest.mark.live, pytest.mark.solana]


def payload(result):
    assert not result.isError, result.content
    value = json.loads(result.content[0].text)
    assert "error" not in value, value
    return value


def settings(tmp_path):
    return replace(Settings.from_env(), db_path=tmp_path / "live.db", log_level="WARNING")


async def test_solana_core_tools_real_rpc(tmp_path):
    wallet = json.loads(os.environ.get("SMOKE_ADDRESSES", "{}")).get("solana")
    if not wallet:
        pytest.skip("Set SMOKE_ADDRESSES with a Solana public account")
    app = create_server(settings(tmp_path))
    mint = os.environ.get("SOLANA_SMOKE_MINT", "So11111111111111111111111111111111111111112")
    async with create_connected_server_and_client_session(app) as session:
        saved = payload(
            await session.call_tool(
                "save_wallet", {"label": "solana-public-check", "address": wallet}
            )
        )
        assert saved["address"] == wallet and "solana" in saved["chains"]
        support = payload(await session.call_tool("list_supported_chains", {}))
        sol = next(r for r in support["items"] if r["chain"] == "solana")
        assert sol["data_tools_implemented"]
        balances = Page[Balance].model_validate(
            payload(
                await session.call_tool(
                    "get_balances",
                    {"wallet": "solana-public-check", "chains": ["sol"], "limit": 200},
                )
            )
        )
        assert balances.items and balances.items[0].wallet == wallet
        assert any(r.asset.id == "native" for r in balances.items)
        assert not any("incomplete" in w for w in balances.warnings)
        arguments = {"wallet": "solana-public-check", "chains": ["sol"], "start": "1d", "limit": 3}
        response = Page[Activity].model_validate(
            payload(await session.call_tool("get_activity", arguments))
        )
        for _ in range(30):
            if response.items or not response.next_cursor:
                break
            response = Page[Activity].model_validate(
                payload(
                    await session.call_tool(
                        "get_activity", {**arguments, "cursor": response.next_cursor}
                    )
                )
            )
        assert response.items, response.warnings
        assert not any("incomplete" in w or "skipped" in w for w in response.warnings)
        assert all(r.wallet == wallet and r.time.tzinfo for r in response.items)
        if response.next_cursor:
            following = Page[Activity].model_validate(
                payload(
                    await session.call_tool(
                        "get_activity", {**arguments, "cursor": response.next_cursor}
                    )
                )
            )
            assert not ({r.id for r in response.items} & {r.id for r in following.items})
            if following.items:
                assert response.items[-1].time >= following.items[0].time
        signature = response.items[0].tx_hash
        for tool in ("get_transaction", "explain_transaction"):
            tx = TransactionInfo.model_validate(
                payload(await session.call_tool(tool, {"chain": "solana", "tx_hash": signature}))
            )
            assert tx.chain == "solana" and tx.tx_hash == signature
            assert tx.fee and tx.provenance.provider == "solana_rpc"
            assert sum(r.type == "fee" for r in tx.movements) == 1
            if tool == "explain_transaction":
                assert tx.summary
        info = TokenInfo.model_validate(
            payload(await session.call_tool("get_token_info", {"chain": "sol", "token": mint}))
        )
        assert info.asset.id == mint and info.supply is not None
        status = ChainStatus.model_validate(
            payload(await session.call_tool("get_chain_status", {"chain": "sol"}))
        )
        assert status.block > 0 and status.time.tzinfo
        invalid = await session.call_tool("get_balances", {"wallet": "invalid", "chains": ["sol"]})
        assert invalid.isError


async def test_solana_top_token_accounts_real_rpc(tmp_path):
    if os.environ.get("RUN_SOLANA_HOLDERS") != "1":
        pytest.skip("Set RUN_SOLANA_HOLDERS=1 with an RPC that permits getTokenLargestAccounts")
    app = create_server(settings(tmp_path))
    mint = os.environ.get("SOLANA_SMOKE_MINT", "So11111111111111111111111111111111111111112")
    async with create_connected_server_and_client_session(app) as session:
        args = {"chain": "sol", "token": mint, "limit": 3}
        first = Page[TokenHolder].model_validate(
            payload(await session.call_tool("get_token_holders", args))
        )
        assert first.items and len(first.items) <= 3
        assert first.items[0].rank == 1
        assert first.warnings
        if first.next_cursor:
            next_page = Page[TokenHolder].model_validate(
                payload(
                    await session.call_tool(
                        "get_token_holders", {**args, "cursor": first.next_cursor}
                    )
                )
            )
            assert not ({r.address for r in first.items} & {r.address for r in next_page.items})
            assert next_page.items[0].rank > first.items[-1].rank
