"""Exact DeFi metrics and prices; no symbol-based identity or USD peg assumptions."""

from datetime import datetime
from decimal import Decimal, localcontext

from pydantic import JsonValue

from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import obj, text, timestamp
from ledgora_mcp.models import MetricPoint, MetricSeries, Provenance, Quote, RankedRow
from ledgora_mcp.normalize.exact import number


def decimal_text(value: JsonValue) -> str:
    return format(number(value), "f")


def metrics(data: dict[str, JsonValue], exclude: set[str] | None = None) -> dict[str, str]:
    output = {}
    for k, v in data.items():
        if exclude and k in exclude:
            continue
        try:
            if isinstance(v, str) or type(v) is int:
                output[k] = decimal_text(v)
        except ProviderError:
            pass
    return output


def ranked(
    data: list[dict[str, JsonValue]], provenance: Provenance, *, sort_by: str | None = None
) -> list[RankedRow]:
    if sort_by:

        def key(row: dict[str, JsonValue]) -> Decimal:
            try:
                return number(row.get(sort_by))
            except ProviderError:
                return Decimal("-Infinity")

        data = sorted(data, key=key, reverse=True)
    return [
        RankedRow(
            rank=i + 1,
            id=text(row.get("slug")) or str(row.get("id") or row.get("name") or i),
            name=text(row.get("name"))
            or text(row.get("displayName"))
            or str(row.get("symbol") or row.get("id") or i),
            metrics=metrics(row, {"id", "cmcId", "chainId"}),
            provenance=provenance,
        )
        for i, row in enumerate(data)
    ]


def series(
    metric: str,
    entity: str,
    data: JsonValue,
    provenance: Provenance,
    *,
    start: datetime,
    end: datetime,
    value_key: str = "tvl",
    unit: str = "USD",
) -> MetricSeries:
    if not isinstance(data, list):
        raise ProviderError("invalid_response", "Expected a DeFi series array")
    points = []
    for item in data:
        if isinstance(item, list) and len(item) >= 2:
            raw_time, value = item[0], item[1]
        elif isinstance(item, dict):
            raw_time, value = item.get("date", item.get("timestamp")), item.get(value_key)
        else:
            continue
        if value is None:
            continue
        try:
            point = MetricPoint(time=timestamp(raw_time), value=decimal_text(value))
        except ProviderError:
            continue
        if start <= point.time <= end:
            points.append(point)
    points = sorted({p.time: p for p in points}.values(), key=lambda p: p.time)
    return MetricSeries(
        metric=metric,
        entity=entity,
        unit=unit,
        latest=points[-1] if points else None,
        changes={},
        points=points,
        provenance=provenance,
    )


def quote(key: str, data: dict[str, JsonValue], provenance: Provenance) -> Quote:
    if data.get("price") is None:
        raise ProviderError("price_unavailable", "No price for this exact asset identity")
    price = number(data["price"])
    if price <= 0:
        raise ProviderError("price_unavailable", "Provider returned a nonpositive price")
    return Quote(
        confidence=float(str(data["confidence"])) if data.get("confidence") is not None else None,
        asset_id="defillama:" + key,
        symbol=text(data.get("symbol")) or None,
        name=None,
        price_usd=format(price, "f"),
        market_cap_usd=None,
        volume_24h_usd=None,
        change_pct={},
        rank=None,
        as_of=timestamp(data.get("timestamp")),
        provenance=provenance,
    )


def stablecoin_rows(
    data: list[dict[str, JsonValue]],
) -> tuple[list[dict[str, JsonValue]], list[str]]:
    result = []
    warnings = []
    for row in data:
        peg = text(row.get("pegType"))
        circulation = obj(row.get("circulating") or {}).get(peg)
        item = {"id": row.get("id"), "name": row.get("name")}
        if circulation is not None:
            item["supply_units"] = decimal_text(circulation)
        if row.get("price") is not None and circulation is not None:
            with localcontext() as context:
                context.prec = 1024
                item["market_cap_usd"] = format(number(circulation) * number(row["price"]), "f")
        else:
            warnings.append(f"Stablecoin {row.get('id')}: USD price unavailable; value omitted")
        result.append(item)
    return result, warnings
