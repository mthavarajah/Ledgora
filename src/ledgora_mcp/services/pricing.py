"""Exact USD valuation using explicit asset identities and historical price batches."""

import json
import math
import re
from datetime import UTC, datetime
from decimal import Decimal, localcontext

from pydantic import JsonValue

from ledgora_mcp.chains import resolve_chain
from ledgora_mcp.config import Settings
from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import JSON, obj, text
from ledgora_mcp.models import (
    Activity,
    Asset,
    Balance,
    BlockAtTime,
    DataReport,
    MetricPoint,
    MetricSeries,
    TokenInfo,
    Valuation,
    ValueTotals,
)
from ledgora_mcp.normalize.defillama import quote
from ledgora_mcp.normalize.exact import number
from ledgora_mcp.providers.defillama import DefiLlama
from ledgora_mcp.services.analytics import window
from ledgora_mcp.services.asset_ids import validate_asset
from ledgora_mcp.services.evm_common import parse_time
from ledgora_mcp.services.market import MarketService

HL_USDC = "0x6d1e7cde53ba9467b783cb7c530ce054"  # canonical spotMeta index 0, real capture


def price_key(asset: Asset) -> str | None:
    chain = resolve_chain(asset.chain)
    if chain.family == "hyperliquid":
        if asset.id in {HL_USDC, "funding-denomination:USDC", "ledger-denomination:USDC"}:
            return "coingecko:usd-coin"
        return None
    if asset.kind == "native" and asset.id == "native":
        return chain.native_price_id
    if asset.kind not in {"fungible", "spot"} or not chain.defillama_key:
        return None
    try:
        address = validate_asset(chain.key, asset.id)
    except ValueError:
        return None
    return chain.defillama_key + ":" + address


def item_price_key(item: Balance | Activity) -> str | None:
    if (
        isinstance(item, Activity)
        and item.chain == "hyperliquid"
        and item.details.get("quote_asset_id") == HL_USDC
    ):
        return "coingecko:usd-coin"
    return price_key(item.asset)


def value_at(amount: str, data: dict[str, JsonValue], source: str) -> Valuation:
    from ledgora_mcp.json_types import timestamp

    price = number(data.get("price"))
    if price <= 0:
        raise ProviderError("price_unavailable", "Nonpositive price omitted")
    confidence = data.get("confidence")
    with localcontext() as context:
        context.prec = 1024
        value = format(number(amount) * price, "f")
    return Valuation(
        currency="USD",
        price=format(price, "f"),
        value=value,
        price_source="coinmarketcap" if source == "coinmarketcap" else "defillama",
        price_time=timestamp(data.get("timestamp")),
        confidence=float(str(confidence)) if confidence is not None else None,
    )


def totals(
    items: list[Balance],
    *,
    more: bool,
    warnings: list[str],
    previous: ValueTotals | None = None,
    cumulative: bool = False,
) -> ValueTotals:
    by_chain = {k: Decimal(v) for k, v in previous.by_chain.items()} if previous else {}
    with localcontext() as context:
        context.prec = 1024
        for item in items:
            if item.value:
                by_chain[item.chain] = by_chain.get(item.chain, Decimal(0)) + Decimal(
                    item.value.value
                )
        total = sum(by_chain.values(), Decimal(0))
    priced = sum(item.value is not None for item in items)
    unpriced = len(items) - priced
    if previous:
        priced += previous.priced_items
        unpriced += previous.unpriced_items
    return ValueTotals(
        by_chain={k: format(v, "f") for k, v in by_chain.items()},
        total=format(total, "f"),
        priced_items=priced,
        unpriced_items=unpriced,
        scope="query_so_far" if cumulative else "page",
        complete=not more and not unpriced and not warnings,
    )


