"""Opt-in real stdio MCP and actual Blockchain.com API reads."""

import json
import os
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

pytestmark = [pytest.mark.live, pytest.mark.blockchain]


async def test_blockchain_tools_through_real_stdio(tmp_path):
    root = Path(__file__).parents[2]
    params = StdioServerParameters(
        command=str(root / ".venv/bin/ledgora-mcp"),
        args=["--env-file", str(root / ".env")],
        cwd=str(root),
        env={
            "PATH": os.environ.get("PATH", ""),
            "LEDGORA_DB": str(tmp_path / "live.db"),
            "LEDGORA_LOG_LEVEL": "WARNING",
        },
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            assert init.serverInfo.name == "Ledgora" and init.serverInfo.version == "0.2.0"
            tools = (await session.list_tools()).tools
            assert len(tools) == 67
            for name, args in [
                (
                    "blockchain_address",
                    {"chain": "btc", "address": "1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa"},
                ),
                ("blockchain_address", {"chain": "eth", "address": "0x" + "0" * 40}),
                (
                    "blockchain_transaction",
                    {
                        "chain": "btc",
                        "tx_hash": (
                            "4a5e1e4baab89f3a32518a88c31bc87f618f76673e2cc77ab2127b7afdeda33b"
                        ),
                    },
                ),
            ]:
                result = await session.call_tool(name, args)
                assert not result.isError
                data = json.loads(result.content[0].text)
                assert "error" not in data
                assert data["provenance"][0]["provider"] == "blockchain_com"
                assert data["balances"] or data["transactions"]
            result = await session.call_tool("blockchain_blocks", {"chain": "btc", "limit": 1})
            assert not result.isError
            data = json.loads(result.content[0].text)
            if "error" in data:
                assert data["error"] == "unsupported_on_current_plan"
                assert "blocks" not in data
            else:
                assert data["blocks"]
