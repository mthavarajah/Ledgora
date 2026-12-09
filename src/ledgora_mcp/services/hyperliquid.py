"""HyperCore account, bounded time-history, orders, markets and explorer services."""

import hashlib
import json
import time
from datetime import UTC, datetime, timedelta

from pydantic import Field, JsonValue

from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import JSON, integer, obj, records, text
from ledgora_mcp.models import (
    Activity,
    Asset,
    Balance,
    Failure,
    HLAccount,
    HLBookLevel,
    HLL1Transaction,
    HLMarket,
    HLOrder,
    MetricPoint,
    Model,
    Page,
    TransactionInfo,
)
from ledgora_mcp.normalize.hyperliquid import (
    amount,
    asset,
    decimal,
    decimal_text,
    ms_time,
    normalize_event,
    positions,
    spot_assets,
    spot_balances,
)
from ledgora_mcp.providers.hyperliquid import HyperliquidClient
from ledgora_mcp.safety import clean_text
from ledgora_mcp.services.evm_common import (
    Cursors,
    Target,
    binding,
    check_limit,
    parse_time,
    resolve_targets,
)
from ledgora_mcp.store import Store


class HLWindow(Model):
    start: int
    end: int


class HLHistoryState(Model):
    target: Target
    operation: str
    windows: list[HLWindow]
    ready: list[Activity] = Field(default_factory=list)
    ready_key: str | None = None
    ready_offset: int = 0
    warnings: list[str] = Field(default_factory=list)


class HLListState(Model):
    targets: list[Target]
    index: int = 0
    ready: list[JsonValue] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    ready_key: str | None = None
    ready_offset: int = 0


