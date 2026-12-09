"""Shared HTTP, process-level throttling, safe retries, logging and SQLite caching."""

import asyncio
import hashlib
import json
import logging
import math
import time
import traceback
import weakref
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Literal

import httpx
from pydantic import JsonValue
from tenacity import AsyncRetrying, RetryCallState, retry_if_exception_type, stop_after_attempt
from tenacity.wait import wait_random_exponential

from ledgora_mcp import __version__
from ledgora_mcp.errors import ProviderError, RetryableError
from ledgora_mcp.json_types import JSON, obj, text
from ledgora_mcp.rate_limits import hyperliquid_budget
from ledgora_mcp.safety import redact_text
from ledgora_mcp.store import Store


class RedactSecrets(logging.Filter):
    def __init__(self, secrets: tuple[str, ...] = ()) -> None:
        super().__init__()
        self.secrets = tuple(s for s in secrets if s)

    def filter(self, record: logging.LogRecord) -> bool:
        message = redact_text(record.getMessage(), self.secrets)
        if record.exc_info:
            record.exc_text = redact_text(
                "".join(traceback.format_exception(*record.exc_info)), self.secrets
            )
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = redact_text(record.exc_text, self.secrets)
        if record.stack_info:
            record.stack_info = redact_text(record.stack_info, self.secrets)
        record.msg, record.args = message, ()

        return True


def configure_logging(level: str, secrets: tuple[str, ...]) -> None:
    logging.basicConfig(level=level)
    logging.getLogger().setLevel(level)
    for handler in logging.getLogger().handlers:
        handler.addFilter(RedactSecrets(secrets))
    # httpcore DEBUG can include transport internals. Request URLs contain provider keys.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


class TokenBucket:
    def __init__(
        self, rate: float, daily_cap: int | None = None, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.rate = rate
        self.daily_cap = daily_cap
        self.clock = clock
        self.tokens = 1.0
        self.updated = clock()
        self.day = int(time.time()) // 86400
        self.used = 0
        self.lock = asyncio.Lock()

    async def acquire(self) -> None:
        while True:
            async with self.lock:
                now = self.clock()
                self.tokens = min(1.0, self.tokens + (now - self.updated) * self.rate)
                self.updated = now
                day = int(time.time()) // 86400
                if day != self.day:
                    self.day, self.used = day, 0
                if self.daily_cap is not None and self.used >= self.daily_cap:
                    raise ProviderError(
                        "quota_exhausted", "Local provider daily request budget exhausted"
                    )
                if self.tokens >= 1:
                    self.tokens -= 1
                    self.used += 1
                    return
                delay = (1 - self.tokens) / self.rate
            await asyncio.sleep(delay)


# A running server has one event loop. Weak loop keys avoid retaining closed test loops.
_BUCKETS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, TokenBucket]] = (
    weakref.WeakKeyDictionary()
)


def provider_bucket(provider: str, rate_override: float | None = None) -> TokenBucket:
    buckets = _BUCKETS.setdefault(asyncio.get_running_loop(), {})
    rate, daily = {
        "etherscan_v2": (3, 100000),
        "blockscout": (5, None),
        "routescan": (2, 10000),
        "solana_rpc": (2, None),
        "tronscan": (5, None),
        "nearblocks": (0.1, None),
        "blockchain_com": (1, None),
        "defillama": (1, None),
        "defillama_pro": (1, None),
        "coinmarketcap": (50 / 60, None),
        "coinmarketcap_keyless": (1, None),
    }[provider]
    selected_rate = rate_override if rate_override is not None else rate
    bucket = buckets.setdefault(provider, TokenBucket(selected_rate, daily))
    bucket.rate = min(bucket.rate, selected_rate)
    return bucket


def cache_key(provider: str, chain: str, operation: str, params: dict[str, JsonValue]) -> str:
    secret_names = {"apikey", "api_key", "token", "authorization", "x-api-key", "cmc_pro_api_key"}
    safe = {k: v for k, v in params.items() if k.lower() not in secret_names}
    material = json.dumps([provider, chain, operation, safe], sort_keys=True, separators=(",", ":"))
    return "http:" + hashlib.sha256(material.encode()).hexdigest()


def retry_after(response: httpx.Response) -> float | None:
    header = response.headers.get("Retry-After")
    if header is None:
        return None
    try:
        seconds = float(header)
        return max(0.0, seconds) if math.isfinite(seconds) else None
    except ValueError:
        try:
            return max(0.0, parsedate_to_datetime(header).timestamp() - time.time())
        except (ValueError, TypeError, OverflowError):
            return None


_BACKOFF = wait_random_exponential(multiplier=0.5, max=8)


def retry_wait(state: RetryCallState) -> float:
    exception = state.outcome.exception() if state.outcome is not None else None
    if isinstance(exception, RetryableError) and exception.retry_after is not None:
        return exception.retry_after
    return float(_BACKOFF(state))


@dataclass(frozen=True)
class HttpResult:
    data: JsonValue
    fetched_at: datetime


