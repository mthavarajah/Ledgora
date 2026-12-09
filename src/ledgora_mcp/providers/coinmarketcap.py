"""Documented CMC reads with persistent atomic credit reservations and exact JSON."""

import asyncio
import hashlib
import math
import time
from datetime import UTC, datetime
from urllib.parse import urlsplit

from pydantic import JsonValue

from ledgora_mcp.config import Settings
from ledgora_mcp.errors import ProviderError
from ledgora_mcp.http import ProviderHTTP
from ledgora_mcp.json_types import integer, obj
from ledgora_mcp.models import Provenance
from ledgora_mcp.providers.etherscan_compat import RawResult
from ledgora_mcp.providers.market_contracts import endpoint, parameters, query_strings
from ledgora_mcp.store import Store

ALIASES = {
    "/v1/simple/price": "/v2/simple/price",
    "/v2/cryptocurrency/ohlcv/historical": "/v5/cryptocurrency/ohlcv/historical",
}


def period() -> str:
    return datetime.now(UTC).strftime("%Y-%m")


def estimate_credits(path: str, params: dict[str, JsonValue]) -> int:
    if path in {"/v1/key/info", "/v1/cryptocurrency/map"}:
        return 0
    assets = max([len(str(params.get(k, "")).split(",")) for k in ["id", "symbol", "slug"]] + [1])
    count = int(str(params.get("count", params.get("limit", 200))))
    return (
        max(1, math.ceil(count * assets / 100))
        if "historical" in path
        else max(1, math.ceil(count / 100))
    )


