"""Bounded merges of EVM and HyperCore pages with private immutable cursors."""

from typing import TYPE_CHECKING, get_args

from pydantic import Field

from ledgora_mcp.chains import CHAINS
from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import JSON, obj
from ledgora_mcp.models import Activity, Balance, Model, Page, ValueTotals
from ledgora_mcp.services.activity import ActivityService
from ledgora_mcp.services.activity_safety import ActivitySafety
from ledgora_mcp.services.asset_ids import supports_asset, validate_asset
from ledgora_mcp.services.balances import BalanceService
from ledgora_mcp.services.evm_common import Cursors, Target, binding, check_limit, resolve_targets
from ledgora_mcp.services.explorers import M4_CHAINS, STREAMS
from ledgora_mcp.store import Store

if TYPE_CHECKING:
    from ledgora_mcp.models import ChainStatus, Failure, TokenHolder, TokenInfo, TransactionInfo
    from ledgora_mcp.services.chain_status import ChainStatusService
    from ledgora_mcp.services.explorers import ExplorerService
    from ledgora_mcp.services.hyperliquid import HyperliquidService
    from ledgora_mcp.services.pricing import PricingService
    from ledgora_mcp.services.solana import SolanaService
    from ledgora_mcp.services.tokens import TokenService
    from ledgora_mcp.services.transactions import TransactionService


class Source(Model):
    target: Target
    operation: str
    started: bool = False
    done: bool = False
    cursor: str | None = None
    buffer: list[Activity] = Field(default_factory=list)


class MergeState(Model):
    sources: list[Source]
    start: str
    end: str
    warnings: list[str] = Field(default_factory=list)