def unwrap(body: JsonValue, provider: str, action: str) -> JsonValue:
    envelope = obj(body)
    result = envelope.get("result")
    message = (text(envelope.get("message")) + " " + text(result)).lower()
    if "error" in envelope and envelope["error"] is not None:
        error = obj(envelope["error"])
        code = error.get("code")
        if isinstance(code, int) and code in {-32005, -32016, 429}:
            raise RetryableError("Provider RPC rate limit reached", provider)
        raise ProviderError(
            "rpc_error", "Provider could not perform this read-only RPC call", provider
        )
    if str(envelope.get("status", "1")) == "0":
        if any(
            phrase in message
            for phrase in ("no transactions found", "no records found", "no logs found")
        ):
            return []
        if "rate limit" in message and "community free api limit" not in message:
            raise RetryableError("Provider rate limit reached", provider)
        if any(
            phrase in message
            for phrase in (
                "free api access",
                "pro endpoint",
                "paid plan",
                "upgrade your",
                "community free api limit",
            )
        ):
            raise ProviderError(
                "unsupported_on_current_plan", "Provider plan does not support this read", provider
            )
        if "invalid api key" in message or "missing api key" in message:
            raise ProviderError(
                "invalid_api_key", "Provider rejected the configured API key", provider
            )
        if "not verified" in message:
            raise ProviderError(
                "contract_not_verified", "Contract source code is not verified", provider
            )
        if "window" in message or "smaller result" in message or "query timeout" in message:
            raise ProviderError("result_window_exceeded", "Use a smaller block range", provider)
        raise ProviderError("provider_error", "Provider rejected this read-only request", provider)
    if "result" not in envelope:
        raise ProviderError("invalid_response", "Provider response has no result", provider)
    return result


class ProviderHTTP:
    def __init__(self, provider: str, store: Store, *, rate: float | None = None) -> None:
        self.provider = provider
        self.rate = rate
        self.store = store
        self.client = httpx.AsyncClient(
            timeout=20, follow_redirects=False, headers={"User-Agent": f"Ledgora/{__version__}"}
        )

    async def close(self) -> None:
        await self.client.aclose()

    async def request(
        self,
        chain: str,
        operation: str,
        url: str,
        params: dict[str, str],
        body: dict[str, JsonValue] | None = None,
        headers: dict[str, str] | None = None,
        ttl: int = 30,
        mode: Literal["envelope", "rest"] = "envelope",
        reserve_weight: int | None = None,
        actual_weight: Callable[[JsonValue], int] | None = None,
        exact_numbers: bool = False,
        validate_response: Callable[[JsonValue], None] | None = None,
        cache_ttl: Callable[[JsonValue], int] | None = None,
        before_attempt: Callable[[], Awaitable[None]] | None = None,
        observe_response: Callable[[int, JsonValue], Awaitable[None]] | None = None,
        validate_http: Callable[[int, JsonValue], None] | None = None,
    ) -> HttpResult:
        material: dict[str, JsonValue] = dict(params)
        if body is not None:
            material["body"] = body
        key = cache_key(self.provider, chain, operation, material)
        cached = await self.store.cache_get(key, int(time.time()))
        if cached is not None:
            value = obj(JSON.validate_json(cached))
            return HttpResult(value["data"], datetime.fromisoformat(text(value["fetched_at"])))
        result: JsonValue = None
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(4),
            retry=retry_if_exception_type(RetryableError),
            wait=retry_wait,
            reraise=True,
        ):
            with attempt:
                if before_attempt is not None:
                    await before_attempt()
                reservation = None
                if reserve_weight is None:
                    await provider_bucket(self.provider, self.rate).acquire()
                else:
                    reservation = await hyperliquid_budget().reserve(reserve_weight)
                try:
                    if body is None:
                        response = await self.client.get(url, params=params, headers=headers)
                    else:
                        response = await self.client.post(
                            url, json=body, params=params, headers=headers
                        )
                except httpx.RequestError:
                    raise RetryableError(
                        "Provider request timed out or could not connect", self.provider
                    ) from None
                if observe_response is not None or validate_http is not None:
                    try:
                        observed = JSON.validate_python(
                            json.loads(response.content, parse_float=str)
                        )
                    except ValueError:
                        observed = None
                    if observe_response is not None:
                        await observe_response(response.status_code, observed)
                    if validate_http is not None:
                        validate_http(response.status_code, observed)
                if response.status_code == 429 or response.status_code >= 500:
                    raise RetryableError(
                        "Provider is temporarily unavailable", self.provider, retry_after(response)
                    )
                if response.status_code in {401, 402, 403}:
                    raise ProviderError(
                        "unsupported_on_current_plan",
                        "Provider denied this key or plan",
                        self.provider,
                    )
                if response.status_code >= 300:
                    raise ProviderError(
                        "provider_error",
                        "Provider returned an unsuccessful HTTP response",
                        self.provider,
                    )
                try:
                    data = (
                        JSON.validate_python(json.loads(response.content, parse_float=str))
                        if exact_numbers
                        else JSON.validate_json(response.content)
                    )
                    result = data if mode == "rest" else unwrap(data, self.provider, operation)
                    if validate_response is not None:
                        validate_response(result)
                    if reservation is not None and actual_weight is not None:
                        await hyperliquid_budget().settle(reservation, actual_weight(result))
                except ValueError:
                    raise ProviderError(
                        "invalid_response", "Provider returned invalid JSON", self.provider
                    ) from None
        fetched = datetime.now(UTC)
        effective_ttl = cache_ttl(result) if cache_ttl is not None else ttl
        if type(effective_ttl) is not int or not 0 <= effective_ttl <= 30 * 86400:
            raise ValueError("Cache TTL must be within 0–30 days")
        if result is not None and effective_ttl > 0:
            await self.store.cache_put(
                key,
                json.dumps({"data": result, "fetched_at": fetched.isoformat()}),
                int(time.time()) + effective_ttl,
            )
        return HttpResult(result, fetched)