class PricingService:
    def __init__(self, settings: Settings, defi: DefiLlama, market: MarketService) -> None:
        self.settings, self.defi, self.market = settings, defi, market
        from ledgora_mcp.services.currency import CurrencyService

        self.currency = CurrencyService(market.client)

    async def token_key(self, token: JsonValue) -> str:
        if isinstance(token, dict) and set(token) == {"chain", "address"}:
            chain = resolve_chain(text(token["chain"]))
            address = validate_asset(chain.key, text(token["address"]))
            key = price_key(
                Asset(
                    chain=chain.key,
                    id=address,
                    kind="native" if address == "native" else "fungible",
                    symbol=None,
                    name=None,
                    decimals=None,
                )
            )
            if not key:
                raise ProviderError(
                    "unresolved_asset", "No verified pricing namespace for this asset"
                )
            return key
        if isinstance(token, str):
            # Already explicit CoinGecko identities are accepted; symbols require CMC resolution.
            if re.fullmatch(r"coingecko:[a-z0-9-]{1,100}", token):
                return token
            info = await self.market.info(token)
            if len(info.assets) == 1:
                reference = info.assets[0]
                keys = set()
                for contract in reference.contracts:
                    try:
                        keys.add(
                            await self.token_key(
                                {"chain": contract.chain, "address": contract.address}
                            )
                        )
                    except (ProviderError, ValueError):
                        continue
                if len(keys) == 1:
                    return keys.pop()
            raise ProviderError(
                "ambiguous_contract", "Specify {chain,address}; symbol does not select a chain"
            )
        raise ValueError(
            "Token must be {chain,address}, an explicit coingecko:id or a CMC symbol/id"
        )

    async def prices(self, tokens: list[JsonValue], at: str | None) -> DataReport:
        if not 1 <= len(tokens) <= 200:
            raise ValueError("Provide 1–200 explicit token identities")
        keys = list(dict.fromkeys([await self.token_key(token) for token in tokens]))
        when = parse_time(at, datetime.now(UTC))
        if when > datetime.now(UTC) or when.year < 1970:
            raise ValueError("Price time must be nonnegative and not in the future")
        path = "/prices/historical/" + str(int(when.timestamp())) if at else "/prices/current"
        result = await self.defi.query(path + "/" + ",".join(keys))
        coins = obj(obj(result.data).get("coins") or {})
        output = DataReport(entity="token_prices", provenance=[result.provenance])
        for key in keys:
            try:
                output.quotes.append(quote(key, obj(coins.get(key) or {}), result.provenance))
            except ProviderError:
                output.warnings.append(key + ": price unavailable; no symbol or peg substituted")
        return output

    async def chart(
        self, token: JsonValue, start: str | None, end: str | None, period: str
    ) -> DataReport:
        key = await self.token_key(token)
        since, until = window(start, end)
        match = re.fullmatch(r"([1-9][0-9]*)([mhdw])", period)
        if not match:
            raise ValueError("Price period must be a positive duration such as 1d")
        seconds = int(match[1]) * {"m": 60, "h": 3600, "d": 86400, "w": 604800}[match[2]]
        span = math.ceil((until - since).total_seconds() / seconds) + 1
        if span > 2000:
            raise ValueError("Price charts are capped at 2000 points; narrow the range")
        result = await self.defi.query(
            "/chart/" + key, {"start": int(since.timestamp()), "span": span, "period": period}
        )
        from ledgora_mcp.json_types import records, timestamp

        coin = obj(obj(obj(result.data).get("coins") or {}).get(key) or {})
        points = [
            MetricPoint(
                time=timestamp(p.get("timestamp")), value=format(number(p.get("price")), "f")
            )
            for p in records(coin.get("prices") or [])
            if since <= timestamp(p.get("timestamp")) <= until
        ]
        return DataReport(
            entity=key,
            series=[
                MetricSeries(
                    metric="price",
                    entity=key,
                    unit="USD",
                    points=points,
                    latest=points[-1] if points else None,
                    changes={},
                    provenance=result.provenance,
                )
            ],
            provenance=[result.provenance],
        )

    async def block(self, chain: str, time: str) -> BlockAtTime:
        from ledgora_mcp.json_types import integer, timestamp

        registry = resolve_chain(chain)
        if registry.family != "evm":
            raise ValueError("DefiLlama block lookup is supported for EVM chains")
        when = parse_time(time, datetime.now(UTC))
        if when > datetime.now(UTC) or when.year < 1970:
            raise ValueError("Block time must be nonnegative and not in the future")
        result = await self.defi.query(
            "/block/" + str(registry.defillama_key) + "/" + str(int(when.timestamp()))
        )
        root = obj(result.data)
        return BlockAtTime(
            chain=registry.key,
            height=integer(root.get("height")),
            time=timestamp(root.get("timestamp")),
            requested_at=when,
            provenance=result.provenance,
        )

    async def cmc_price(self, asset: Asset, at: datetime | None = None) -> dict[str, JsonValue]:
        chain = resolve_chain(asset.chain)
        if chain.family == "hyperliquid":
            if price_key(asset) != "coingecko:usd-coin":
                raise ProviderError(
                    "unresolved_asset",
                    "HyperCore pricing needs a canonical supported token identity",
                )
            identifier, _ = await self.market.resolve("usd-coin")
        elif asset.kind == "native" and chain.native_price_id:
            expected = chain.native_price_id.removeprefix("coingecko:")
            cmc_slug = {
                "binancecoin": "bnb",
                "avalanche-2": "avalanche",
                "polygon-ecosystem-token": "polygon-ecosystem-token",
                "near": "near-protocol",
            }.get(expected, expected)
            identifier, _ = await self.market.resolve(cmc_slug)
        elif asset.kind in {"fungible", "spot"}:
            identifier = await self.market.contract_id(asset.chain, asset.id)
        else:
            raise ProviderError(
                "unresolved_asset", "CMC pricing requires an exact native or contract identity"
            )
        if at:
            result = await self.market.client.query(
                "/v3/cryptocurrency/quotes/historical",
                {"id": identifier, "time_start": at.isoformat(), "count": 1, "interval": "1h"},
            )
            rows = obj(obj(result.data).get("data") or {})
            quotes = rows.get("quotes") or obj(rows.get(identifier) or {}).get("quotes") or []
            from ledgora_mcp.normalize.coinmarketcap import entries

            items = entries(quotes)
            if not items:
                raise ProviderError("price_unavailable", "CMC historical quote unavailable")
            item = items[0]
            usd = obj(obj(item.get("quote") or {}).get("USD") or {})
            when = parse_time(text(item.get("timestamp")), at)
            if abs((when - at).total_seconds()) > 3600:
                raise ProviderError(
                    "price_unavailable", "CMC historical quote is outside the requested hour"
                )
            return {"price": usd.get("price"), "timestamp": int(when.timestamp())}
        result_report = await self.market.quote([identifier])
        if not result_report.quotes or result_report.quotes[0].price_usd is None:
            raise ProviderError("price_unavailable", "CMC quote unavailable")
        quoted = result_report.quotes[0]
        return {"price": quoted.price_usd, "timestamp": int(quoted.as_of.timestamp())}

    async def apply(
        self, items: list[Balance] | list[Activity], *, historical: bool = False
    ) -> list[str]:
        if self.settings.pricing == "off":
            return ["USD pricing is disabled by LEDGORA_PRICING=off"]
        warnings = []
        coins: dict[str, JsonValue] = {}
        if self.settings.pricing == "defillama":
            keys = list(dict.fromkeys(k for item in items if (k := item_price_key(item))))
            if keys:
                try:
                    if historical:
                        batch: dict[str, JsonValue] = {}
                        for key in keys:
                            batch[key] = JSON.validate_python(
                                sorted(
                                    {
                                        int(item.time.timestamp())
                                        for item in items
                                        if isinstance(item, Activity)
                                        and item_price_key(item) == key
                                    }
                                )
                            )
                        result = await self.defi.query(
                            "/batchHistorical", {"coins": json.dumps(batch)}
                        )
                    else:
                        result = await self.defi.query("/prices/current/" + ",".join(keys))
                    coins = obj(obj(result.data).get("coins") or {})
                except ProviderError as error:
                    warnings.append("DefiLlama pricing unavailable: " + error.code)
        for item in items:
            item_key = item_price_key(item)
            at = item.time if isinstance(item, Activity) and historical else None
            data = obj(coins.get(item_key or "") or {})
            if at:
                from ledgora_mcp.json_types import records, timestamp

                candidates = records(data.get("prices") or [])
                nearest = min(
                    candidates,
                    key=lambda p: abs(timestamp(p.get("timestamp")).timestamp() - at.timestamp()),
                    default=None,
                )
                data = dict(nearest) if nearest else {}
                if (
                    data
                    and abs(timestamp(data.get("timestamp")).timestamp() - at.timestamp()) > 3600
                ):
                    data = {}
            try:
                if not data or self.settings.pricing == "cmc":
                    if self.settings.pricing != "cmc" and not self.market.client.key:
                        raise ProviderError("price_unavailable", "No exact DefiLlama price")
                    data = await self.cmc_price(item.asset, at)
                    source = "coinmarketcap"
                else:
                    source = "defillama"
                valuation = value_at(item.amount.value, data, source)
                if (
                    not at
                    and abs((datetime.now(UTC) - valuation.price_time).total_seconds()) > 3600
                ):
                    raise ProviderError("stale_price", "Current quote is more than one hour old")
                item.value = valuation
            except ProviderError as error:
                warnings.append(f"{item.chain}:{item.asset.id}: unpriced ({error.code})")
        preferred = await self.currency.store.get_currency()
        if preferred != "USD":
            for item in items:
                if item.value is not None:
                    try:
                        item.value.display_value = await self.currency.convert(
                            item.value.value,
                            preferred,
                            item.time if isinstance(item, Activity) and historical else None,
                        )
                    except ProviderError as error:
                        warnings.append("Secondary fiat conversion unavailable: " + error.code)
                        break
        return list(dict.fromkeys(warnings))

    async def enrich(self, info: TokenInfo) -> TokenInfo:
        if self.settings.pricing == "off":
            return info
        key = price_key(info.asset)
        if key:
            try:
                prices = await self.prices(
                    [{"chain": info.asset.chain, "address": info.asset.id}], None
                )
                info.quotes.extend(prices.quotes)
                info.warnings.extend(prices.warnings)
            except ProviderError as error:
                info.warnings.append("Price unavailable: " + error.code)
        if self.market.client.key:
            try:
                identifier = await self.market.contract_id(info.asset.chain, info.asset.id)
                info.quotes.extend((await self.market.quote([identifier])).quotes)
                try:
                    holders = await self.market.dex(
                        "holders", info.asset.chain, info.asset.id, None, 25, None
                    )
                    count = holders.statistics.get("count", holders.statistics.get("data.count"))
                    if count is not None:
                        info.holder_count = int(Decimal(count))
                except ProviderError as error:
                    info.warnings.append("CMC holder count unavailable: " + error.code)
            except ProviderError as error:
                info.warnings.append("CMC market context unavailable: " + error.code)
        return info