class ActivityMerger:
    def __init__(
        self,
        store: Store,
        evm: ActivityService | None,
        hl: "HyperliquidService",
        solana: "SolanaService | None" = None,
        explorers: "ExplorerService | None" = None,
        pricing: "PricingService | None" = None,
    ) -> None:
        self.store, self.evm, self.hl = store, evm, hl
        self.safety = ActivitySafety(store, evm.router if evm is not None else None)
        self.solana = solana
        self.explorers = explorers
        self.pricing = pricing
        self.cursors = Cursors(store)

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
        targets, warnings = await resolve_targets(
            self.store, wallet, chains, families={"evm", "hyperliquid", "solana", *M4_CHAINS}
        )
        return await self.get_targets(
            targets,
            warnings,
            start,
            end,
            types,
            asset,
            limit,
            cursor,
            value,
            {"wallet": wallet, "chains": chains},
        )

    async def get_targets(
        self,
        targets: list[Target],
        warnings: list[str],
        start: str | None,
        end: str | None,
        types: list[str] | None,
        asset: str | None,
        limit: int,
        cursor: str | None,
        value: bool,
        extra: dict[str, object],
    ) -> Page[Activity]:
        check_limit(limit)
        if types is not None and any(
            t not in get_args(Activity.model_fields["type"].annotation) for t in types
        ):
            raise ValueError("Unknown activity type")
        request = binding(
            "activity_merge",
            {
                **extra,
                "start": start,
                "end": end,
                "types": types,
                "asset": asset,
                "limit": limit,
                "value": value,
            },
        )
        if cursor:
            state = MergeState.model_validate(
                await self.cursors.load(cursor, "activity_merge", request)
            )
            if any(source.target.chain not in {c.key for c in CHAINS} for source in state.sources):
                raise ValueError("Cursor references an unsupported chain; start a new query")
        else:
            from ledgora_mcp.normalize.hyperliquid import ms_time
            from ledgora_mcp.services.hyperliquid import time_range

            since, until = time_range(start, end)
            if asset is not None and targets and len({t.chain for t in targets}) == 1:
                if targets[0].chain != "hyperliquid":
                    validate_asset(targets[0].chain, asset)
            sources: list[Source] = []
            selected_operation = extra.get("operation")
            for target in targets:
                if asset is not None and not supports_asset(target.chain, asset):
                    continue
                operations = (
                    [str(selected_operation)]
                    if selected_operation
                    else [
                        "userFillsByTime",
                        "userFunding",
                        "userNonFundingLedgerUpdates",
                    ]
                    if target.chain == "hyperliquid"
                    else STREAMS[target.chain]
                    if target.chain in M4_CHAINS
                    else ["solana"]
                    if target.chain == "solana"
                    else ["evm"]
                )
                sources.extend(
                    Source(target=target, operation=operation) for operation in operations
                )
            state = MergeState(
                sources=sources,
                warnings=warnings,
                start=ms_time(since).isoformat(),
                end=ms_time(until).isoformat(),
            )
        output: list[Activity] = []
        calls = 0
        while len(output) < limit:
            for source in state.sources:
                if not source.buffer and not source.done and calls < 8:
                    calls += 1
                    try:
                        if source.operation == "evm":
                            if self.evm is None:
                                raise ProviderError(
                                    "unsupported_chain", "EVM service is unavailable"
                                )
                            page = await self.evm.get(
                                source.target.address,
                                [source.target.chain],
                                state.start,
                                state.end,
                                types,
                                asset,
                                min(limit, 25),
                                source.cursor,
                                False,
                            )
                        elif source.target.chain in M4_CHAINS:
                            if self.explorers is None:
                                raise ProviderError(
                                    "unsupported_chain", "Explorer service unavailable"
                                )
                            page = await self.explorers.history_target(
                                source.target,
                                source.operation,
                                state.start,
                                state.end,
                                min(limit, 25),
                                source.cursor,
                            )
                        elif source.operation == "solana":
                            if self.solana is None:
                                raise ProviderError(
                                    "unsupported_chain", "Solana service is unavailable"
                                )
                            page = await self.solana.history_target(
                                source.target, state.start, state.end, min(limit, 25), source.cursor
                            )
                        else:
                            page = await self.hl.history_target(
                                source.target,
                                source.operation,
                                state.start,
                                state.end,
                                min(limit, 25),
                                source.cursor,
                            )
                        source.started = True
                        source.cursor = page.next_cursor
                        source.done = page.next_cursor is None
                        # Keep every returned head for ordering; filter only after popping.
                        source.buffer.extend(page.items)
                        state.warnings.extend(
                            w
                            for w in page.warnings
                            if not ("lookahead" in w.lower() and "next_cursor" in w)
                        )
                    except ProviderError as error:
                        source.done = True
                        state.warnings.append(
                            f"{source.target.chain}/{source.operation}: source incomplete "
                            f"({error.code}); {error.hint}"
                        )
            if any(not s.buffer and not s.done for s in state.sources):
                if calls >= 8:
                    break
                continue
            candidates = [source for source in state.sources if source.buffer]
            if not candidates:
                break
            selected = max(candidates, key=lambda s: (s.buffer[0].time, s.buffer[0].id))
            row = selected.buffer.pop(0)
            if selected.operation == "evm":
                row.wallet_label = selected.target.label
            if types is not None and row.type not in types:
                continue
            if (
                asset is not None
                and (
                    row.asset.id != asset
                    if row.chain in {"solana", *M4_CHAINS}
                    else row.asset.id.lower() != asset.lower()
                )
                and str(row.details.get("market", "")).lower() != asset.lower()
            ):
                continue
            output.append(row)
        state.warnings.extend(await self.safety.apply(output))
        if value:
            state.warnings.extend(
                await self.pricing.apply(output, historical=True)
                if self.pricing
                else ["USD pricing service is unavailable"]
            )
        more = any(s.buffer or not s.done for s in state.sources)
        state.warnings = list(dict.fromkeys(state.warnings))
        next_cursor = (
            await self.cursors.save(
                "activity_merge", request, obj(JSON.validate_python(state.model_dump(mode="json")))
            )
            if more
            else None
        )
        warnings = list(state.warnings)
        if more and not output:
            warnings.append("Cross-chain lookahead is in progress; follow next_cursor")
        return Page(items=output, next_cursor=next_cursor, warnings=warnings)


