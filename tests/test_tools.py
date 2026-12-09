"""Exercise actual MCP sessions using in-memory and stdio transports."""

import json
import os
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.memory import create_connected_server_and_client_session

from ledgora_mcp.config import Settings
from ledgora_mcp.models import ChainSupport, Page, Wallet
from ledgora_mcp.server import create_server

ADDRESS = "0x" + "ab" * 20


def data(result):
    assert not result.isError
    return json.loads(result.content[0].text)


async def test_mcp_tool_contracts(tmp_path):
    app = create_server(Settings.from_env({"LEDGORA_DB": str(tmp_path / "tools.db")}))
    async with create_connected_server_and_client_session(app) as session:
        tools = {tool.name: tool for tool in (await session.list_tools()).tools}
        assert set(tools) == {
            "blockchain_address",
            "blockchain_transactions",
            "blockchain_transaction",
            "blockchain_blocks",
            "blockchain_chart",
            "defi_fees",
            "token_unlocks",
            "block_at_time",
            "hl_l1_transactions",
            "explain_transaction",
            "get_balances",
            "list_wallets",
            "defi_chains",
            "market_new_listings",
            "hl_ledger",
            "defi_chain_tvl",
            "stablecoins",
            "defi_volumes",
            "get_chain_status",
            "token_price",
            "market_trending",
            "dex_token",
            "derivatives_liquidations",
            "defi_yields",
            "market_listings",
            "label_address",
            "hl_open_orders",
            "lst_rates",
            "market_sentiment",
            "market_history",
            "save_wallet",
            "hl_account",
            "defi_metric",
            "raw_query",
            "get_preferences",
            "set_preferences",
            "market_stream_quote",
            "defi_borrow_rates",
            "protocol_treasury",
            "remove_wallet",
            "rwa_overview",
            "get_token_holders",
            "etf_flows",
            "token_price_chart",
            "defi_hacks",
            "defi_protocols",
            "hl_funding_payments",
            "perp_funding_rates",
            "market_global",
            "get_provider_status",
            "get_transaction",
            "exchange_info",
            "dex_token_holders",
            "hl_fills",
            "defi_protocol",
            "get_contract",
            "market_index",
            "get_token_info",
            "market_quote",
            "defi_raises",
            "market_asset_info",
            "market_categories",
            "get_activity",
            "dex_pairs",
            "convert_price",
            "list_supported_chains",
            "hl_market",
        }
        assert tools["list_wallets"].annotations.readOnlyHint
        assert not tools["save_wallet"].annotations.readOnlyHint
        assert tools["remove_wallet"].annotations.destructiveHint
        assert tools["get_activity"].annotations.readOnlyHint
        assert tools["get_activity"].annotations.openWorldHint
        saved = data(
            await session.call_tool("save_wallet", {"label": "treasury", "address": ADDRESS})
        )
        assert Wallet.model_validate(saved).chains[-1] == "hyperliquid"
        result = data(await session.call_tool("list_wallets", {}))
        assert Page[Wallet].model_validate(result).items[0].label == "treasury"
        labelled = data(
            await session.call_tool(
                "label_address",
                {
                    "chain": "ETH",
                    "address": ADDRESS,
                    "label": "Local label",
                    "category": "test",
                },
            )
        )
        assert labelled["chain"] == "ethereum"
        chains = data(await session.call_tool("list_supported_chains", {"limit": 5}))
        first = Page[ChainSupport].model_validate(chains)
        assert len(first.items) == 5
        assert first.next_cursor
        next_page = data(
            await session.call_tool(
                "list_supported_chains", {"limit": 5, "cursor": first.next_cursor}
            )
        )
        assert next_page["items"][0]["chain"] == "avalanche"
        invalid = await session.call_tool("save_wallet", {"label": "bad", "address": "no!"})
        assert invalid.isError
        assert (await session.call_tool("list_wallets", {"limit": 201})).isError
        assert data(await session.call_tool("remove_wallet", {"label": "treasury"}))["removed"]
        assert data(await session.call_tool("list_wallets", {}))["items"] == []


async def test_stdio_entrypoint(tmp_path):
    root = Path(__file__).resolve().parents[1]
    params = StdioServerParameters(
        command=str(root / ".venv/bin/ledgora-mcp"),
        args=[],
        cwd=str(tmp_path),
        env={"PATH": os.environ.get("PATH", ""), "LEDGORA_DB": str(tmp_path / "stdio.db")},
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            initialized = await session.initialize()
            assert initialized.serverInfo.name == "Ledgora"
            assert len((await session.list_tools()).tools) == 67
            chains = data(await session.call_tool("list_supported_chains", {}))
            assert len(chains["items"]) == 11
            assert chains["items"][0]["status"] == "unavailable"


async def test_evm_tools_through_mcp_session(tmp_path, respx_mock, fast_http):
    from datetime import UTC, datetime

    from evm_backend import NOW, TX, A, Backend, T, history_row

    backend = Backend()
    backend.history[A, "txlist"] = [history_row(100)]
    respx_mock.route().mock(side_effect=backend)
    app = create_server(
        Settings.from_env(
            {
                "LEDGORA_DB": str(tmp_path / "evm-tools.db"),
                "ETHERSCAN_API_KEY": "test-placeholder",
                "BLOCKSCOUT_API_KEY": "test-placeholder",
            }
        )
    )
    async with create_connected_server_and_client_session(app) as session:
        balances = data(await session.call_tool("get_balances", {"wallet": A, "chains": ["base"]}))
        assert balances["items"][0]["asset"]["kind"] == "native"
        history = data(
            await session.call_tool(
                "get_activity",
                {
                    "wallet": A,
                    "chains": ["base"],
                    "start": datetime.fromtimestamp(NOW, UTC).isoformat(),
                    "end": datetime.fromtimestamp(NOW + 200, UTC).isoformat(),
                },
            )
        )
        assert {r["type"] for r in history["items"]} == {"transfer_out", "fee"}
        transaction = data(
            await session.call_tool("get_transaction", {"chain": "base", "tx_hash": TX})
        )
        assert transaction["status"] == "success" and transaction["summary"] is None
        explanation = data(
            await session.call_tool("explain_transaction", {"chain": "base", "tx_hash": TX})
        )
        assert "paid" in explanation["summary"]
        contract = data(await session.call_tool("get_contract", {"chain": "base", "address": T}))
        assert contract["verified"]
        token = data(await session.call_tool("get_token_info", {"chain": "base", "token": T}))
        assert token["asset"]["decimals"] == 6
        holders = data(await session.call_tool("get_token_holders", {"chain": "base", "token": T}))
        assert len(holders["items"]) == 2
        head = data(await session.call_tool("get_chain_status", {"chain": "base"}))
        assert head["block"] == 100
        unsupported = data(
            await session.call_tool("get_token_holders", {"chain": "bnb", "token": T})
        )
        assert unsupported["error"] == "not_available_on_free_tier"
        assert (
            await session.call_tool("get_transaction", {"chain": "base", "tx_hash": "bad!"})
        ).isError
