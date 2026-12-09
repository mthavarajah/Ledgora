"""Per-user fiat preferences and exact secondary conversions; USD stays canonical."""

from datetime import UTC, datetime
from decimal import localcontext

from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import obj, text
from ledgora_mcp.models import FiatValue, Preferences, ValueTotals
from ledgora_mcp.normalize.coinmarketcap import entries
from ledgora_mcp.normalize.exact import number
from ledgora_mcp.providers.coinmarketcap import CoinMarketCap
from ledgora_mcp.services.evm_common import parse_time


class CurrencyService:
    def __init__(self, cmc: CoinMarketCap) -> None:
        self.cmc, self.store = cmc, cmc.store

    async def get(self) -> Preferences:
        currency = await self.store.get_currency()
        return Preferences(
            currency=currency,
            warnings=[]
            if currency == "USD"
            else ["USD remains canonical; the secondary fiat conversion requires CMC support/key"],
        )

    async def set(self, currency: str) -> Preferences:
        await self.store.set_currency(currency.strip().upper())
        return await self.get()

    async def convert(self, value: str, currency: str, at: datetime | None = None) -> FiatValue:
        result = await self.cmc.query("/v1/fiat/map", {"include_metals": False, "limit": 200})
        rows = entries(obj(result.data).get("data"))
        source = [r for r in rows if r.get("symbol") == "USD"]
        target = [r for r in rows if r.get("symbol") == currency]
        if len(source) != 1 or len(target) != 1:
            raise ProviderError(
                "unsupported_currency", "Fiat code is not uniquely supported by CMC"
            )
        from pydantic import JsonValue

        params: dict[str, JsonValue] = {
            "amount": "1",
            "id": str(source[0]["id"]),
            "convert_id": str(target[0]["id"]),
        }
        if at:
            # One daily FX quote per currency/day; actual returned rate time is exposed.
            params["time"] = at.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        conversion = await self.cmc.query("/v2/tools/price-conversion", params)
        data = obj(obj(conversion.data).get("data"))
        quotes = obj(data.get("quote") or {})
        quoted = obj(quotes.get(str(target[0]["id"]), quotes.get(currency)) or {})
        rate = number(quoted.get("price"))
        when = text(quoted.get("last_updated") or data.get("last_updated"))
        if rate <= 0 or not when:
            raise ProviderError("fx_unavailable", "No positive timestamped fiat rate returned")
        with localcontext() as context:
            context.prec = 1024
            converted = format(number(value) * rate, "f")
        return FiatValue(
            currency=currency,
            rate_from_usd=format(rate, "f"),
            value=converted,
            rate_time=parse_time(when, datetime.now(UTC)),
            provenance=conversion.provenance,
        )

    async def total(self, value: ValueTotals) -> None:
        currency = await self.store.get_currency()
        if currency != "USD":
            value.display_value = await self.convert(value.total, currency)
