"""DeFi analytics using fixed DefiLlama reads and bounded normalized reports."""

from decimal import Decimal

from pydantic import JsonValue

from ledgora_mcp.chains import resolve_chain
from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import obj, records, text, timestamp
from ledgora_mcp.models import DataReport
from ledgora_mcp.normalize.defillama import decimal_text, ranked, stablecoin_rows
from ledgora_mcp.providers.defillama import DefiLlama
from ledgora_mcp.services.analytics import Reports, chart, report, slug, window
from ledgora_mcp.store import Store

METRICS = {
    "fees",
    "liquidations",
    "dexs",
    "derivatives",
    "options",
    "aggregators",
    "bridge-aggregators",
    "bridges",
    "open-interest",
    "normalized-volume",
    "active-users",
}


class DefiService:
    def __init__(self, client: DefiLlama, store: Store) -> None:
        self.client, self.pages = client, Reports(store)

    async def protocol_slug(self, value: str) -> str:
        wanted = value.casefold()
        result = await self.client.query("/protocols")
        rows = records(result.data)
        exact = [r for r in rows if text(r.get("slug")).casefold() == wanted]
        matches = exact or [r for r in rows if text(r.get("name")).casefold() == wanted]
        if not matches:
            parents = {
                text(r.get("parentProtocol")).removeprefix("parent#")
                for r in rows
                if text(r.get("parentProtocol")).startswith("parent#")
            }
            if wanted in parents:
                return slug(wanted)
        if len(matches) != 1:
            raise ProviderError(
                "ambiguous_protocol" if matches else "unknown_protocol",
                "Use an exact protocol slug from defi_protocols",
            )
        return slug(text(matches[0].get("slug")))

    async def protocols(
        self, chain: str | None, category: str | None, sort_by: str, limit: int, cursor: str | None
    ) -> DataReport:
        args: dict[str, object] = dict(chain=chain, category=category, sort_by=sort_by)
        saved = await self.pages.resume("defi_protocols", args, cursor, limit)
        if saved:
            return saved
        if sort_by not in {"tvl", "change_1h", "change_1d", "change_7d", "mcap"}:
            raise ValueError("Unsupported protocol ranking metric")
        result = await self.client.query("/protocols")
        rows = records(result.data)
        if chain:
            name = resolve_chain(chain).defillama_name
            rows = [r for r in rows if name in chain_names(r)]
            # Rank by this chain's TVL, not the protocol's worldwide TVL.
            rows = [dict(r, tvl=obj(r.get("chainTvls") or {}).get(name)) for r in rows]
        if category:
            rows = [r for r in rows if text(r.get("category")).casefold() == category.casefold()]
        output = DataReport(
            entity="protocols",
            rows=ranked(rows, result.provenance, sort_by=sort_by),
            provenance=[result.provenance],
        )
        if chain:
            output.notes.append(
                "TVL is scoped to the requested chain; change fields are provider-wide"
            )
        return await self.pages.page(output, "defi_protocols", args, limit)

    async def protocol(
        self, protocol: str, start: str | None, end: str | None, limit: int, cursor: str | None
    ) -> DataReport:
        args: dict[str, object] = dict(protocol=protocol, start=start, end=end)
        saved = await self.pages.resume("defi_protocol", args, cursor, limit)
        if saved:
            return saved
        name = await self.protocol_slug(protocol)
        result = await self.client.query("/protocol/" + name)
        root = obj(result.data)
        output = DataReport(entity=name, provenance=[result.provenance])
        history = root.get("tvl") or []
        output.series = [
            chart(result, "tvl", name, history, start, end, value_key="totalLiquidityUSD")
        ]
        if isinstance(history, list) and history and isinstance(history[-1], dict):
            current = history[-1].get("totalLiquidityUSD")
            if current is not None:
                output.statistics["current_tvl_usd"] = decimal_text(current)
        chains = obj(root.get("currentChainTvls") or {})
        output.rows = ranked(
            [{"name": k, "tvl": v} for k, v in chains.items()], result.provenance, sort_by="tvl"
        )
        # Token USD breakdown is provider-valued; avoid summing bridged/staking subcategories.
        token_history = root.get("tokensInUsd")
        if (
            isinstance(token_history, list)
            and token_history
            and isinstance(token_history[-1], dict)
        ):
            tokens = obj(token_history[-1].get("tokens") or {})
            output.rows.extend(
                ranked(
                    [{"name": k, "usd": v} for k, v in tokens.items()],
                    result.provenance,
                    sort_by="usd",
                )[:10]
            )
        output.notes.append(
            "Chain and top-token breakdowns can overlap; do not add them to total TVL"
        )
        return await self.pages.page(output, "defi_protocol", args, limit)

    async def chains(self, limit: int, cursor: str | None) -> DataReport:
        saved = await self.pages.resume("defi_chains", {}, cursor, limit)
        if saved:
            return saved
        result = await self.client.query("/v2/chains")
        output = DataReport(
            entity="chains",
            rows=ranked(records(result.data), result.provenance, sort_by="tvl"),
            provenance=[result.provenance],
        )
        return await self.pages.page(output, "defi_chains", {}, limit)

    async def chain_tvl(self, chain: str | None, start: str | None, end: str | None) -> DataReport:
        name = resolve_chain(chain).defillama_name if chain else "all"
        path = "/v2/historicalChainTvl" + ("/" + name if chain else "")
        result = await self.client.query(path)
        return DataReport(
            entity=name,
            series=[chart(result, "tvl", name, result.data, start, end)],
            provenance=[result.provenance],
        )

    async def dimensions(
        self,
        kind: str,
        chain: str | None,
        protocol: str | None,
        start: str | None,
        end: str | None,
        data_type: str | None,
        limit: int,
        cursor: str | None,
    ) -> DataReport:
        if kind not in {"dexs", "options", "open-interest", "fees"}:
            raise ValueError("Unsupported volume dimension")
        if chain and protocol:
            raise ValueError("Choose a chain overview or a protocol summary")
        if kind == "open-interest" and (chain or protocol):
            raise ValueError("The documented free open-interest endpoint is global only")
        args: dict[str, object] = dict(
            kind=kind, chain=chain, protocol=protocol, start=start, end=end, data_type=data_type
        )
        saved = await self.pages.resume("defi_dimensions", args, cursor, limit)
        if saved:
            return saved
        name = await self.protocol_slug(protocol) if protocol else None
        path = "/summary/" + kind + "/" + name if name else "/overview/" + kind
        if chain:
            path += "/" + resolve_chain(chain).defillama_name
        params: dict[str, JsonValue] = {
            "excludeTotalDataChart": not bool(start or end),
            "excludeTotalDataChartBreakdown": True,
        }
        if data_type:
            params["dataType"] = data_type
        from ledgora_mcp.providers.market_contracts import endpoint

        _, spec = endpoint("defillama", path)
        fields = obj(spec.get("fields") or {})
        params = {k: v for k, v in params.items() if k in fields}
        result = await self.client.query(path, params)
        output = report(result, protocol or chain or kind)
        root = obj(result.data)
        output.rows = (
            ranked(records(root.get("protocols") or []), result.provenance, sort_by="total24h")
            if not protocol
            else output.rows
        )
        if start or end:
            output.series = [
                chart(
                    result,
                    data_type or kind,
                    output.entity,
                    root.get("totalDataChart") or [],
                    start,
                    end,
                )
            ]
        else:
            output.notes.append(
                "Chart excluded to keep the response small; pass start/end for history"
            )
        return await self.pages.page(output, "defi_dimensions", args, limit)

    async def stablecoins(
        self,
        chain: str | None,
        stablecoin: str | None,
        start: str | None,
        end: str | None,
        limit: int,
        cursor: str | None,
    ) -> DataReport:
        args: dict[str, object] = dict(chain=chain, stablecoin=stablecoin, start=start, end=end)
        saved = await self.pages.resume("stablecoins", args, cursor, limit)
        if saved:
            return saved
        name = resolve_chain(chain).defillama_name if chain else "all"
        result = await self.client.query("/stablecoins", {"includePrices": True})
        rows = records(obj(result.data).get("peggedAssets") or [])
        if stablecoin:
            matches = [
                r
                for r in rows
                if str(r.get("id")) == stablecoin
                or text(r.get("name")).casefold() == stablecoin.casefold()
                or text(r.get("symbol")).casefold() == stablecoin.casefold()
            ]
            if len(matches) != 1:
                raise ProviderError("ambiguous_stablecoin", "Choose a unique numeric stablecoin id")
            rows = matches
        if chain:
            rows = [
                dict(
                    r,
                    circulating=obj(obj(r.get("chainCirculating") or {}).get(name) or {}).get(
                        "current"
                    ),
                )
                for r in rows
                if name in chain_names(r)
            ]
        normalized, warnings = stablecoin_rows(rows)
        output = DataReport(
            entity="stablecoins:" + name,
            rows=ranked(normalized, result.provenance, sort_by="market_cap_usd"),
            warnings=warnings,
            provenance=[result.provenance],
        )
        params: dict[str, JsonValue] = {}
        if stablecoin:
            params["stablecoin"] = str(rows[0]["id"]) if rows else stablecoin
        history = await self.client.query("/stablecoincharts/" + name, params)
        points: list[JsonValue] = []
        for row in records(history.data):
            amounts = obj(row.get("totalCirculatingUSD") or {})
            if amounts:
                total = sum((Decimal(decimal_text(v)) for v in amounts.values()), Decimal(0))
                points.append({"date": row.get("date"), "value": format(total, "f")})
        output.series = [
            chart(history, "stablecoin_market_cap", name, points, start, end, value_key="value")
        ]
        output.provenance.append(history.provenance)
        return await self.pages.page(output, "stablecoins", args, limit)

    async def pro(
        self,
        operation: str,
        filters: dict[str, JsonValue],
        start: str | None,
        end: str | None,
        limit: int,
        cursor: str | None,
    ) -> DataReport:
        args: dict[str, object] = dict(operation=operation, filters=filters, start=start, end=end)
        saved = await self.pages.resume("defi_pro", args, cursor, limit)
        if saved:
            return saved
        # Guard before slug discovery: no public calls for an unavailable Pro feature.
        if not self.client.key:
            raise ProviderError(
                "unsupported_on_current_plan", "Set DEFILLAMA_API_KEY for Pro tools", "defillama"
            )
        chain = text(filters.get("chain")) or None
        protocol = text(filters.get("protocol")) or None
        name = resolve_chain(chain).defillama_name if chain else None
        paths = {
            "yields": "/yields/v2/earn/query",
            "borrow": "/yields/v2/borrow/markets",
            "lst": "/api/lstRates",
            "funding": "/api/perpFundingRates",
            "unlocks": "/api/emission/" + slug(protocol) if protocol else "/api/emissions",
            "treasury": "/api/v2/metrics/treasury/protocol/" + slug(protocol or "unused"),
            "hacks": "/api/hacks",
            "raises": "/api/raises",
            "etf": "/etfs/flows",
            "rwa": "/rwa/chain/" + name if name else "/rwa/current",
        }
        # Lazy construction avoids requiring protocol for unrelated operations.
        if operation != "treasury":
            paths["treasury"] = "/api/v2/metrics/treasury/protocol/unused"
        if operation == "metric":
            metric = text(filters.get("metric"))
            if metric not in METRICS:
                raise ValueError("Unsupported generic DeFi metric")
            suffix = "/protocol/" + slug(protocol) if protocol else "/chain/" + name if name else ""
            path = "/api/v2/" + ("chart/" if start or end else "metrics/") + metric + suffix
        else:
            path = paths[operation]
        params: dict[str, JsonValue] = {}
        if operation == "yields":
            if name:
                params["chain"] = name
            if protocol:
                params["protocol"] = protocol
            if filters.get("min_tvl_usd") is not None:
                params["min_tvl"] = filters["min_tvl_usd"]
            params["limit"] = 200
        result = await self.client.query(path, params)
        raw_rows = records(result.data) if isinstance(result.data, list) else []
        if not raw_rows:
            from ledgora_mcp.services.analytics import collection

            raw_rows = collection(result.data)
        for field in ["chain", "asset", "coin", "category"]:
            wanted = filters.get(field)
            if wanted is not None:
                raw_rows = [
                    r
                    for r in raw_rows
                    if str(wanted).casefold()
                    in {text(r.get(field)).casefold(), text(r.get("symbol")).casefold()}
                    or field == "chain"
                    and name in chain_names(r)
                ]
        if start:
            since, until = window(start, end)
            raw_rows = [
                r
                for r in raw_rows
                if r.get("date") is not None and since <= timestamp(r["date"]) <= until
            ]
        output = report(result, operation)
        output.rows = ranked(raw_rows, result.provenance, sort_by=text(filters.get("sort")) or None)
        if operation == "yields":
            output.warnings.append(
                "Upstream yield results are capped at 200; filters/ranking cover that page"
            )
        if operation == "metric" and (start or end):
            data = result.data
            if isinstance(data, dict):
                data = data.get("totalDataChart", data.get("data", []))
            output.series = [
                chart(result, text(filters.get("metric")), output.entity, data, start, end)
            ]
        if operation in {"etf", "rwa"}:
            extra = await self.client.query(
                "/etfs/snapshot" if operation == "etf" else "/rwa/stats"
            )
            additional = report(extra, operation + ":summary")
            output.statistics.update(
                {
                    ("snapshot." if operation == "etf" else "global.") + k: v
                    for k, v in additional.statistics.items()
                }
            )
            if operation == "etf":
                output.rows.extend(additional.rows)
            output.provenance.extend(additional.provenance)
        if not output.rows and not output.statistics and not any(s.points for s in output.series):
            output.warnings.append(
                "No numeric metrics were extracted; provider schema needs keyed verification"
            )
        return await self.pages.page(output, "defi_pro", args, limit)


def chain_names(row: dict[str, JsonValue]) -> list[str]:
    value = row.get("chains")
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []
