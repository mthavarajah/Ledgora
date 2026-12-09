"""CMC market context, explicit identity resolution, and plan-aware read tools."""

from datetime import UTC, datetime
from decimal import Decimal

from pydantic import JsonValue

from ledgora_mcp.chains import resolve_chain
from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import integer, obj, text, timestamp
from ledgora_mcp.models import AssetReference, DataReport, Failure, MetricPoint, MetricSeries
from ledgora_mcp.normalize.coinmarketcap import entries, metadata, quote
from ledgora_mcp.normalize.defillama import decimal_text
from ledgora_mcp.providers.coinmarketcap import CoinMarketCap
from ledgora_mcp.providers.etherscan_compat import RawResult
from ledgora_mcp.services.analytics import Reports, report, window
from ledgora_mcp.services.asset_ids import validate_asset
from ledgora_mcp.services.evm_common import parse_time
from ledgora_mcp.store import Store


class AmbiguousAsset(ProviderError):
    def __init__(self, candidates: list[AssetReference]) -> None:
        super().__init__(
            "ambiguous_asset", "Choose a numeric cmc_id from the candidates", "coinmarketcap"
        )
        self.candidates = candidates

    def output(self, chain: str | None = None, warnings: list[str] | None = None) -> Failure:
        return Failure(
            error=self.code, provider=self.provider, hint=self.hint, candidates=self.candidates
        )


def same_chain(name: str, chain: str) -> bool:
    names = {
        "BNB Smart Chain (BEP20)": "bnb",
        "BNB Smart Chain": "bnb",
        "Avalanche C-Chain": "avalanche",
        "Polygon": "polygon",
        "Optimism": "optimism",
        "NEAR Protocol": "near",
        "TRON": "tron",
    }
    try:
        return resolve_chain(names.get(name, name)).key == resolve_chain(chain).key
    except ValueError:
        return False