class CoinMarketCap:
    def __init__(self, settings: Settings, store: Store) -> None:
        self.settings, self.store = settings, store
        self.key = settings.cmc_api_key
        base = settings.cmc_keyless_base.rstrip("/")
        parsed = urlsplit(base)
        if (
            parsed.scheme != "https"
            or parsed.netloc != "pro-api.coinmarketcap.com"
            or parsed.path not in {"/public-api", "/trial-pro-api"}
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "CMC_KEYLESS_BASE must use an official HTTPS public-api/trial-pro-api prefix"
            )
        self.base = settings.api_endpoints.url("CMC_API_URL") if self.key else base
        self.http = ProviderHTTP("coinmarketcap" if self.key else "coinmarketcap_keyless", store)
        self.scope = (
            "cmc:" + hashlib.sha256(self.key.encode()).hexdigest() if self.key else "cmc:keyless"
        )
        self.ceiling = settings.cmc_monthly_credit_cap * 9 // 10
        self.unavailable_until = 0.0
        self._usage_lock = asyncio.Lock()
        self._synced_month: str | None = None
        self._usage_checked_at = 0.0

    async def close(self) -> None:
        await self.http.close()

    async def ensure_usage(self) -> None:
        """Establish remote account usage before REST or WebSocket paid reads."""
        async with self._usage_lock:
            if self._synced_month != period() or time.monotonic() - self._usage_checked_at > 60:
                info = await self.query("/v1/key/info")
                month = obj(obj(obj(info.data).get("data") or {}).get("usage") or {})
                current = obj(month.get("current_month") or {})
                if current.get("credits_used") is None:
                    raise ProviderError(
                        "credit_usage_unavailable",
                        "Cannot establish CMC monthly usage; paid reads paused",
                        self.http.provider,
                    )
                await self.store.credit_floor(
                    self.scope, period(), integer(current["credits_used"])
                )
                self._synced_month = period()
                self._usage_checked_at = time.monotonic()

    async def query(self, path: str, params: dict[str, JsonValue] | None = None) -> RawResult:
        path = ALIASES.get(path, path)
        _, spec = endpoint("coinmarketcap", path)
        if not self.key and spec.get("keyless") is not True:
            raise ProviderError(
                "unsupported_on_current_plan",
                "This CMC endpoint requires a configured CMC_API_KEY",
                self.http.provider,
            )
        supplied = dict(params or {})
        body_mode = spec.get("method") == "POST"
        parameters(spec, supplied, body=body_mode)
        for k in ["limit", "count"]:
            if k in supplied:
                raw = supplied[k]
                if type(raw) is not int and not (isinstance(raw, str) and raw.isdigit()):
                    raise ValueError("CMC counts must be positive integers")
                if not 1 <= int(str(raw)) <= 200:
                    raise ValueError("CMC requests are capped at 200 rows/points")
        for key in ["id", "symbol", "slug", "crypto_id", "crypto_slug", "contract_address"]:
            if key in supplied and len(str(supplied[key]).split(",")) > 20:
                raise ValueError("At most 20 CMC asset identifiers")
        for key in ["convert", "convert_id"]:
            if key in supplied and "," in str(supplied[key]):
                raise ValueError("CMC tools allow one conversion currency per call")
        if "convert_id" not in supplied and "convert" in obj(spec.get("fields") or {}):
            supplied.setdefault("convert", "USD")
        if "limit" in obj(spec.get("fields") or {}):
            supplied.setdefault("limit", 200)
        if "historical" in path and "count" in obj(spec.get("fields") or {}):
            supplied.setdefault("count", 200)
        if "historical" in path and "time_start" in supplied and "time_end" in supplied:
            raise ValueError(
                "CMC history accepts one time boundary plus a bounded count; "
                "filter the range locally"
            )
        if not self.key and self.unavailable_until > time.monotonic():
            raise ProviderError(
                "keyless_unavailable",
                "CMC keyless access was rate-limited; add CMC_API_KEY or retry later",
                self.http.provider,
            )
        if path == "/v1/altcoin-season-index/historical":
            supplied.setdefault("timeframe", "30d")
        estimate = estimate_credits(path, supplied)
        if self.key and estimate:
            await self.ensure_usage()
        reserved: tuple[str, int] | None = None
        observed_credits = 0

        async def before() -> None:
            nonlocal reserved
            month = period()
            await self.store.reserve_credits(self.scope, month, estimate, self.ceiling)
            reserved = (month, estimate)

        async def observe(status: int, data: JsonValue) -> None:
            nonlocal observed_credits, reserved
            if status == 429 and not self.key:
                self.unavailable_until = time.monotonic() + 60
            if isinstance(data, dict) and isinstance(data.get("status"), dict):
                value = obj(data["status"]).get("credit_count")
                if value is not None and reserved is not None:
                    charge = integer(value)
                    await self.store.reconcile_credits(self.scope, reserved[0], reserved[1], charge)
                    observed_credits += charge
                    reserved = None

        def validate(data: JsonValue) -> None:
            root = obj(data)
            status = obj(root.get("status") or {})
            if integer(status.get("error_code", 0)) != 0:
                raise ProviderError(
                    "unsupported_on_current_plan",
                    "CMC rejected this read; check key, plan and endpoint access",
                    self.http.provider,
                )
            if "data" not in root:
                raise ProviderError(
                    "invalid_response", "CMC response has no data", self.http.provider
                )

        def validate_http(status: int, data: JsonValue) -> None:
            if status == 429 and not self.key:
                raise ProviderError(
                    "keyless_unavailable",
                    "CMC anonymous access is rate-limited; retry later or configure a key",
                    self.http.provider,
                )
            if status not in {429} and status < 500 and isinstance(data, dict):
                frame = data.get("status")
                if isinstance(frame, dict) and integer(frame.get("error_code", 0)) != 0:
                    raise ProviderError(
                        "unsupported_on_current_plan"
                        if status in {401, 402, 403}
                        else "invalid_request",
                        "CMC rejected the documented read; check parameters, credentials and plan",
                        self.http.provider,
                    )

        ttl = (
            0
            if path == "/v1/key/info"
            else 604800
            if path in {"/v1/cryptocurrency/map", "/v1/dex/platform/list", "/v4/dex/networks/list"}
            else 30 * 86400
            if "historical" in path
            else 60
        )
        result = await self.http.request(
            "coinmarketcap",
            path,
            self.base + path,
            {} if body_mode else query_strings(supplied),
            body=supplied if body_mode else None,
            headers={"X-CMC_PRO_API_KEY": self.key} if self.key else {},
            ttl=ttl,
            mode="rest",
            exact_numbers=True,
            validate_response=validate,
            before_attempt=before,
            observe_response=observe,
            validate_http=validate_http,
        )
        return RawResult(
            result.data,
            Provenance(
                provider=self.http.provider,
                endpoint=str(spec.get("method", "GET")) + " " + path,
                fetched_at=result.fetched_at,
                explorer_url=None,
            ),
            [],
            observed_credits,
            await self.store.credit_used(self.scope, period()),
        )
