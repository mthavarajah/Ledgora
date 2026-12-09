"""Exercise raw-query rejection through MCP; the default network guard stays active."""

import json

from mcp.shared.memory import create_connected_server_and_client_session

from ledgora_mcp.config import Settings
from ledgora_mcp.server import create_server


async def test_raw_mcp_rejects_writes_override_fields_and_invalid_identities(tmp_path):
    app = create_server(Settings.from_env({"LEDGORA_DB": str(tmp_path / "raw.db")}))
    bad = [
        ("avalanche", "proxy/eth_sendRawTransaction", {}),
        ("avalanche", "proxy/ethsendrawtransaction", {}),
        ("avalanche", "contract/verifysourcecode", {}),
        ("solana", "sendTransaction", {}),
        ("solana", "requestAirdrop", {}),
        ("hyperliquid", "/exchange", {}),
        ("hyperliquid", "info/order", {}),
        ("tron", "broadcast", {}),
        ("xrpl", "submit", {}),
        ("near", "broadcast_tx_commit", {}),
        ("avalanche", "proxy/eth_blockNumber", {"url": "https://example.invalid"}),
        ("avalanche", "account/balance", {"address": "invalid"}),
        ("solana", "getBalance", {"address": "invalid"}),
        ("hyperliquid", "info/clearinghouseState", {"user": "invalid"}),
        ("tron", "trx", {"address": "invalid"}),
        ("xrpl", "account", {"address": "invalid"}),
        ("near", "balance", {"address": "../invalid"}),
        ("near", "balance", {"address": "wrap.near", "Authorization": "fake-secret"}),
        ("coinmarketcap", "/v1/exchange/order", {}),
        ("defillama", "https://example.invalid/protocols", {}),
    ]
    async with create_connected_server_and_client_session(app) as session:
        tools = {t.name: t for t in (await session.list_tools()).tools}
        assert tools["raw_query"].annotations.readOnlyHint
        for chain, operation, params in bad:
            result = await session.call_tool(
                "raw_query", {"chain": chain, "operation": operation, "params": params}
            )
            assert result.isError, (chain, operation, result)
        result = await session.call_tool(
            "raw_query", {"chain": "defillama", "operation": "/api/hacks", "params": {}}
        )
        assert not result.isError
        assert json.loads(result.content[0].text)["error"] == "unsupported_on_current_plan"
        result = await session.call_tool(
            "raw_query",
            {
                "chain": "tron",
                "operation": "account",
                "params": {"address": "TU3kjFuhtEo42tsCBtfYUAZxoqQ4yuSLQ5"},
            },
        )
        assert json.loads(result.content[0].text)["error"] == "missing_api_key"