class MarketService:
    def __init__(self, client: CoinMarketCap, store: Store) -> None:
        self.client, self.pages = client, Reports(store)

    async def resolve(self, value: str) -> tuple[str, int]:
        value = value.removeprefix("cmc:")
        if value.isdigit():
            return str(integer(value)), 0
        if not value or len(value) > 128 or not value.replace("-", "").isalnum():
            raise ValueError("Use a numeric CMC id, symbol, or slug")
        # Long/lowercase names are exact slugs; short values are ticker lookups.
        if "-" in value or len(value) > 6:
            result = await self.client.query("/v2/cryptocurrency/info", {"slug": value.lower()})
            matches = [
                r
                for r in entries(obj(result.data).get("data"))
                if text(r.get("slug")).casefold() == value.casefold()
            ]
        else:
            result = await self.client.query(
                "/v1/cryptocurrency/map", {"symbol": value.upper(), "limit": 200}
            )
            rows = entries(obj(result.data).get("data"))
            exact = [r for r in rows if text(r.get("slug")).casefold() == value.casefold()]
            matches = (exact if value.islower() else []) or [
                r for r in rows if text(r.get("symbol")).casefold() == value.casefold()
            ]
        if len(matches) != 1:
            if matches:
                raise AmbiguousAsset([metadata(r, result.provenance) for r in matches[:200]])
            raise ProviderError("unknown_asset", "No exact CMC identity; try its numeric id")
        return str(integer(matches[0]["id"])), result.credits_used

    async def contract_id(self, chain: str, address: str) -> str:
        chain = resolve_chain(chain).key
        address = validate_asset(chain, address)
        result = await self.client.query("/v2/cryptocurrency/info", {"address": address})
        matches = []
        for row in entries(obj(result.data).get("data")):
            item = metadata(row, result.provenance)
            for contract in item.contracts:
                equal = (
                    contract.address.lower() == address.lower()
                    if resolve_chain(chain).family == "evm"
                    else contract.address == address
                )
                if equal and same_chain(contract.chain, chain):
                    matches.append(item)
                    break
        if len(matches) != 1:
            raise ProviderError(
                "unresolved_contract", "CMC has no unique contract match on this chain"
            )
        return matches[0].id.removeprefix("cmc:")

    async def quote(self, assets: list[str]) -> DataReport:
        if not 1 <= len(assets) <= 20:
            raise ValueError("Provide between 1 and 20 market assets")
        ids, credits = [], 0
        for asset in assets:
            identifier, used = await self.resolve(asset)
            ids.append(identifier)
            credits += used
        result = await self.client.query("/v3/cryptocurrency/quotes/latest", {"id": ",".join(ids)})
        output = DataReport(
            entity="quotes",
            quotes=[quote(r, result.provenance) for r in entries(obj(result.data).get("data"))],
            provenance=[result.provenance],
            credits_used=credits + result.credits_used,
            credit_budget_used=result.credit_budget_used,
        )
        returned = {q.asset_id.removeprefix("cmc:") for q in output.quotes}
        if set(ids) - returned:
            output.warnings.append("Some requested numeric ids have no quote; no price substituted")
        return output

    async def info(self, asset: str) -> DataReport:
        identifier, credits = await self.resolve(asset)
        result = await self.client.query("/v2/cryptocurrency/info", {"id": identifier})
        return DataReport(
            entity=identifier,
            assets=[metadata(r, result.provenance) for r in entries(obj(result.data).get("data"))],
            provenance=[result.provenance],
            credits_used=credits + result.credits_used,
            credit_budget_used=result.credit_budget_used,
        )

    async def read(
        self,
        operation: str,
        params: dict[str, JsonValue],
        limit: int = 25,
        cursor: str | None = None,
    ) -> DataReport:
        args: dict[str, object] = dict(operation=operation, params=params)
        saved = await self.pages.resume("market", args, cursor, limit)
        if saved:
            return saved
        paths = {
            "listings": "/v3/cryptocurrency/listings/latest",
            "new": "/v1/cryptocurrency/listings/new",
            "categories": "/v1/cryptocurrency/categories",
            "category": "/v1/cryptocurrency/category",
            "trending": "/v1/cryptocurrency/trending/most-visited",
            "exchanges": "/v1/exchange/listings/latest",
            "exchange_info": "/v1/exchange/info",
            "exchange_quotes": "/v1/exchange/quotes/latest",
            "liquidations_total": "/v5/derivatives/liquidations/quotes/latest",
            "liquidations_coin": "/v5/derivatives/liquidations/cryptocurrency/list/latest",
            "liquidations_exchange": "/v5/derivatives/liquidations/exchange/list/latest",
        }
        path = paths[operation]
        result = await self.client.query(path, params)
        output = report(result, operation)
        if operation in {"listings", "new", "trending", "category"}:
            rows = entries(obj(result.data).get("data"))
            if operation == "category":
                rows = entries(obj(obj(result.data).get("data")).get("coins"))
            output.quotes = [quote(r, result.provenance) for r in rows]
            output.rows = []
        output.warnings.append(
            "CMC upstream lists are capped at 200; continuation covers this snapshot only"
        )
        return await self.pages.page(output, "market", args, limit)

    async def history(
        self, asset: str, start: str | None, end: str | None, interval: str
    ) -> DataReport:
        identifier, credits = await self.resolve(asset)
        since, until = window(start, end)
        result = await self.client.query(
            "/v3/cryptocurrency/quotes/historical",
            {
                "id": identifier,
                "time_end": until.isoformat(),
                "interval": interval,
                "count": 200,
            },
        )
        output = self.time_series(result, "price", "USD", "price", since, until)
        output.entity = "cmc:" + identifier
        output.credits_used += credits
        output.warnings.append(
            "Historical availability depends on the plan; at most 200 points requested"
        )
        return output

    def time_series(
        self,
        result: RawResult,
        metric: str,
        unit: str,
        value_key: str,
        since: datetime,
        until: datetime,
    ) -> DataReport:
        data = obj(result.data).get("data")
        container = obj(data) if isinstance(data, dict) else {}
        raw = container.get("quotes", container.get("values", container.get("points", data)))
        if isinstance(raw, dict) and len(raw) == 1:
            first = next(iter(raw.values()))
            raw = obj(first).get("quotes", []) if isinstance(first, dict) else first
        points = []
        for row in entries(raw):
            value = row.get(value_key)
            if value is None:
                value = obj(obj(row.get("quote") or {}).get("USD") or {}).get(value_key)
            if value is None:
                continue
            time_value = row.get("timestamp", row.get("time", row.get("last_updated")))
            if time_value is None:
                continue
            when = (
                parse_time(time_value, result.provenance.fetched_at)
                if isinstance(time_value, str) and not time_value.isdigit()
                else timestamp(time_value)
            )
            if since <= when <= until:
                points.append(MetricPoint(time=when, value=decimal_text(value)))
        points = sorted(points, key=lambda p: p.time)
        output = report(result, metric)
        output.rows = []
        output.series = [
            MetricSeries(
                metric=metric,
                entity=metric,
                unit=unit,
                points=points[:200],
                latest=points[-1] if points else None,
                changes={},
                provenance=result.provenance,
            )
        ]
        if not points:
            output.warnings.append("No timestamped metric points were returned for this range")
        return output

    async def indicator(
        self, kind: str, start: str | None, end: str | None, index: str = "cmc100"
    ) -> DataReport:
        since, until = window(start, end)
        historical = bool(start or end)
        if kind == "global":
            prefix, metric, value_key, unit = (
                "/v1/global-metrics/quotes/",
                "market_cap",
                "total_market_cap",
                "USD",
            )
        elif kind == "sentiment":
            prefix, metric, value_key, unit = (
                "/v3/fear-and-greed/",
                "fear_and_greed",
                "value",
                "index",
            )
        elif index == "altseason":
            prefix, metric, value_key, unit = (
                "/v1/altcoin-season-index/",
                "altcoin_season",
                "altcoin_index",
                "index",
            )
        elif index in {"cmc100", "cmc20"}:
            prefix, metric, value_key, unit = "/v3/index/" + index + "-", index, "value", "index"
        else:
            raise ValueError("Use cmc100, cmc20 or altseason")
        params: dict[str, JsonValue] = {}
        if historical:
            if kind == "sentiment":
                params["limit"] = 200
            elif index == "altseason" and kind == "index":
                params["timeframe"] = "90d"
            else:
                params.update(time_end=until.isoformat(), count=200)
        if historical and kind == "global":
            params["interval"] = "daily"
        result = await self.client.query(
            prefix + ("historical" if historical else "latest"), params
        )
        if historical:
            return self.time_series(result, metric, unit, value_key, since, until)
        output = report(result, metric)
        output.notes.append("Numeric statistics retain provider field names and units")
        return output

    async def platform(self, chain: str) -> tuple[str, int]:
        registry = resolve_chain(chain)
        result = await self.client.query("/v1/dex/platform/list")
        rows = entries(obj(result.data).get("data"))
        matches = [r for r in rows if same_chain(text(r.get("n")), registry.key)]
        if len(matches) != 1:
            raise ProviderError(
                "unresolved_network", "CMC platform/network id not uniquely verified"
            )
        return str(matches[0]["id"]), result.credits_used

    async def network(self, chain: str) -> tuple[str, int]:
        result = await self.client.query("/v4/dex/networks/list", {"limit": 200})
        rows = entries(obj(result.data).get("data"))
        matches = [
            r
            for r in rows
            if any(
                same_chain(text(r.get(k)), chain)
                for k in ["name", "alternativeName", "network_slug"]
            )
        ]
        if len(matches) != 1:
            raise ProviderError("unresolved_network", "CMC v4 network id not uniquely verified")
        return str(matches[0]["id"]), result.credits_used

    async def dex(
        self,
        kind: str,
        chain: str,
        address: str,
        wallet: str | None,
        limit: int,
        cursor: str | None,
    ) -> DataReport:
        chain = resolve_chain(chain).key
        if chain == "hyperliquid":
            raise ProviderError("unresolved_network", "HyperCore is not the HyperEVM DEX network")
        address = validate_asset(chain, address)
        args: dict[str, object] = dict(kind=kind, chain=chain, address=address, wallet=wallet)
        saved = await self.pages.resume("dex", args, cursor, limit)
        if saved:
            return saved
        platform, credits = (
            await self.network(chain) if kind.startswith("pairs") else await self.platform(chain)
        )
        if kind == "pairs_pair":
            result = await self.client.query(
                "/v4/dex/pairs/quotes/latest", {"network_id": platform, "contract_address": address}
            )
        elif kind == "pairs":
            result = await self.client.query(
                "/v4/dex/spot-pairs/latest",
                {"network_id": platform, "base_asset_contract_address": address, "limit": 200},
            )
        elif kind == "holders":
            result = await self.client.query(
                "/v1/dex/holders/count", {"platform": platform, "tokenAddress": address}
            )
        else:
            result = await self.client.query(
                "/v1/dex/token", {"platform": platform, "address": address}
            )
        output = report(result, kind + ":" + chain + ":" + address)
        output.credits_used += credits
        if kind == "token":
            price = await self.client.query(
                "/v1/dex/token/price", {"platform": platform, "address": address}
            )
            output.statistics.update(
                {"price." + k: v for k, v in report(price, "price").statistics.items()}
            )
            output.provenance.append(price.provenance)
            output.credits_used += price.credits_used
        if kind == "holders":
            output.notes.append("Holder count only; this API does not provide a top-holder list")
            if wallet:
                wallet = validate_asset(chain, wallet)
                detail = await self.client.query(
                    "/v1/dex/holders/detail",
                    {"platform": platform, "tokenAddress": address, "walletAddress": wallet},
                )
                output.rows.extend(report(detail, wallet).rows)
                output.statistics.update(
                    {"wallet." + k: v for k, v in report(detail, wallet).statistics.items()}
                )
                output.provenance.append(detail.provenance)
                output.credits_used += detail.credits_used
        output.credit_budget_used = await self.client.store.credit_used(
            self.client.scope, datetime.now(UTC).strftime("%Y-%m")
        )
        return await self.pages.page(output, "dex", args, limit)

    async def convert(self, amount: str, from_asset: str, to: str) -> DataReport:
        value = Decimal(decimal_text(amount))
        if not Decimal("0.00000001") <= value <= Decimal("1000000000000"):
            raise ValueError("CMC conversion amount is outside the documented bounds")
        source, source_credits = await self.resolve(from_asset)
        # Fiat conversion codes are explicit; all crypto targets resolve by numeric id.
        fiat = {"USD", "EUR", "GBP", "JPY", "CAD", "AUD", "CHF"}
        params: dict[str, JsonValue] = {"amount": amount, "id": source}
        target_credits = 0
        if to.upper() in fiat:
            params["convert"] = to.upper()
        else:
            target, target_credits = await self.resolve(to)
            params["convert_id"] = target
        result = await self.client.query("/v2/tools/price-conversion", params)
        output = report(result, "conversion:" + from_asset + ":" + to)
        output.credits_used += source_credits + target_credits
        return output

    async def status(self) -> DataReport:
        from ledgora_mcp.providers.coinmarketcap import period

        used = await self.client.store.credit_used(self.client.scope, period())
        output = DataReport(
            entity="providers",
            statistics={
                "cmc_local_monthly_used_or_reserved": str(used),
                "cmc_monthly_stop_threshold": str(self.client.ceiling),
            },
            credit_budget_used=used,
        )
        output.notes = [
            "DefiLlama: Pro configured, network/plan unverified"
            if self.client.settings.defillama_api_key
            else "DefiLlama: free hosts; no key required",
            "CMC: key configured, network/plan unverified"
            if self.client.key
            else "CMC: no key; keyless availability unverified",
            "Blockchain.com: Explorer key configured; endpoint access unverified"
            if self.client.settings.blockchain_api_key
            else "Blockchain.com: keyless; endpoint availability unverified",
            "Blockchain.com dedicated tools cover BTC/BCH/ETH/SOL; "
            "core provider routing is unchanged",
            "Local budget includes conservative reservations for indeterminate requests",
        ]
        if self.client.key:
            try:
                result = await self.client.query("/v1/key/info")
                info = report(result, "cmc_usage")
                output.statistics.update(info.statistics)
                output.provenance.append(result.provenance)
            except ProviderError as error:
                output.warnings.append("CMC account usage unavailable: " + error.code)
        return output
