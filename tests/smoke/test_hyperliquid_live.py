"""Real Hyperliquid endpoints through MCP; no transport or response mocks."""

import json
import os
from datetime import UTC, datetime, timedelta

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from ledgora_mcp.config import Settings
from ledgora_mcp.models import (
    Activity,
    HLAccount,
    HLL1Transaction,
    HLMarket,
    HLOrder,
    Page,
    TransactionInfo,
)
from ledgora_mcp.server import create_server

pytestmark = [pytest.mark.live, pytest.mark.hyperliquid]


def payload(result):
    assert not result.isError, result.content
    data = json.loads(result.content[0].text)
    assert "error" not in data, data
    return data


async def test_hyperliquid_tools_and_auto_wallet_through_real_api(tmp_path):
    configured = json.loads(os.environ.get("SMOKE_ADDRESSES", "{}"))
    wallet = configured.get("hyperliquid")
    if not wallet:
        pytest.skip("Set SMOKE_ADDRESSES with a hyperliquid account to validate real account data")
    app = create_server(
        Settings.from_env({"LEDGORA_DB": str(tmp_path / "live.db"), "LEDGORA_LOG_LEVEL": "WARNING"})
    )
    until = datetime.now(UTC) - timedelta(seconds=1)
    start = (until - timedelta(hours=1)).isoformat()
    end = until.isoformat()
    async with create_connected_server_and_client_session(app) as session:
        tools = {t.name: t for t in (await session.list_tools()).tools}
        assert len(tools) == 67
        assert all(tools[n].annotations.readOnlyHint for n in tools if n.startswith("hl_"))
        market = HLMarket.model_validate(
            payload(await session.call_tool("hl_market", {"coin": "BTC"}))
        )
        assert market.coin == "BTC" and len(market.bids) <= 5 and len(market.asks) <= 5
        assert market.funding_history and market.provenance.provider == "hyperliquid_info"
        accounts = Page[HLAccount].model_validate(
            payload(await session.call_tool("hl_account", {"wallet": wallet}))
        )
        assert len(accounts.items) == 1
        account = accounts.items[0]
        assert account.wallet == wallet.lower()
        assert account.provenance.provider == "hyperliquid_info"
        if account.abstraction in {"unifiedAccount", "portfolioMargin"}:
            assert all(b.asset.id != "perp-account-equity" for b in account.balances)
        orders = Page[HLOrder].model_validate(
            payload(await session.call_tool("hl_open_orders", {"wallet": wallet, "limit": 2}))
        )
        assert len(orders.items) <= 2
        explorer = Page[HLL1Transaction].model_validate(
            payload(await session.call_tool("hl_l1_transactions", {"wallet": wallet, "limit": 2}))
        )
        assert len(explorer.items) <= 2
        assert all(row.provenance.provider == "hyperliquid_explorer" for row in explorer.items)
        if explorer.items:
            tx = TransactionInfo.model_validate(
                payload(
                    await session.call_tool(
                        "get_transaction",
                        {"chain": "hyperliquid", "tx_hash": explorer.items[0].tx_hash},
                    )
                )
            )
            assert tx.chain == "hyperliquid" and tx.tx_hash == explorer.items[0].tx_hash
            assert tx.provenance.provider == "hyperliquid_explorer"
        for tool in ("hl_fills", "hl_funding_payments", "hl_ledger"):
            args = {"wallet": wallet, "start": start, "end": end, "limit": 3}
            response = Page[Activity].model_validate(payload(await session.call_tool(tool, args)))
            pages = []
            for _ in range(8):
                pages.extend(response.items)
                if pages or response.next_cursor is None:
                    break
                response = Page[Activity].model_validate(
                    payload(await session.call_tool(tool, {**args, "cursor": response.next_cursor}))
                )
            assert all(row.chain == "hyperliquid" for row in pages)
            assert not any(
                "interval incomplete" in w or "malformed" in w for w in response.warnings
            )
            if response.next_cursor:
                follow_args = {**args, "cursor": response.next_cursor}
                next_page = Page[Activity].model_validate(
                    payload(await session.call_tool(tool, follow_args))
                )
                assert not (
                    {row.id for row in response.items} & {row.id for row in next_page.items}
                )
                if response.items and next_page.items:
                    assert response.items[-1].time >= next_page.items[0].time
        saved = payload(
            await session.call_tool(
                "save_wallet", {"label": "public-protocol-check", "address": wallet}
            )
        )
        assert "hyperliquid" in saved["chains"]
        balances = payload(
            await session.call_tool(
                "get_balances", {"wallet": "public-protocol-check", "chains": ["hl"], "limit": 200}
            )
        )
        assert {b["asset"]["id"] for b in balances["items"]} == {
            b.asset.id for b in account.balances
        }
        merged_args = {
            "wallet": "public-protocol-check",
            "chains": ["hyperliquid"],
            "start": start,
            "end": end,
            "limit": 5,
        }
        merged = Page[Activity].model_validate(
            payload(await session.call_tool("get_activity", merged_args))
        )
        for _ in range(8):
            if merged.items or not merged.next_cursor:
                break
            merged = Page[Activity].model_validate(
                payload(
                    await session.call_tool(
                        "get_activity", {**merged_args, "cursor": merged.next_cursor}
                    )
                )
            )
        assert [r.time for r in merged.items] == sorted(
            (r.time for r in merged.items), reverse=True
        )
        assert len({r.id for r in merged.items}) == len(merged.items)
        # Both chains below use real keyless endpoints. No missing keyed route is tested.
        cross = payload(
            await session.call_tool(
                "get_balances",
                {
                    "wallet": "public-protocol-check",
                    "chains": ["avalanche", "hyperliquid"],
                    "limit": 200,
                },
            )
        )
        assert {"avalanche", "hyperliquid"} <= {row["chain"] for row in cross["items"]}
        combined_args = {**merged_args, "chains": ["avalanche", "hyperliquid"]}
        combined = Page[Activity].model_validate(
            payload(await session.call_tool("get_activity", combined_args))
        )
        for _ in range(8):
            if combined.items or not combined.next_cursor:
                break
            combined = Page[Activity].model_validate(
                payload(
                    await session.call_tool(
                        "get_activity", {**combined_args, "cursor": combined.next_cursor}
                    )
                )
            )
        assert [r.time for r in combined.items] == sorted(
            (r.time for r in combined.items), reverse=True
        )
        # Real-client input rejection must not need a network request or a key.
        invalid = await session.call_tool("hl_account", {"wallet": "invalid-address"})
        assert invalid.isError
