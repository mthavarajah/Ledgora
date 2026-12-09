"""DefiLlama fixed free/pro routes, exact JSON values and explicit plan errors."""

import re

from pydantic import JsonValue

from ledgora_mcp.config import Settings
from ledgora_mcp.endpoints import API_DEFAULTS
from ledgora_mcp.errors import ProviderError
from ledgora_mcp.http import ProviderHTTP
from ledgora_mcp.models import Provenance
from ledgora_mcp.providers.etherscan_compat import RawResult
from ledgora_mcp.providers.market_contracts import endpoint, parameters, query_strings
from ledgora_mcp.store import Store


class DefiLlama:
    def __init__(self, settings: Settings, store: Store) -> None:
        self.endpoints = settings.api_endpoints
        self.key = settings.defillama_api_key
        self.http = ProviderHTTP("defillama_pro" if self.key else "defillama", store)

    async def close(self) -> None:
        await self.http.close()

    async def query(self, path: str, params: dict[str, JsonValue] | None = None) -> RawResult:
        template, spec = endpoint("defillama", path)
        supplied = dict(params or {})
        fields = spec.get("fields") or {}
        if isinstance(fields, dict):
            for flag in ["excludeTotalDataChart", "excludeTotalDataChartBreakdown"]:
                if flag in fields:
                    supplied.setdefault(flag, True)
        parameters(spec, supplied)
        if (
            supplied.get("dataType") is not None
            and ("/fees" in path or "/fees/" in path)
            and supplied["dataType"]
            not in {
                "dailyFees",
                "dailyRevenue",
                "dailySupplySideRevenue",
                "dailyHoldersRevenue",
                "dailyProtocolRevenue",
            }
        ):
            raise ValueError("Unsupported fee/revenue data type")
        if path.startswith("/chart/"):
            if "start" in supplied and "end" in supplied:
                raise ValueError("DefiLlama chart accepts start or end, not both; use span")
            if "span" not in supplied:
                supplied["span"] = 30
            if not 1 <= int(str(supplied["span"])) <= 2000:
                raise ValueError("DefiLlama price charts are capped at 2000 points")
        if path == "/batchHistorical":
            import json

            data = json.loads(str(supplied.get("coins", "{}")))
            if (
                not isinstance(data, dict)
                or len(data) > 200
                or sum(len(v) if isinstance(v, list) else 10001 for v in data.values()) > 2000
            ):
                raise ValueError("Historical price batches are capped at 200 coins / 2000 points")
            for key, times in data.items():
                if not re.fullmatch(r"[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+", key) or any(
                    type(t) is not int or t < 0 for t in times
                ):
                    raise ValueError("Invalid historical coin/time batch")
        if spec.get("pro_only") is True and not self.key:
            raise ProviderError(
                "unsupported_on_current_plan",
                "Set DEFILLAMA_API_KEY for this Pro-only read",
                "defillama",
            )
        host = str(spec["host"])
        target = path
        if self.key:
            host = self.endpoints.url("DEFILLAMA_PRO_API_URL")
            target = path
            pro_template = str(spec["pro_path"])
            # Prefix mappings from the official free/pro index; path arguments stay validated.
            if pro_template != template:
                target = pro_template.split("{", 1)[0] + path[len(template.split("{", 1)[0]) :]
        roles = {
            API_DEFAULTS[name]: name
            for name in (
                "DEFILLAMA_API_URL",
                "DEFILLAMA_COINS_API_URL",
                "DEFILLAMA_STABLECOINS_API_URL",
                "DEFILLAMA_PRO_API_URL",
            )
        }
        if host not in roles:
            raise ValueError("Unsupported DefiLlama host")
        role = roles[host]
        host = self.endpoints.url(role)
        historical = bool(re.search(r"/prices/historical/|/batchHistorical|/prices/first/", path))
        ttl = (
            30 * 86400
            if historical
            else 604800
            if path == "/v2/chains"
            else 600
            if path in {"/protocols", "/stablecoins", "/stablecoinchains"}
            else 3600
            if "historicalChainTvl" in path or "stablecoincharts" in path
            else 60
        )

        def validate(status: int, data: JsonValue) -> None:
            if status == 402:
                raise ProviderError(
                    "unsupported_on_current_plan",
                    "This DefiLlama endpoint requires Pro access",
                    self.http.provider,
                )
            if isinstance(data, dict) and data.get("error"):
                message = str(data["error"]).lower()
                if "key" in message:
                    raise ProviderError(
                        "invalid_api_key",
                        "DefiLlama rejected the configured API key",
                        self.http.provider,
                    )
                if status < 500:
                    raise ProviderError(
                        "provider_error", "DefiLlama rejected this read", self.http.provider
                    )

        result = await self.http.request(
            "defillama",
            path,
            host + target,
            query_strings(supplied),
            headers={"x-api-key": self.key} if self.key else {},
            mode="rest",
            exact_numbers=True,
            ttl=ttl,
            validate_http=validate,
        )
        return RawResult(
            result.data,
            Provenance(
                provider=self.http.provider,
                endpoint="GET " + target,
                fetched_at=result.fetched_at,
                explorer_url=None,
            ),
            [],
        )