def time_range(start: str | None, end: str | None) -> tuple[int, int]:
    now = datetime.now(UTC)
    since = parse_time(start, now - timedelta(days=7) if start is None else now)
    until = parse_time(end, now)
    if since < datetime(1970, 1, 1, tzinfo=UTC) or since > until or until > now:
        raise ValueError("Time range must be ordered, nonnegative and not in the future")
    epoch = datetime(1970, 1, 1, tzinfo=UTC)

    def millis(value: datetime, ceiling: bool = False) -> int:
        delta = value - epoch
        micros = (delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds
        return (micros + 999) // 1000 if ceiling else micros // 1000

    return millis(since, True), millis(until)


class HyperliquidService:
    def __init__(self, client: HyperliquidClient, store: Store) -> None:
        self.client, self.store = client, store
        self.cursors = Cursors(store)

    async def targets(self, wallet: str) -> tuple[list[Target], list[str]]:
        return await resolve_targets(self.store, wallet, ["hyperliquid"], families={"hyperliquid"})

    async def _catalog(self) -> dict[int, "Asset"]:
        response = await self.client.query("spotMeta", ttl=604800)
        return spot_assets(obj(response.data))

    async def account_one(self, target: Target) -> HLAccount:
        perp = await self.client.query("clearinghouseState", {"user": target.address})
        spot = await self.client.query("spotClearinghouseState", {"user": target.address})
        warnings: list[str] = [
            "Positions cover the default perp DEX; HIP-3 summaries are not aggregated."
        ]
        try:
            mode_response = await self.client.query("userAbstraction", {"user": target.address})
            mode = text(mode_response.data)
            if not mode:
                raise ProviderError("invalid_response", "Unknown Hyperliquid account abstraction")
        except ProviderError as error:
            mode = "unknown"
            warnings.append(
                f"Account mode unavailable ({error.code}); separate perp equity is excluded"
            )
        state = obj(perp.data)
        summary = obj(state.get("marginSummary"))
        catalog = await self._catalog()
        balances, issues = spot_balances(
            target.address, target.label, obj(spot.data), catalog, spot.provenance
        )
        warnings.extend(issues)
        equity = decimal(summary.get("accountValue"))
        if mode in {"default", "disabled", "dexAbstraction"}:
            if equity >= 0:
                scaled = amount(equity)
                balances.append(
                    Balance(
                        chain="hyperliquid",
                        wallet=target.address,
                        wallet_label=target.label,
                        asset=asset("perp-account-equity", "USDC", scaled.decimals),
                        amount=scaled,
                        as_of=perp.provenance.fetched_at,
                        block=None,
                        value=None,
                        provenance=perp.provenance,
                    )
                )
            else:
                warnings.append(
                    "Negative perpetual equity is exposed in account_value, not an unsigned balance"
                )
        else:
            warnings.append(
                "Unified/portfolio-margin balances use spot state; perp equity is not added"
            )
        return HLAccount(
            wallet=target.address,
            wallet_label=target.label,
            abstraction=mode,
            account_value=format(equity, "f"),
            margin_used=decimal_text(summary.get("totalMarginUsed")),
            withdrawable=decimal_text(state.get("withdrawable")),
            positions=positions(state, perp.provenance),
            balances=balances,
            provenance=perp.provenance,
            warnings=warnings,
        )

    async def _list_state(
        self, scope: str, request: str, wallet: str, cursor: str | None
    ) -> HLListState:
        if cursor:
            state = HLListState.model_validate(await self.cursors.load(cursor, scope, request))
            if state.ready_key:
                payload = await self.store.cache_get(state.ready_key, int(time.time()))
                if payload is None:
                    raise ValueError("Hyperliquid snapshot expired")
                values = JSON.validate_json(payload)
                if not isinstance(values, list):
                    raise ValueError("Invalid Hyperliquid snapshot")
                state.ready = values[state.ready_offset :]
            return state
        targets, warnings = await self.targets(wallet)
        return HLListState(targets=targets, warnings=warnings)

    async def _list_page(
        self, scope: str, request: str, state: HLListState, limit: int
    ) -> Page[JsonValue]:
        if len(state.ready) > limit and state.ready_key is None:
            payload = json.dumps(state.ready)
            state.ready_key = "hl-list:" + hashlib.sha256(payload.encode()).hexdigest()
            await self.store.cache_put(state.ready_key, payload, int(time.time()) + 86400)
            state.ready_offset = 0
        items, state.ready = state.ready[:limit], state.ready[limit:]
        if state.ready_key:
            state.ready_offset += len(items)
        more = bool(state.ready) or state.index < len(state.targets)
        if not state.ready:
            state.ready_key, state.ready_offset = None, 0
        state.ready = []
        state.warnings = list(dict.fromkeys(state.warnings))
        cursor = (
            await self.cursors.save(
                scope, request, obj(JSON.validate_python(state.model_dump(mode="json")))
            )
            if more
            else None
        )
        return Page(items=items, warnings=state.warnings, next_cursor=cursor)

    async def accounts(
        self, wallet: str, limit: int = 25, cursor: str | None = None
    ) -> Page[HLAccount]:
        check_limit(limit)
        request = binding("hl_account", {"wallet": wallet, "limit": limit})
        state = await self._list_state("hl_account", request, wallet, cursor)
        steps = 0
        while len(state.ready) < limit and state.index < len(state.targets) and steps < 4:
            target = state.targets[state.index]
            state.index += 1
            steps += 1
            try:
                item = await self.account_one(target)
                state.ready.append(JSON.validate_python(item.model_dump(mode="json")))
                state.warnings.extend(item.warnings)
            except ProviderError as error:
                state.warnings.append(f"Hyperliquid account: {error.code}; {error.hint}")
        page = await self._list_page("hl_account", request, state, limit)
        return Page(
            items=[HLAccount.model_validate(i) for i in page.items],
            warnings=page.warnings,
            next_cursor=page.next_cursor,
        )

    async def quotes(self, rows: list[dict[str, JsonValue]]) -> dict[str, "Asset"]:
        catalog = await self._catalog()
        spot_response = await self.client.query("spotMeta", ttl=604800)
        universe = records(obj(spot_response.data).get("universe", []))
        spot_quotes = {"@" + str(integer(pair.get("index"))): pair for pair in universe}
        spot_quotes.update({text(pair.get("name")): pair for pair in universe})
        output: dict[str, Asset] = {}
        for coin in dict.fromkeys(text(row.get("coin")) for row in rows):
            if coin.startswith("@") or "/" in coin:
                pair = spot_quotes.get(coin)
                indices = pair.get("tokens") if pair else None
                if (
                    isinstance(indices, list)
                    and len(indices) == 2
                    and integer(indices[1]) in catalog
                ):
                    output[coin] = catalog[integer(indices[1])]
            else:
                dex = coin.split(":", 1)[0] if ":" in coin else ""
                try:
                    response = await self.client.query("metaAndAssetCtxs", {"dex": dex})
                    if not isinstance(response.data, list) or len(response.data) != 2:
                        continue
                    collateral = obj(response.data[0]).get(
                        "collateralToken", 0 if not dex else None
                    )
                    if collateral is not None and integer(collateral) in catalog:
                        output[coin] = catalog[integer(collateral)]
                except ProviderError:
                    continue
        return output

    async def history_target(
        self,
        target: Target,
        operation: str,
        start: str | None,
        end: str | None,
        limit: int,
        cursor: str | None = None,
    ) -> Page[Activity]:
        check_limit(limit)
        request = binding(
            "hl_history",
            {
                "target": target.model_dump(),
                "operation": operation,
                "start": start,
                "end": end,
                "limit": limit,
            },
        )
        if cursor:
            state = HLHistoryState.model_validate(
                await self.cursors.load(cursor, "hl_history", request)
            )
        else:
            since, until = time_range(start, end)
            warnings = (
                ["Only the 10,000 most recent fills are accessible; older gaps may be incomplete."]
                if operation == "userFillsByTime"
                else []
            )
            state = HLHistoryState(
                target=target,
                operation=operation,
                windows=[HLWindow(start=since, end=until)],
                warnings=warnings,
            )
        if state.ready_key:
            payload = await self.store.cache_get(state.ready_key, int(time.time()))
            if payload is None:
                raise ValueError("Hyperliquid history snapshot expired")
            data = JSON.validate_json(payload)
            if not isinstance(data, list):
                raise ValueError("Invalid Hyperliquid history snapshot")
            state.ready = [Activity.model_validate(row) for row in data[state.ready_offset :]]
        for _ in range(4):
            if state.ready or not state.windows:
                break
            window = state.windows.pop()
            try:
                response = await self.client.query(
                    operation,
                    {"user": target.address, "startTime": window.start, "endTime": window.end},
                )
                rows = records(response.data)
                times = [integer(row.get("time")) for row in rows]
                if any(t < window.start or t > window.end for t in times):
                    raise ProviderError(
                        "invalid_response", "Hyperliquid returned out-of-range history"
                    )
                cap = 2000 if operation == "userFillsByTime" else 500
                if len(rows) >= cap:
                    if window.start == window.end:
                        state.warnings.append(
                            f"{operation}: millisecond cap reached; interval incomplete"
                        )
                    else:
                        cut = max(times)
                        if cut >= window.end or cut < window.start:
                            cut = (window.start + window.end) // 2
                        state.windows.extend(
                            [
                                HLWindow(start=window.start, end=cut),
                                HLWindow(start=cut + 1, end=window.end),
                            ]
                        )
                        continue
                quotes = await self.quotes(rows) if operation == "userFillsByTime" and rows else {}
                saved_wallets = await self.store.list_wallets()
                labels = {w.address: w.label for w in saved_wallets}
                counts: dict[str, int] = {}
                for row in rows:
                    try:
                        for candidate in ("user", "destination", "vault"):
                            delta = obj(row.get("delta", {}))
                            address = text(delta.get(candidate)).lower()
                            local = await self.store.get_label("hyperliquid", address)
                            if local:
                                labels[address] = local.label
                        normalized, issues = normalize_event(
                            operation,
                            row,
                            target.address,
                            target.label,
                            response.provenance,
                            quotes,
                            labels,
                            {w.address for w in saved_wallets},
                        )
                        state.warnings.extend(issues)
                        event_id = normalized[0].id
                        ordinal = counts.get(event_id, 0)
                        counts[event_id] = ordinal + 1
                        if ordinal:
                            for event in normalized:
                                event.id += f":{ordinal}"
                        state.ready.extend(normalized)
                    except ProviderError as error:
                        state.warnings.append(
                            f"Hyperliquid {operation}: malformed event omitted ({error.code})"
                        )
                state.ready.sort(key=lambda row: (row.time, row.id), reverse=True)
            except ProviderError as error:
                state.warnings.append(
                    f"Hyperliquid {operation}: interval incomplete ({error.code}); {error.hint}"
                )
        if len(state.ready) > limit and state.ready_key is None:
            payload = json.dumps([row.model_dump(mode="json") for row in state.ready])
            state.ready_key = "hl-history:" + hashlib.sha256(payload.encode()).hexdigest()
            await self.store.cache_put(state.ready_key, payload, int(time.time()) + 86400)
            state.ready_offset = 0
        items, state.ready = state.ready[:limit], state.ready[limit:]
        if state.ready_key:
            state.ready_offset += len(items)
        more = bool(state.ready or state.windows)
        if not state.ready:
            state.ready_key, state.ready_offset = None, 0
        state.ready = []  # Remaining rows live once in the immutable shared snapshot blob.
        state.warnings = list(dict.fromkeys(state.warnings))
        next_cursor = (
            await self.cursors.save(
                "hl_history", request, obj(JSON.validate_python(state.model_dump(mode="json")))
            )
            if more
            else None
        )
        warnings = list(state.warnings)
        if more and not items:
            warnings.append(
                "Hyperliquid bounded time-window lookahead is in progress; follow next_cursor"
            )
        return Page(items=items, next_cursor=next_cursor, warnings=warnings)

    async def history(
        self,
        wallet: str,
        operation: str,
        start: str | None = None,
        end: str | None = None,
        limit: int = 25,
        cursor: str | None = None,
    ) -> Page[Activity]:
        # The common merger handles multiple saved accounts without losing time ordering.
        from ledgora_mcp.services.cross_chain import ActivityMerger

        targets, warnings = await self.targets(wallet)
        merger = ActivityMerger(self.store, None, self)
        return await merger.get_targets(
            targets,
            warnings,
            start,
            end,
            None,
            None,
            limit,
            cursor,
            False,
            {"operation": operation, "wallet": wallet},
        )

    async def orders(
        self, wallet: str, limit: int = 25, cursor: str | None = None
    ) -> Page[HLOrder]:
        check_limit(limit)
        request = binding("hl_orders", {"wallet": wallet, "limit": limit})
        state = await self._list_state("hl_orders", request, wallet, cursor)
        steps = 0
        while len(state.ready) < limit and state.index < len(state.targets) and steps < 4:
            target = state.targets[state.index]
            state.index += 1
            steps += 1
            try:
                response = await self.client.query("frontendOpenOrders", {"user": target.address})
                for row in records(response.data):
                    if row.get("side") not in {"B", "A"}:
                        raise ProviderError("invalid_response", "Unknown order side")
                    item = HLOrder(
                        wallet=target.address,
                        wallet_label=target.label,
                        order_id=str(integer(row.get("oid"))),
                        coin=clean_text(text(row.get("coin")), 64),
                        side="buy" if row["side"] == "B" else "sell",
                        size=decimal_text(row.get("sz")),
                        original_size=decimal_text(row["origSz"])
                        if row.get("origSz") is not None
                        else None,
                        limit_price=decimal_text(row.get("limitPx")),
                        trigger_price=decimal_text(row["triggerPx"])
                        if row.get("triggerPx") is not None
                        else None,
                        order_type=clean_text(text(row.get("orderType")), 64),
                        reduce_only=row.get("reduceOnly") is True,
                        is_trigger=row.get("isTrigger") is True,
                        time=ms_time(row.get("timestamp")),
                        provenance=response.provenance,
                    )
                    state.ready.append(JSON.validate_python(item.model_dump(mode="json")))
            except ProviderError as error:
                state.warnings.append(f"Hyperliquid orders: {error.code}; {error.hint}")
        page = await self._list_page("hl_orders", request, state, limit)
        return Page(
            items=[HLOrder.model_validate(i) for i in page.items],
            warnings=page.warnings,
            next_cursor=page.next_cursor,
        )

    async def l1(
        self, wallet: str, limit: int = 25, cursor: str | None = None
    ) -> Page[HLL1Transaction]:
        check_limit(limit)
        request = binding("hl_l1", {"wallet": wallet, "limit": limit})
        state = await self._list_state("hl_l1", request, wallet, cursor)
        state.warnings.append(
            "Explorer returns recent L1 transactions only; full-history paging is undocumented."
        )
        steps = 0
        while len(state.ready) < limit and state.index < len(state.targets) and steps < 4:
            target = state.targets[state.index]
            state.index += 1
            steps += 1
            try:
                response = await self.client.query(
                    "userDetails", {"user": target.address}, explorer=True
                )
                for row in records(obj(response.data).get("txs")):
                    action = row.get("action")
                    action_type = (
                        text(obj(action).get("type"))
                        if isinstance(action, dict)
                        else "positional_action"
                    )
                    tx_hash = text(row.get("hash"))
                    from ledgora_mcp.safety import validate_tx_hash

                    validate_tx_hash("hyperliquid", tx_hash)
                    item = HLL1Transaction(
                        wallet=target.address,
                        wallet_label=target.label,
                        user=text(row.get("user")),
                        tx_hash=tx_hash,
                        time=ms_time(row.get("time")),
                        block=integer(row.get("block")),
                        action_type=clean_text(action_type, 64),
                        status="failed"
                        if row.get("error") is not None
                        else "success"
                        if "error" in row
                        else "unknown",
                        error=None
                        if row.get("error") is None
                        else clean_text(
                            text(row["error"])
                            if isinstance(row["error"], str)
                            else json.dumps(row["error"], sort_keys=True),
                            256,
                        ),
                        provenance=response.provenance.model_copy(
                            update={
                                "explorer_url": f"https://app.hyperliquid.xyz/explorer/tx/{tx_hash}"
                            }
                        ),
                    )
                    state.ready.append(JSON.validate_python(item.model_dump(mode="json")))
            except ProviderError as error:
                state.warnings.append(f"Hyperliquid Explorer: {error.code}; {error.hint}")
        state.ready.sort(key=lambda row: text(obj(row).get("time")), reverse=True)
        page = await self._list_page("hl_l1", request, state, limit)
        return Page(
            items=[HLL1Transaction.model_validate(i) for i in page.items],
            warnings=page.warnings,
            next_cursor=page.next_cursor,
        )

    async def market(self, coin: str) -> HLMarket | Failure:
        try:
            dex = coin.split(":", 1)[0] if ":" in coin else ""
            response = await self.client.query("metaAndAssetCtxs", {"dex": dex})
            if not isinstance(response.data, list) or len(response.data) != 2:
                raise ProviderError("invalid_response", "Unexpected perpetual market context")
            universe = records(obj(response.data[0]).get("universe"))
            index = next((i for i, row in enumerate(universe) if row.get("name") == coin), None)
            contexts = records(response.data[1])
            if index is None or index >= len(contexts):
                raise ProviderError("not_found", "Perpetual market identifier was not found")
            context = contexts[index]
            book = await self.client.query("l2Book", {"coin": coin})
            levels = obj(book.data).get("levels")
            if not isinstance(levels, list) or len(levels) != 2:
                raise ProviderError("invalid_response", "Invalid order book")

            def side(value: JsonValue) -> list[HLBookLevel]:
                return [
                    HLBookLevel(
                        price=decimal_text(row.get("px")),
                        size=decimal_text(row.get("sz")),
                        orders=integer(row.get("n")),
                    )
                    for row in records(value)[:5]
                ]

            until = int(datetime.now(UTC).timestamp() * 1000)
            funding = await self.client.query(
                "fundingHistory", {"coin": coin, "startTime": until - 86400000, "endTime": until}
            )
            points = [
                MetricPoint(
                    time=ms_time(row.get("time")), value=decimal_text(row.get("fundingRate"))
                )
                for row in records(funding.data)
            ]
            return HLMarket(
                coin=coin,
                mark_price=decimal_text(context.get("markPx")),
                oracle_price=decimal_text(context["oraclePx"])
                if context.get("oraclePx") is not None
                else None,
                funding_rate=decimal_text(context.get("funding")),
                open_interest=decimal_text(context.get("openInterest")),
                volume_24h=decimal_text(context.get("dayNtlVlm")),
                bids=side(levels[0]),
                asks=side(levels[1]),
                funding_history=points,
                as_of=ms_time(obj(book.data).get("time")),
                provenance=response.provenance,
            )
        except ProviderError as error:
            return error.output("hyperliquid")

    async def transaction(
        self, tx_hash: str, *, explanation: bool = False
    ) -> TransactionInfo | Failure:
        from ledgora_mcp.safety import validate_address, validate_tx_hash

        tx_hash = validate_tx_hash("hyperliquid", tx_hash).lower()
        try:
            response = await self.client.query("txDetails", {"hash": tx_hash}, explorer=True)
            raw = obj(response.data).get("tx")
            if raw is None:
                raise ProviderError("not_found", "HyperCore transaction was not found")
            tx = obj(raw)
            sender = validate_address("hyperliquid", text(tx.get("user")))
            occurred = ms_time(tx.get("time"))
            if "error" not in tx:
                raise ProviderError(
                    "invalid_response", "Explorer execution status was not supplied"
                )
            action = tx.get("action")
            action_type = (
                clean_text(text(obj(action).get("type")), 64)
                if isinstance(action, dict)
                else "positional_action"
            )
            recipient = None
            if isinstance(action, dict) and isinstance(action.get("destination"), str):
                try:
                    recipient = validate_address("hyperliquid", text(action["destination"]))
                except ValueError:
                    pass
            wallets = await self.store.list_wallets()
            labels = {w.address: w.label for w in wallets}
            movements: list[Activity] = []
            warnings = [
                "Explorer action/status coverage is separate from retained Info movement history.",
                "Verified fill/ledger fees appear as fee activities; no EVM gas fee is inferred.",
            ]
            tick = integer(tx.get("time"))
            until = min(tick + 1000, int(datetime.now(UTC).timestamp() * 1000))
            for operation in ("userFillsByTime", "userNonFundingLedgerUpdates"):
                try:
                    data = await self.client.query(
                        operation,
                        {"user": sender, "startTime": max(0, tick - 1000), "endTime": until},
                    )
                    all_rows = records(data.data)
                    if len(all_rows) >= (2000 if operation == "userFillsByTime" else 500):
                        warnings.append(
                            f"{operation}: response cap reached; movements may be partial"
                        )
                    rows = [row for row in all_rows if text(row.get("hash")).lower() == tx_hash]
                    quotes = (
                        await self.quotes(rows) if rows and operation == "userFillsByTime" else {}
                    )
                    for row in rows:
                        events, issues = normalize_event(
                            operation,
                            row,
                            sender,
                            labels.get(sender),
                            data.provenance,
                            quotes,
                            labels,
                            set(labels),
                        )
                        movements.extend(events)
                        warnings.extend(issues)
                except ProviderError as error:
                    warnings.append(
                        f"{operation}: matching movement read unavailable ({error.code})"
                    )
            if not movements:
                warnings.append(
                    "No matching retained Info rows; absence does not prove no movement"
                )
            info = TransactionInfo(
                chain="hyperliquid",
                tx_hash=tx_hash,
                status="success" if tx["error"] is None else "failed",
                block=integer(tx.get("block")),
                time=occurred,
                sender=sender,
                recipient=recipient,
                fee=None,
                movements=movements,
                method=action_type,
                provenance=response.provenance,
                warnings=list(dict.fromkeys(warnings)),
            )
            if explanation:
                info.summary = (
                    f"HyperCore {json.dumps(action_type)} has Explorer status {info.status}; "
                    f"Included {len(movements)} retained Info activity records. "
                    "Fees are not guessed from the action payload."
                )
            return info
        except ProviderError as error:
            return error.output("hyperliquid")
