"""Real loopback HTTP/MCP server, plus paid features only when explicitly configured."""

import asyncio
import hashlib
import json
import os
import secrets
import socket
import sys

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

pytestmark = [pytest.mark.live, pytest.mark.m6]


async def test_real_http_server_auth_tools_user_isolation_and_reconnect(tmp_path):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    keys = {user: secrets.token_urlsafe(32) for user in ["alice", "bob"]}
    env = {
        **os.environ,
        "LEDGORA_DB": str(tmp_path / "http-live.db"),
        "LEDGORA_HTTP_HOST": "127.0.0.1",
        "LEDGORA_HTTP_PORT": str(port),
        "LEDGORA_HTTP_PUBLIC_URL": f"http://127.0.0.1:{port}",
        "LEDGORA_HTTP_API_KEYS": json.dumps(
            {u: [hashlib.sha256(k.encode()).hexdigest()] for u, k in keys.items()}
        ),
        "LEDGORA_PRICING": "off",
    }
    for name in ["ISSUER", "INTROSPECTION_URL", "CLIENT_ID", "CLIENT_SECRET"]:
        env["LEDGORA_OAUTH_" + name] = ""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "ledgora_mcp.server",
        "--http",
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    url = env["LEDGORA_HTTP_PUBLIC_URL"]
    existed = False
    try:
        async with httpx.AsyncClient(timeout=5) as probe:
            for _ in range(100):
                try:
                    if (await probe.get(url + "/healthz")).status_code == 200:
                        break
                except httpx.ConnectError:
                    pass
                await asyncio.sleep(0.05)
            else:
                pytest.fail("HTTP server did not become ready")
            assert (await probe.post(url + "/mcp")).status_code == 401
        for user in ["alice", "bob", "alice"]:
            async with httpx.AsyncClient(
                headers={"Authorization": "Bearer " + keys[user]}, timeout=20
            ) as client:
                async with streamable_http_client(url + "/mcp", http_client=client) as (
                    read,
                    write,
                    _,
                ):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        assert len((await session.list_tools()).tools) == 67
                        result = await session.call_tool("list_wallets", {})
                        assert not result.isError
                        records = json.loads(result.content[0].text)["items"]
                        assert len(records) == (1 if user == "alice" and existed else 0)
                        if user == "alice":
                            saved = await session.call_tool(
                                "save_wallet", {"label": "private", "address": "0x" + "ab" * 20}
                            )
                            assert not saved.isError
                            pref = await session.call_tool("set_preferences", {"currency": "CAD"})
                            assert json.loads(pref.content[0].text)["currency"] == "CAD"
                            existed = True
                        else:
                            pref = await session.call_tool("get_preferences", {})
                            assert json.loads(pref.content[0].text)["currency"] == "USD"
    finally:
        process.terminate()
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), 10)
        except TimeoutError:
            process.kill()
            stdout, stderr = await process.communicate()
        output = (stdout + stderr).decode(errors="replace")
        assert all(k not in output for k in keys.values()), "Transport credential leaked to logs"


async def test_cmc_fx_when_configured(tmp_path):
    from ledgora_mcp.config import Settings

    settings = Settings.from_env()
    if not settings.cmc_api_key:
        pytest.skip("CMC key/paid plan will be supplied at the end; no HTTP/WebSocket mocks")
    from ledgora_mcp.providers.coinmarketcap import CoinMarketCap
    from ledgora_mcp.services.currency import CurrencyService
    from ledgora_mcp.store import Store

    async with Store(tmp_path / "paid.db") as store:
        cmc = CoinMarketCap(settings, store)
        try:
            converted = await CurrencyService(cmc).convert("10", "CAD")
            assert converted.currency == "CAD" and converted.value
        finally:
            await cmc.close()


async def test_cmc_websocket_when_configured(tmp_path):
    from ledgora_mcp.config import Settings
    from ledgora_mcp.providers.cmc_websocket import CMCStream
    from ledgora_mcp.providers.coinmarketcap import CoinMarketCap
    from ledgora_mcp.store import Store

    settings = Settings.from_env()
    if not settings.cmc_api_key or not settings.cmc_websocket_enabled:
        pytest.skip("CMC Startup+ key and LEDGORA_CMC_WEBSOCKET=1 required; no stream mocks")
    async with Store(tmp_path / "stream.db") as store:
        cmc = CoinMarketCap(settings, store)
        try:
            sample = await CMCStream(cmc).sample([1027], 20, 1)
            assert sample.quotes and sample.credits_estimated
        finally:
            await cmc.close()