class BalanceMergeState(Model):
    totals: ValueTotals | None = None
    targets: list[Target]
    index: int = 0
    source_cursor: str | None = None
    buffer: list[Balance] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class BalanceMerger:
    def __init__(
        self,
        store: Store,
        evm: BalanceService,
        hl: "HyperliquidService",
        solana: "SolanaService | None" = None,
        explorers: "ExplorerService | None" = None,
        pricing: "PricingService | None" = None,
    ) -> None:
        self.store, self.evm, self.hl = store, evm, hl
        self.solana = solana
        self.explorers = explorers
        self.pricing = pricing
        self.cursors = Cursors(store)

    async def get(
        self,
        wallet: str,
        chains: list[str] | None = None,
        limit: int = 25,
        cursor: str | None = None,
        tokens: list[str] | None = None,
        value: bool = False,
    ) -> Page[Balance]:
        check_limit(limit)
        targets, warnings = await resolve_targets(
            self.store, wallet, chains, families={"evm", "hyperliquid", "solana", *M4_CHAINS}
        )
        if tokens is not None:
            if len(tokens) > 200:
                raise ValueError("At most 200 explicit token identities are supported")
            for token in tokens:
                if not any(supports_asset(t.chain, token) for t in targets):
                    raise ValueError("Token identity is invalid for the requested chains")
        request = binding(
            "balance_merge",
            {"wallet": wallet, "chains": chains, "limit": limit, "tokens": tokens, "value": value},
        )
        state = (
            BalanceMergeState.model_validate(
                await self.cursors.load(cursor, "balance_merge", request)
            )
            if cursor
            else BalanceMergeState(targets=targets, warnings=warnings)
        )
        if any(target.chain not in {c.key for c in CHAINS} for target in state.targets):
            raise ValueError("Cursor references an unsupported chain; start a new query")
        steps = 0
        while len(state.buffer) < limit and state.index < len(state.targets) and steps < 4:
            target = state.targets[state.index]
            steps += 1
            try:
                if target.chain == "hyperliquid":
                    account = await self.hl.account_one(target)
                    state.buffer.extend(account.balances)
                    state.warnings.extend(account.warnings)
                    if tokens is not None:
                        state.warnings.append(
                            "tokens filters cover EVM; HyperCore balances use token IDs"
                        )
                    state.index += 1
                elif target.chain in M4_CHAINS:
                    if self.explorers is None:
                        raise ProviderError("unsupported_chain", "Explorer service unavailable")
                    selected_tokens = (
                        [t for t in tokens if supports_asset(target.chain, t)]
                        if tokens is not None
                        else None
                    )
                    page = await self.explorers.balances(
                        target, limit, state.source_cursor, selected_tokens
                    )
                    state.buffer.extend(page.items)
                    state.warnings.extend(page.warnings)
                    state.source_cursor = page.next_cursor
                    if page.next_cursor is None:
                        state.index += 1
                elif target.chain == "solana":
                    if self.solana is None:
                        raise ProviderError("unsupported_chain", "Solana service is unavailable")
                    selected_tokens = (
                        [t for t in tokens if supports_asset("solana", t)]
                        if tokens is not None
                        else None
                    )
                    page = await self.solana.balances(target, selected_tokens)
                    state.buffer.extend(page.items)
                    state.warnings.extend(page.warnings)
                    state.index += 1
                else:
                    evm_tokens = (
                        [t for t in tokens if t.startswith("0x")] if tokens is not None else None
                    )
                    page = await self.evm.get(
                        target.address,
                        [target.chain],
                        limit,
                        state.source_cursor,
                        evm_tokens,
                        False,
                    )
                    for balance in page.items:
                        balance.wallet_label = target.label
                    state.buffer.extend(page.items)
                    state.warnings.extend(page.warnings)
                    state.source_cursor = page.next_cursor
                    if page.next_cursor is None:
                        state.index += 1
            except ProviderError as error:
                state.warnings.append(
                    f"{target.chain}: balances incomplete ({error.code}); {error.hint}"
                )
                state.index += 1
                state.source_cursor = None
        output, state.buffer = state.buffer[:limit], state.buffer[limit:]
        if value:
            state.warnings.extend(
                await self.pricing.apply(output)
                if self.pricing
                else ["USD pricing service is unavailable"]
            )
        more = bool(state.buffer) or state.index < len(state.targets)
        state.warnings = list(dict.fromkeys(state.warnings))
        if value:
            from ledgora_mcp.services.pricing import totals

            state.totals = totals(
                output, more=more, warnings=state.warnings, previous=state.totals, cumulative=True
            )
            if (
                self.pricing
                and self.pricing.settings.pricing != "off"
                and state.totals.priced_items
            ):
                try:
                    await self.pricing.currency.total(state.totals)
                except ProviderError as error:
                    state.warnings.append("Secondary total conversion unavailable: " + error.code)
        next_cursor = (
            await self.cursors.save(
                "balance_merge", request, obj(JSON.validate_python(state.model_dump(mode="json")))
            )
            if more
            else None
        )
        return Page(
            items=output,
            warnings=state.warnings,
            next_cursor=next_cursor,
            totals=state.totals,
        )


