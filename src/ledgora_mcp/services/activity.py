"""Merged EVM activity with block-complete lookahead and immutable local cursors."""

import json
import time
from collections import defaultdict
from typing import cast, get_args

from pydantic import Field, JsonValue

from ledgora_mcp.config import Provider
from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import JSON, integer, obj, records, text
from ledgora_mcp.models import Activity, Model, Page, Provenance
from ledgora_mcp.normalize.evm import SourceRow, normalize_activity
from ledgora_mcp.providers.etherscan_compat import EvmRouter, evm_chain
from ledgora_mcp.safety import validate_address
from ledgora_mcp.services.evm_common import (
    Cursors,
    Target,
    binding,
    check_limit,
    label_maps,
    resolve_targets,
    time_window,
)
from ledgora_mcp.store import Store

HISTORY_WINDOW = 10000


class Buffered(Model):
    row: dict[str, JsonValue]
    provenance: Provenance


class Stream(Model):
    target: Target
    action: str
    startblock: int
    endblock: int
    page_size: int
    frontier_time: int
    provider: Provider | None = None
    boundary: int | None = None
    page: int = 1
    pending: list[Buffered] = Field(default_factory=list)
    complete: list[Buffered] = Field(default_factory=list)
    done: bool = False


class ActivityState(Model):
    since: int
    until: int
    streams: list[Stream]
    ready: list[Activity] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ActivityService:
    def __init__(self, router: EvmRouter, store: Store) -> None:
        self.router, self.store = router, store
        self.cursors = Cursors(store)

    async def _advance(self, stream: Stream, warnings: list[str]) -> int:
        if stream.done:
            return 0
        chain = evm_chain(stream.target.chain)
        params = {
            "address": stream.target.address,
            "startblock": str(stream.startblock),
            "endblock": str(stream.endblock),
            "sort": "desc",
            "offset": str(stream.page_size),
            "page": "1",
        }
        if stream.boundary is not None:
            if stream.page * stream.page_size > HISTORY_WINDOW:
                raise ProviderError(
                    "result_window_exceeded",
                    "Single block exceeds the 10,000-record window; stream is incomplete",
                )
            params.update(
                startblock=str(stream.boundary),
                endblock=str(stream.boundary),
                page=str(stream.page),
            )
        try:
            response = await self.router.fetch(
                chain,
                "account",
                stream.action,
                params,
                pinned=stream.provider,
                ttl=86400 if stream.frontier_time < int(time.time()) - 86400 else 30,
            )
        except ProviderError as original:
            if stream.provider is None:
                raise
            # Pages belong to a provider. Restart the unfinished boundary block on fallback.
            fallback = next(
                (
                    p
                    for p in self.router.settings.routes[chain.key]
                    if p != stream.provider and self.router.usable(chain, p)
                ),
                None,
            )
            if fallback is None:
                raise
            stream.boundary, stream.page, stream.pending = None, 1, []
            params.update(
                startblock=str(stream.startblock), endblock=str(stream.endblock), page="1"
            )
            response = await self.router.fetch(
                chain,
                "account",
                stream.action,
                params,
                pinned=fallback,
                ttl=86400 if stream.frontier_time < int(time.time()) - 86400 else 30,
            )
            warnings.append(
                f"{chain.key}: {original.code}; restarted unfinished block on fallback {fallback}"
            )
        stream.provider = cast(Provider, response.provenance.provider)
        warnings.extend(response.warnings)
        rows = records(response.data)
        if len(rows) > stream.page_size:
            raise ProviderError("invalid_response", "Provider ignored requested history page size")
        blocks = [integer(row.get("blockNumber")) for row in rows]
        if blocks != sorted(blocks, reverse=True) or any(
            b < integer(params["startblock"]) or b > integer(params["endblock"]) for b in blocks
        ):
            raise ProviderError(
                "invalid_response", "Provider returned unsorted or out-of-range history"
            )
        if rows:
            times = [integer(row.get("timeStamp")) for row in rows]
            if times != sorted(times, reverse=True):
                raise ProviderError(
                    "invalid_response", "Provider history timestamps are not ordered"
                )
            stream.frontier_time = times[-1]
        buffered = [Buffered(row=row, provenance=response.provenance) for row in rows]
        if stream.boundary is not None:
            stream.pending.extend(buffered)
            if len(rows) < stream.page_size:
                stream.complete.extend(stream.pending)
                stream.pending = []
                stream.endblock = stream.boundary - 1
                stream.boundary, stream.page = None, 1
            else:
                stream.page += 1
        elif len(rows) < stream.page_size:
            stream.complete.extend(buffered)
            stream.done = True
        elif len(set(blocks)) == 1:
            # Complete this one block before normalizing swaps or advancing to older blocks.
            stream.boundary = blocks[0]
            stream.endblock = blocks[0]
            stream.page = 2
            stream.pending = buffered
        else:
            oldest = blocks[-1]
            stream.complete.extend(
                b for b in buffered if integer(b.row.get("blockNumber")) > oldest
            )
            # Re-read the boundary block, not page N of an increasingly large result window.
            stream.endblock = oldest
        if stream.endblock < stream.startblock:
            stream.done = True
        return len(rows)

    async def _drain(
        self, state: ActivityState, types: list[str] | None, asset: str | None
    ) -> None:
        frontier = max((s.frontier_time for s in state.streams if not s.done), default=-1)
        grouped: dict[tuple[str, str, str | None], list[SourceRow]] = defaultdict(list)
        for stream in state.streams:
            remaining: list[Buffered] = []
            for buffered in stream.complete:
                if integer(buffered.row.get("timeStamp")) > frontier:
                    key = (stream.target.chain, stream.target.address, stream.target.label)
                    grouped[key].append(SourceRow(stream.action, buffered.row, buffered.provenance))
                else:
                    remaining.append(buffered)
            stream.complete = remaining
        for (name, address, label), sources in grouped.items():
            chain = evm_chain(name)
            labels, saved = await label_maps(self.store, chain)
            for source in sources:
                for field in ("from", "to"):
                    counterparty = text(source.row.get(field)).lower()
                    local = await self.store.get_label(chain.key, counterparty)
                    if local:
                        labels[counterparty] = local.label
            try:
                normalized = normalize_activity(chain, address, label, sources, labels, saved)
            except ProviderError as error:
                state.warnings.append(
                    f"{name}: {error.code}; malformed activity batch could not be normalized"
                )
                continue
            # Remember address-identified assets for later known-token balance queries.
            cache_id = f"known:{name}:{address}"
            cached = await self.store.cache_get(cache_id, int(time.time()))
            known = obj(JSON.validate_json(cached)) if cached else {}
            for row in normalized:
                if row.asset.kind == "fungible":
                    known[row.asset.id] = JSON.validate_python(row.asset.model_dump(mode="json"))
                if not state.since <= int(row.time.timestamp()) <= state.until:
                    continue
                if types is not None and row.type not in types:
                    continue
                if asset is not None and row.asset.id.lower() != asset.lower():
                    continue
                state.ready.append(row)
            if known:
                await self.store.cache_put(cache_id, json.dumps(known), int(time.time()) + 604800)
        state.ready.sort(
            key=lambda r: (
                r.time,
                r.chain,
                r.block or 0,
                integer(r.details.get("transaction_index", 0)),
                r.id,
            ),
            reverse=True,
        )

    async def get(
        self,
        wallet: str,
        chains: list[str] | None = None,
        start: str | None = None,
        end: str | None = None,
        types: list[str] | None = None,
        asset: str | None = None,
        limit: int = 25,
        cursor: str | None = None,
        value: bool = False,
    ) -> Page[Activity]:
        check_limit(limit)
        allowed = Activity.model_fields["type"].annotation
        if types is not None and any(t not in get_args(allowed) for t in types):
            raise ValueError("Unknown activity type")
        if asset is not None and asset != "native":
            validate_address("ethereum", asset)
        request = binding(
            "activity",
            {
                "wallet": wallet,
                "chains": chains,
                "start": start,
                "end": end,
                "types": types,
                "asset": asset,
                "value": value,
                "limit": limit,
            },
        )
        if cursor:
            state = ActivityState.model_validate(
                await self.cursors.load(cursor, "activity", request)
            )
        else:
            since, until = time_window(start, end)
            targets, warnings = await resolve_targets(self.store, wallet, chains)
            streams: list[Stream] = []
            actions = ["txlist", "txlistinternal", "tokentx"]
            if types and any(
                t in types for t in ("mint", "burn", "transfer_in", "transfer_out", "self_transfer")
            ):
                actions.extend(["tokennfttx", "token1155tx"])
            for target in targets:
                chain = evm_chain(target.chain)
                try:
                    lower = await self.router.fetch(
                        chain,
                        "block",
                        "getblocknobytime",
                        {"timestamp": str(since), "closest": "before"},
                    )
                    upper = await self.router.fetch(
                        chain,
                        "block",
                        "getblocknobytime",
                        {"timestamp": str(until), "closest": "before"},
                    )
                    warnings.extend(lower.warnings + upper.warnings)
                    streams.extend(
                        Stream(
                            target=target,
                            action=action,
                            startblock=integer(lower.data),
                            endblock=integer(upper.data),
                            page_size=limit,
                            frontier_time=until,
                        )
                        for action in actions
                    )
                except ProviderError as error:
                    warnings.append(f"{target.chain}: {error.code}; {error.hint}")
            for stream in streams:
                stream.page_size = max(1, limit // max(1, len(streams)))
            state = ActivityState(since=since, until=until, streams=streams, warnings=warnings)
            if value:
                state.warnings.append(
                    "USD pricing is applied by the public cross-chain service; use its value flag"
                )
        remaining = limit
        advances = 0
        for _ in range(4):
            if state.ready or all(s.done for s in state.streams):
                break
            frontier = max((s.frontier_time for s in state.streams if not s.done), default=-1)
            for stream in state.streams:
                if (
                    not stream.done
                    and stream.frontier_time >= frontier
                    and remaining >= stream.page_size
                    and advances < 16
                ):
                    try:
                        advances += 1
                        remaining -= await self._advance(stream, state.warnings)
                    except ProviderError as error:
                        stream.done = True
                        # Do not publish an incomplete boundary block as a completed swap group.
                        stream.pending = []
                        state.warnings.append(
                            f"{stream.target.chain}/{stream.action}: {error.code}; "
                            f"stream incomplete: {error.hint}"
                        )
            await self._drain(state, types, asset)
        items, state.ready = state.ready[:limit], state.ready[limit:]
        more = bool(state.ready) or any(not s.done or s.complete for s in state.streams)
        state.warnings = list(dict.fromkeys(state.warnings))
        next_cursor = (
            await self.cursors.save(
                "activity", request, obj(JSON.validate_python(state.model_dump(mode="json")))
            )
            if more
            else None
        )
        warnings = list(state.warnings)
        if more and not items:
            warnings.append("Lookahead is completing a block; continue with next_cursor")
        return Page(items=items, next_cursor=next_cursor, warnings=warnings)
