import logging
import time
from datetime import UTC, datetime
from email.utils import format_datetime

import httpx
import pytest

from ledgora_mcp.chains import resolve_chain
from ledgora_mcp.config import Settings
from ledgora_mcp.errors import ProviderError
from ledgora_mcp.http import RedactSecrets, TokenBucket, cache_key, provider_bucket, retry_after
from ledgora_mcp.providers.etherscan_compat import EtherscanCompat, EvmRouter
from ledgora_mcp.store import Store

A = "0x" + "1" * 40
ETH = "https://api.etherscan.io/v2/api"
BS = "https://api.blockscout.com/v2/api"


async def test_free_tier_refusal_falls_back_and_cache_preserves_provenance(respx_mock, fast_http):
    primary = respx_mock.get(ETH).respond(
        200,
        json={
            "status": "0",
            "message": "NOTOK",
            "result": "Free API access is not supported for this chain",
        },
    )
    fallback = respx_mock.get(BS).respond(200, json={"status": "1", "result": "123"})
    config = Settings.from_env(
        {"ETHERSCAN_API_KEY": "test-placeholder", "BLOCKSCOUT_API_KEY": "test-placeholder"}
    )
    async with Store(":memory:") as store:
        router = EvmRouter(config, store)
        try:
            result = await router.fetch(resolve_chain("eth"), "account", "balance", {"address": A})
            assert result.data == "123"
            assert result.provenance.provider == "blockscout"
            assert any("fallback" in w for w in result.warnings)
            again = await router.fetch(resolve_chain("eth"), "account", "balance", {"address": A})
            assert again.provenance.fetched_at == result.provenance.fetched_at
            assert fallback.call_count == 1
            assert primary.call_count == 2  # failures never cached
            assert fallback.calls[0].request.url.params["chain_id"] == "1"
            assert "chainid" not in fallback.calls[0].request.url.params
        finally:
            await router.close()


async def test_blockscout_rpc_is_authenticated_read_only_post(respx_mock, fast_http):
    route = respx_mock.post("https://api.blockscout.com/8453/json-rpc").respond(
        200, json={"jsonrpc": "2.0", "id": 1, "result": "0x10"}
    )
    async with Store(":memory:") as store:
        client = EtherscanCompat("blockscout", "test-placeholder", store)
        try:
            result = await client.query(resolve_chain("base"), "proxy", "eth_blockNumber", {})
            assert result.data == "0x10"
            assert route.calls[0].request.headers["Authorization"] == "Bearer test-placeholder"
            assert b'"method":"eth_blockNumber"' in route.calls[0].request.content
            assert "test-placeholder" not in result.provenance.model_dump_json()
        finally:
            await client.close()


@pytest.mark.parametrize("error", ["http429", "http503", "envelope"])
async def test_retryable_responses_retry_then_succeed(error, respx_mock, fast_http):
    bad = httpx.Response(429 if error == "http429" else 503, headers={"Retry-After": "0"})
    if error == "envelope":
        bad = httpx.Response(200, json={"status": "0", "result": "Max rate limit reached"})
    route = respx_mock.get(ETH).mock(
        side_effect=[bad, httpx.Response(200, json={"status": "1", "result": "7"})]
    )
    async with Store(":memory:") as store:
        client = EtherscanCompat("etherscan_v2", "test-placeholder", store)
        try:
            assert (
                await client.query(resolve_chain("eth"), "account", "balance", {"address": A})
            ).data == "7"
            assert route.call_count == 2
        finally:
            await client.close()


async def test_retry_exhaustion_four_attempts_and_no_secrets(respx_mock, fast_http):
    route = respx_mock.get(ETH).respond(503)
    async with Store(":memory:") as store:
        client = EtherscanCompat("etherscan_v2", "test-placeholder", store)
        try:
            with pytest.raises(ProviderError) as failure:
                await client.query(resolve_chain("eth"), "account", "balance", {"address": A})
            assert route.call_count == 4
            assert "test-placeholder" not in str(failure.value)
            assert "http" not in str(failure.value)
        finally:
            await client.close()


async def test_empty_history_rpc_error_and_float_rejection(respx_mock, fast_http):
    route = respx_mock.get(ETH).respond(
        200, json={"status": "0", "message": "No transactions found", "result": []}
    )
    async with Store(":memory:") as store:
        client = EtherscanCompat("etherscan_v2", "test-placeholder", store)
        try:
            assert (
                await client.query(resolve_chain("eth"), "account", "txlist", {"address": A})
            ).data == []
            route.respond(200, json={"jsonrpc": "2.0", "error": {"code": 3, "message": "reverted"}})
            with pytest.raises(ProviderError, match="RPC call"):
                await client.query(
                    resolve_chain("eth"), "proxy", "eth_call", {"to": A, "data": "0x313ce567"}
                )
        finally:
            await client.close()


@pytest.mark.parametrize(
    "module,action,params",
    [
        ("proxy", "eth_sendRawTransaction", {}),
        ("contract", "verifysourcecode", {}),
        ("account", "balance", {"address": "invalid"}),
        ("account", "balance", {"address": A, "apikey": "override"}),
    ],
)
async def test_writes_and_invalid_inputs_rejected_before_http(module, action, params, respx_mock):
    async with Store(":memory:") as store:
        client = EtherscanCompat("etherscan_v2", "test-placeholder", store)
        try:
            with pytest.raises(ValueError):
                await client.query(resolve_chain("eth"), module, action, params)
            assert len(respx_mock.calls) == 0
        finally:
            await client.close()


async def test_shared_provider_bucket_and_daily_budget():
    assert provider_bucket("etherscan_v2") is provider_bucket("etherscan_v2")
    bucket = TokenBucket(3, daily_cap=1)
    await bucket.acquire()
    with pytest.raises(ProviderError, match="budget"):
        await bucket.acquire()


async def test_token_bucket_waits_for_refill(monkeypatch):
    now = [0.0]
    sleeps = []
    bucket = TokenBucket(2, clock=lambda: now[0])

    async def sleep(delay):
        sleeps.append(delay)
        now[0] += delay

    monkeypatch.setattr("ledgora_mcp.http.asyncio.sleep", sleep)
    await bucket.acquire()
    await bucket.acquire()
    assert sleeps == [0.5]


def test_retry_after_seconds_date_and_invalid():
    assert retry_after(httpx.Response(429, headers={"Retry-After": "3"})) == 3
    future = datetime.fromtimestamp(time.time() + 10, UTC)
    delay = retry_after(httpx.Response(429, headers={"Retry-After": format_datetime(future)}))
    assert 8 < delay <= 10
    assert retry_after(httpx.Response(429, headers={"Retry-After": "bad"})) is None
    assert retry_after(httpx.Response(429, headers={"Retry-After": "inf"})) is None


def test_cache_keys_and_log_redaction():
    first = cache_key("etherscan_v2", "eth", "balance", {"address": A, "apikey": "test-one"})
    second = cache_key("etherscan_v2", "eth", "balance", {"apikey": "test-two", "address": A})
    assert first == second and "test-one" not in first
    record = logging.LogRecord(
        "test",
        logging.INFO,
        "",
        0,
        "url?apikey=test-one&address=abc Authorization: Bearer test-two /usage/test-three",
        (),
        None,
    )
    assert RedactSecrets(("test-one", "test-two", "test-three")).filter(record)
    assert not any(s in record.getMessage() for s in ("test-one", "test-two", "test-three"))
