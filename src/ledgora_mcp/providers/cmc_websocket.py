"""Bounded read-only CMC market subscriptions, disabled unless explicitly enabled."""

import asyncio
import json
import time
from datetime import UTC, datetime

from pydantic import JsonValue
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus, WebSocketException

from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import JSON, integer, obj
from ledgora_mcp.models import DataReport, Provenance, Quote
from ledgora_mcp.normalize.defillama import decimal_text
from ledgora_mcp.providers.coinmarketcap import CoinMarketCap, period

CHANNEL = "market@crypto_latest_price"


def normalize_frame(data: JsonValue, allowed: set[int]) -> Quote | None:
    root = obj(data)
    if root.get("type") == "error":
        raise ProviderError(
            "unsupported_on_current_plan",
            "CMC WebSocket rejected the subscription",
            "coinmarketcap",
        )
    if root.get("type") != "data":
        return None
    if root.get("channel") != CHANNEL:
        raise ProviderError("invalid_response", "Unexpected WebSocket channel")
    item = obj(root.get("data"))
    cid = integer(item.get("cid"))
    if cid not in allowed:
        raise ProviderError("invalid_response", "Unrequested WebSocket asset")
    price = decimal_text(item.get("p"))
    from decimal import Decimal

    if Decimal(price) <= 0:
        raise ProviderError("invalid_response", "Nonpositive WebSocket price")
    timestamp = integer(root.get("ts"))
    try:
        when = datetime.fromtimestamp(timestamp // 1000, UTC).replace(
            microsecond=(timestamp % 1000) * 1000
        )
    except (ValueError, OverflowError, OSError):
        raise ProviderError("invalid_response", "Invalid WebSocket timestamp") from None
    provenance = Provenance(
        provider="coinmarketcap",
        endpoint="WS /v1 channel=" + CHANNEL,
        fetched_at=datetime.now(UTC),
        explorer_url=None,
    )
    return Quote(
        asset_id="cmc:" + str(cid),
        symbol=None,
        name=None,
        price_usd=price,
        market_cap_usd=decimal_text(item["mc"]) if item.get("mc") is not None else None,
        volume_24h_usd=decimal_text(item["vu"]) if item.get("vu") is not None else None,
        change_pct={
            k[1:]: decimal_text(item[k])
            for k in ["p24h", "p7d", "p30d", "p60d", "p1y", "pytd"]
            if item.get(k) is not None
        },
        rank=None,
        as_of=when,
        provenance=provenance,
    )


class CMCStream:
    def __init__(self, cmc: CoinMarketCap) -> None:
        self.cmc = cmc

    async def sample(self, cmc_ids: list[int], seconds: int, max_updates: int) -> DataReport:
        if not 1 <= len(cmc_ids) <= 20 or any(type(i) is not int or i <= 0 for i in cmc_ids):
            raise ValueError("Provide 1–20 positive numeric CMC ids")
        if (
            type(seconds) is not int
            or not 1 <= seconds <= 20
            or type(max_updates) is not int
            or not 1 <= max_updates <= 200
        ):
            raise ValueError("Streams are bounded to 1–20 seconds and 1–200 updates")
        if not self.cmc.key or not self.cmc.settings.cmc_websocket_enabled:
            raise ProviderError(
                "unsupported_on_current_plan",
                "CMC Startup+ key and LEDGORA_CMC_WEBSOCKET=1 required",
                "coinmarketcap",
            )
        await self.cmc.ensure_usage()
        lease = await self.cmc.store.stream_lease(self.cmc.scope, int(time.time()))
        if lease is None:
            raise ProviderError("stream_busy", "Another bounded stream is using this provider key")
        quotes: dict[str, Quote] = {}
        updates = 0
        try:
            # Keep a conservative whole-credit envelope, even on timeout/disconnect. The
            # 20-ID/20s subscription is at most ~100 price frames at the documented rate.
            # Reserve 10 credits (400 messages), including control frames and shutdown slack.
            await self.cmc.store.reserve_credits(self.cmc.scope, period(), 10, self.cmc.ceiling)
            async with connect(
                self.cmc.settings.api_endpoints.url("CMC_WEBSOCKET_URL"),
                additional_headers={"X-CMC_PRO_API_KEY": self.cmc.key},
                open_timeout=5,
                close_timeout=1,
                max_size=65536,
                max_queue=1,
                ping_interval=None,
                proxy=None,
            ) as socket:
                await socket.send(
                    json.dumps(
                        {
                            "id": 1,
                            "method": "subscribe",
                            "channel": CHANNEL,
                            "params": {"crypto_ids": list(dict.fromkeys(cmc_ids))},
                        }
                    )
                )
                deadline = time.monotonic() + seconds
                frames = 0
                while updates < max_updates and frames < 200:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    try:
                        message = await asyncio.wait_for(socket.recv(), timeout=remaining)
                    except TimeoutError:
                        break
                    frames += 1
                    data = JSON.validate_python(json.loads(message, parse_float=str))
                    quote = normalize_frame(data, set(cmc_ids))
                    if quote:
                        quotes[quote.asset_id] = quote
                        updates += 1
        except InvalidStatus as error:
            raise ProviderError(
                "unsupported_on_current_plan"
                if error.response.status_code in {401, 403}
                else "provider_unavailable",
                "CMC rejected WebSocket access; a Startup+ plan is required",
                "coinmarketcap",
            ) from None
        except (WebSocketException, OSError, ValueError, TimeoutError):
            raise ProviderError(
                "provider_unavailable",
                "CMC stream could not be completed; budget reservation retained",
                "coinmarketcap",
            ) from None
        finally:
            await self.cmc.store.release_stream(self.cmc.scope, lease)
        return DataReport(
            entity="bounded_market_stream",
            quotes=list(quotes.values()),
            provenance=[q.provenance for q in quotes.values()],
            statistics={"updates": str(updates)},
            credits_used=10,
            credits_estimated=True,
            credit_budget_used=await self.cmc.store.credit_used(self.cmc.scope, period()),
            warnings=[
                "Bounded WebSocket sample; gaps/reconnect backfill are not inferred",
                "Budget charged a conservative 10-credit envelope, not a reported actual charge",
            ],
        )