class TransactionDispatcher:
    def __init__(
        self,
        evm: "TransactionService",
        hl: "HyperliquidService",
        solana: "SolanaService | None" = None,
        explorers: "ExplorerService | None" = None,
    ) -> None:
        self.evm, self.hl = evm, hl
        self.solana = solana
        self.explorers = explorers

    async def get(
        self, chain: str, tx_hash: str, *, explanation: bool = False
    ) -> "TransactionInfo | Failure":
        from ledgora_mcp.chains import resolve_chain
        from ledgora_mcp.models import TransactionInfo

        if resolve_chain(chain).key == "hyperliquid":
            result = await self.hl.transaction(tx_hash, explanation=explanation)
        elif resolve_chain(chain).key == "solana" and self.solana is not None:
            result = await self.solana.transaction(tx_hash, explanation=explanation)
        elif resolve_chain(chain).key in M4_CHAINS and self.explorers is not None:
            result = await self.explorers.transaction(
                resolve_chain(chain).key, tx_hash, explanation=explanation
            )
        else:
            result = await self.evm.get(chain, tx_hash, explanation=explanation)
        if isinstance(result, TransactionInfo):
            result.warnings.extend(
                await ActivitySafety(self.evm.store, self.evm.router).apply(result.movements)
            )
            result.warnings = list(dict.fromkeys(result.warnings))
        return result


class MetadataDispatcher:
    """Route token and head reads without adding parsing to tool registration."""

    def __init__(
        self,
        tokens: "TokenService",
        status: "ChainStatusService",
        solana: "SolanaService",
        explorers: "ExplorerService | None" = None,
    ) -> None:
        self.tokens, self.evm_status, self.solana = tokens, status, solana
        self.explorers = explorers

    async def info(self, chain: str, token: str) -> "TokenInfo | Failure":
        from ledgora_mcp.chains import resolve_chain

        if resolve_chain(chain).key == "solana":
            return await self.solana.info(token)
        if resolve_chain(chain).key in M4_CHAINS and self.explorers is not None:
            return await self.explorers.info(resolve_chain(chain).key, token)
        return await self.tokens.info(chain, token)

    async def holders(
        self, chain: str, token: str, limit: int, cursor: str | None
    ) -> "Page[TokenHolder] | Failure":
        from ledgora_mcp.chains import resolve_chain

        if resolve_chain(chain).key == "solana":
            return await self.solana.holders(token, limit, cursor)
        if resolve_chain(chain).key in M4_CHAINS and self.explorers is not None:
            return await self.explorers.holders(resolve_chain(chain).key, token, limit, cursor)
        return await self.tokens.holders(chain, token, limit, cursor)

    async def status(self, chain: str) -> "ChainStatus | Failure":
        from ledgora_mcp.chains import resolve_chain

        if resolve_chain(chain).key == "solana":
            return await self.solana.status()
        if resolve_chain(chain).key in M4_CHAINS and self.explorers is not None:
            return await self.explorers.status(resolve_chain(chain).key)
        return await self.evm_status.get(chain)
