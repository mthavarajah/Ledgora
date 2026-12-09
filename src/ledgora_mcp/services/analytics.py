"""Shared normalized reports and immutable pagination for analytics reads."""

from collections.abc import Awaitable
from datetime import UTC, datetime
from decimal import Decimal
from typing import TypeVar

from pydantic import JsonValue

from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import JSON, obj
from ledgora_mcp.models import DataReport, Failure, MetricSeries, RankedRow
from ledgora_mcp.normalize.defillama import decimal_text, series
from ledgora_mcp.providers.etherscan_compat import RawResult
from ledgora_mcp.safety import clean_text
from ledgora_mcp.services.evm_common import Cursors, binding, check_limit, parse_time
from ledgora_mcp.store import Store


def window(start: str | None, end: str | None) -> tuple[datetime, datetime]:
    now = datetime.now(UTC)
    since, until = parse_time(start or "30d", now), parse_time(end, now)
    if since > until or until > now or since.year < 1970:
        raise ValueError("Analytics dates must be ordered, nonnegative and not in the future")
    return since, until


def slug(value: str) -> str:
    import re

    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        raise ValueError("Expected a bounded slug or numeric id")
    return value


def numeric(data: dict[str, JsonValue], prefix: str = "", depth: int = 0) -> dict[str, str]:
    """Flatten numeric metrics with their original field paths, never guess units."""
    output: dict[str, str] = {}
    for key, value in list(data.items())[:200]:
        name = clean_text(prefix + key, 128)
        if depth < 4 and isinstance(value, dict):
            output.update(numeric(value, name + ".", depth + 1))
        elif type(value) is int or isinstance(value, str):
            try:
                output[name] = decimal_text(value)
            except ProviderError:
                pass
    return dict(list(output.items())[:200])


def collection(data: JsonValue) -> list[dict[str, JsonValue]]:
    if isinstance(data, list):
        return [v for v in data if isinstance(v, dict)]
    if not isinstance(data, dict):
        return []
    for key in ["protocols", "data", "results", "items", "quotes", "tokens", "pools", "assets"]:
        value = data.get(key)
        if isinstance(value, list):
            return [v for v in value if isinstance(v, dict)]
        if isinstance(value, dict):
            return collection(value)
    if any(k in data for k in ["id", "name", "symbol", "slug"]):
        return [data]
    return [dict(v, _key=k) for k, v in data.items() if isinstance(v, dict)]


def report(result: RawResult, entity: str) -> DataReport:
    root = result.data
    rows = []
    for i, row in enumerate(collection(root)):
        identity = str(row.get("slug") or row.get("id") or row.get("_key") or i)
        rows.append(
            RankedRow(
                rank=i + 1,
                id=clean_text(identity, 128),
                name=clean_text(str(row.get("name") or row.get("symbol") or identity), 128),
                metrics=numeric(row),
                provenance=result.provenance,
            )
        )
    return DataReport(
        entity=clean_text(entity, 256),
        rows=rows,
        statistics=numeric(root) if isinstance(root, dict) else {},
        provenance=[result.provenance],
        warnings=result.warnings,
        credits_used=result.credits_used,
        credit_budget_used=result.credit_budget_used,
    )


def chart(
    result: RawResult,
    metric: str,
    entity: str,
    data: JsonValue,
    start: str | None,
    end: str | None,
    *,
    value_key: str = "tvl",
    unit: str = "USD",
) -> MetricSeries:
    since, until = window(start, end)
    output = series(
        metric,
        entity,
        data,
        result.provenance,
        start=since,
        end=until,
        value_key=value_key,
        unit=unit,
    )
    if len(output.points) > 2000:
        raise ProviderError("range_too_large", "Narrow the range to at most 2000 series points")
    if output.points:
        first, last = Decimal(output.points[0].value), Decimal(output.points[-1].value)
        if first:
            output.changes["window_pct"] = format((last - first) / abs(first) * 100, "f")
    return output


class Reports:
    def __init__(self, store: Store) -> None:
        self.cursors = Cursors(store)

    async def resume(
        self, scope: str, args: dict[str, object], cursor: str | None, limit: int
    ) -> DataReport | None:
        check_limit(limit)
        if not cursor:
            return None
        saved = await self.cursors.load(cursor, scope, binding(scope, args))
        return await self.page(DataReport.model_validate(saved), scope, args, limit)

    async def page(
        self, output: DataReport, scope: str, args: dict[str, object], limit: int
    ) -> DataReport:
        check_limit(limit)
        remaining = output.model_copy(deep=True)
        has_more = False
        for key in ["rows", "quotes", "assets"]:
            values = getattr(output, key)
            setattr(output, key, values[:limit])
            setattr(remaining, key, values[limit:])
            has_more |= len(values) > limit
        if has_more:
            # Snapshot rows and their exact provenance. Replaying a cursor makes no API call.
            remaining.credits_used = 0
            remaining.notes.append("Snapshot continuation; credits are charged on the first page")
            output.next_cursor = await self.cursors.save(
                scope,
                binding(scope, args),
                obj(JSON.validate_python(remaining.model_dump(mode="json"))),
            )
        else:
            output.next_cursor = None
        return output


T = TypeVar("T")


async def safely(call: Awaitable[T]) -> T | Failure:
    try:
        return await call
    except ProviderError as error:
        return error.output()
