"""Keyless HyperCore reads only. Neither transport can reach /exchange."""

import re

from pydantic import JsonValue

from ledgora_mcp.config import Settings
from ledgora_mcp.errors import ProviderError
from ledgora_mcp.http import ProviderHTTP
from ledgora_mcp.json_types import integer, obj, text
from ledgora_mcp.models import Provenance
from ledgora_mcp.providers.etherscan_compat import RawResult
from ledgora_mcp.safety import validate_address, validate_tx_hash
from ledgora_mcp.store import Store

INFO_READS: dict[str, frozenset[str]] = {
    "clearinghouseState": frozenset({"user", "dex"}),
    "spotClearinghouseState": frozenset({"user"}),
    "userAbstraction": frozenset({"user"}),
    "frontendOpenOrders": frozenset({"user", "dex"}),
    "userFills": frozenset({"user", "aggregateByTime"}),
    "userFillsByTime": frozenset({"user", "startTime", "endTime", "aggregateByTime"}),
    "userFunding": frozenset({"user", "startTime", "endTime"}),
    "userNonFundingLedgerUpdates": frozenset({"user", "startTime", "endTime"}),
    "metaAndAssetCtxs": frozenset({"dex"}),
    "spotMeta": frozenset(),
    "fundingHistory": frozenset({"coin", "startTime", "endTime"}),
    "l2Book": frozenset({"coin"}),
}
EXPLORER_READS = {
    "userDetails": frozenset({"user"}),
    "txDetails": frozenset({"hash"}),
    "blockDetails": frozenset({"height"}),
}
HISTORY_TYPES = frozenset(
    {"userFills", "userFillsByTime", "userFunding", "userNonFundingLedgerUpdates", "fundingHistory"}
)


class HyperliquidClient:
    def __init__(self, store: Store, settings: Settings | None = None) -> None:
        self.endpoints = (settings or Settings()).api_endpoints
        self.info = ProviderHTTP("hyperliquid_info", store)
        self.explorer = ProviderHTTP("hyperliquid_explorer", store)

    async def close(self) -> None:
        await self.info.close()
        await self.explorer.close()

    async def query(
        self,
        operation: str,
        params: dict[str, JsonValue] | None = None,
        *,
        explorer: bool = False,
        ttl: int = 30,
    ) -> RawResult:
        fields = EXPLORER_READS if explorer else INFO_READS
        params = dict(params or {})
        if operation not in fields or set(params) - fields[operation]:
            raise ValueError("Operation or parameters are not allowlisted Hyperliquid reads")
        if "user" in fields[operation]:
            params["user"] = validate_address("hyperliquid", text(params.get("user")))
        if operation == "blockDetails" and "height" not in params:
            raise ValueError("blockDetails requires height")
        if operation in {"l2Book", "fundingHistory"} and "coin" not in params:
            raise ValueError("This market read requires coin")
        if operation == "txDetails":
            params["hash"] = validate_tx_hash("hyperliquid", text(params.get("hash")))
        for key in ("startTime", "endTime", "height"):
            if key in params:
                value = params[key]
                if type(value) is not int or value < 0 or value > 2**63 - 1:
                    raise ValueError("Hyperliquid times and heights must be nonnegative integers")
        if (
            operation
            in {"userFillsByTime", "userFunding", "userNonFundingLedgerUpdates", "fundingHistory"}
            and "startTime" not in params
        ):
            raise ValueError("This Hyperliquid history read requires startTime")
        if "endTime" in params and integer(params["endTime"]) < integer(params["startTime"]):
            raise ValueError("Hyperliquid time range must be ordered")
        for key in ("coin", "dex"):
            if key in params and (
                not isinstance(params[key], str)
                or not re.fullmatch(
                    r"[A-Za-z0-9@+._:/-]{0,64}" if key == "dex" else r"[A-Za-z0-9@+._:/-]{1,64}",
                    text(params[key]),
                )
            ):
                raise ValueError("Invalid Hyperliquid market identifier")
        if "aggregateByTime" in params and type(params["aggregateByTime"]) is not bool:
            raise ValueError("aggregateByTime must be a boolean")
        base = (
            40
            if explorer
            else 2
            if operation in {"clearinghouseState", "spotClearinghouseState", "l2Book"}
            else 20
        )
        # Reserve the documented fill-page surcharge; grouped funding/ledger rows can
        # exceed that count, so settle their exact observed cost before further reads.
        upper = 2000
        reserve = base + (upper + 19) // 20 if operation in HISTORY_TYPES else base

        def actual(data: JsonValue) -> int:
            if isinstance(data, dict) and data.get("type") == "error":
                raise ProviderError(
                    "provider_error", "Hyperliquid rejected this read", http.provider
                )
            if explorer and obj(data).get("type") != operation:
                raise ProviderError("invalid_response", "Unexpected Hyperliquid Explorer envelope")
            count = len(data) if isinstance(data, list) else 0
            if operation in HISTORY_TYPES and count > 20000:
                raise ProviderError(
                    "invalid_response", "Hyperliquid history exceeded its response-cost bound"
                )
            return base + (count + 19) // 20 if operation in HISTORY_TYPES else base

        http = self.explorer if explorer else self.info
        path = "/explorer" if explorer else "/info"
        url = self.endpoints.url(
            "HYPERLIQUID_EXPLORER_API_URL" if explorer else "HYPERLIQUID_API_URL"
        )
        result = await http.request(
            "hyperliquid",
            operation,
            url,
            {},
            body={"type": operation, **params},
            ttl=ttl,
            mode="rest",
            reserve_weight=reserve,
            actual_weight=actual,
        )
        if isinstance(result.data, dict) and result.data.get("type") == "error":
            raise ProviderError("provider_error", "Hyperliquid rejected this read", http.provider)
        if explorer:
            envelope = obj(result.data)
            if envelope.get("type") != operation:
                raise ProviderError("invalid_response", "Unexpected Hyperliquid Explorer envelope")
        tx_hash = text(params.get("hash"))
        return RawResult(
            result.data,
            Provenance(
                provider=http.provider,
                endpoint=f"POST {path} type={operation}",
                fetched_at=result.fetched_at,
                explorer_url=f"https://app.hyperliquid.xyz/explorer/tx/{tx_hash}"
                if tx_hash
                else None,
            ),
        )
