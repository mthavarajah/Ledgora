"""Solana reads and bounded history scans, shared by the core MCP tools."""

from typing import Literal

from pydantic import Field, JsonValue

from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import JSON, integer, obj, records, text, timestamp
from ledgora_mcp.models import (
    Activity,
    Amount,
    Balance,
    ChainStatus,
    Failure,
    Model,
    Page,
    TokenHolder,
    TokenInfo,
    TransactionInfo,
)
from ledgora_mcp.normalize import solana as normalize
from ledgora_mcp.providers.etherscan_compat import RawResult
from ledgora_mcp.providers.solana_rpc import TOKEN_2022_PROGRAM, TOKEN_PROGRAM, SolanaRPC
from ledgora_mcp.safety import validate_address, validate_tx_hash
from ledgora_mcp.services.evm_common import Cursors, Target, binding, check_limit, time_window
from ledgora_mcp.store import Store


class SignatureStream(Model):
    address: str
    before: str | None = None
    heads: list[dict[str, object]] = Field(default_factory=list)
    done: bool = False


class HistoryState(Model):
    sources: list[SignatureStream]
    since: int
    until: int
    ready: list[Activity] = Field(default_factory=list)
    seen: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class SolanaService:
    def __init__(self, rpc: SolanaRPC, store: Store) -> None:
        self.rpc, self.store = rpc, store
        self.cursors = Cursors(store)

    async def labels(self) -> tuple[dict[str, str], set[str]]:
        wallets = await self.store.list_wallets()
        labels = {w.address: w.label for w in wallets if "solana" in w.chains}
        return labels, set(labels)

    async def decorate(self, rows: list[Activity]) -> None:
        labels, saved = await self.labels()
        for row in rows:
            row.wallet_label = labels.get(row.wallet, row.wallet_label)
            if row.counterparty:
                local = await self.store.get_label("solana", row.counterparty)
                row.counterparty_label = local.label if local else labels.get(row.counterparty)
                row.is_internal = row.counterparty in saved

    async def balances(self, target: Target, tokens: list[str] | None = None) -> Page[Balance]:
        address = validate_address("solana", target.address)
        native = await self.rpc.read("getBalance", address)
        output = normalize.balances(
            native.data, address, target.label, native.provenance, native=True
        )
        warnings = [
            "SPL amounts exclude withheld fees and confidential balances; snapshots may span slots"
        ]
        for program in (TOKEN_PROGRAM, TOKEN_2022_PROGRAM):
            try:
                result = await self.rpc.read("getTokenAccountsByOwner", address, program=program)
                rows = normalize.balances(result.data, address, target.label, result.provenance)
                output.extend(r for r in rows if tokens is None or r.asset.id in tokens)
            except ProviderError as error:
                warnings.append(
                    f"solana: token program {program} balances incomplete ({error.code})"
                )
        return Page(items=output, warnings=warnings, next_cursor=None)

    async def dated_transaction(self, signature: str) -> tuple[RawResult, dict[str, JsonValue]]:
        result = await self.rpc.read("getTransaction", signature)
        if result.data is None:
            raise ProviderError(
                "transaction_unavailable",
                "Transaction is unavailable or pruned at this RPC",
                "solana_rpc",
            )
        tx = obj(result.data)
        if tx.get("meta") is None:
            raise ProviderError(
                "transaction_unavailable",
                "Transaction execution metadata unavailable",
                "solana_rpc",
            )
        if tx.get("blockTime") is None:
            try:
                block = await self.rpc.read("getBlockTime", slot=integer(tx.get("slot")))
                tx = {**tx, "blockTime": block.data}
            except ProviderError:
                pass
        return result, tx

    async def history_target(
        self, target: Target, start: str | None, end: str | None, limit: int, cursor: str | None
    ) -> Page[Activity]:
        check_limit(limit)
        address = validate_address("solana", target.address)
        request = binding(
            "solana_history", {"address": address, "start": start, "end": end, "limit": limit}
        )
        if cursor:
            state = HistoryState.model_validate(
                await self.cursors.load(cursor, "solana_history", request)
            )
        else:
            since, until = time_window(start, end)
            addresses = [address]
            warnings = [
                "RPC retention/current token accounts limit history; closed accounts may be absent",
                "SPL and Token-2022 changes are net wallet deltas, not an instruction trace",
            ]
            for program in (TOKEN_PROGRAM, TOKEN_2022_PROGRAM):
                try:
                    result = await self.rpc.read(
                        "getTokenAccountsByOwner", address, program=program
                    )
                    addresses.extend(
                        text(r.get("pubkey")) for r in records(obj(result.data).get("value"))
                    )
                except ProviderError as error:
                    warnings.append(
                        f"solana: token-account history discovery incomplete ({error.code})"
                    )
            state = HistoryState(
                sources=[SignatureStream(address=a) for a in dict.fromkeys(addresses)],
                since=since,
                until=until,
                warnings=warnings,
            )
        output: list[Activity] = []
        calls = 0
        seen = set(state.seen)
        while len(output) < limit:
            if state.ready:
                output.append(state.ready.pop(0))
                continue
            for source in state.sources:
                if not source.heads and not source.done and calls < 8:
                    calls += 1
                    try:
                        result = await self.rpc.read(
                            "getSignaturesForAddress",
                            source.address,
                            before=source.before,
                            limit=min(4, limit),
                        )
                        batch = records(result.data)
                        if not batch:
                            source.done = True
                            continue
                        last = text(batch[-1].get("signature"))
                        if source.before == last:
                            source.done = True
                            state.warnings.append(
                                "solana: signature pagination did not advance; source incomplete"
                            )
                            continue
                        source.before = last
                        source.heads = [dict(r) for r in batch]
                        if len(batch) < min(4, limit):
                            source.done = True
                    except ProviderError as error:
                        source.done = True
                        state.warnings.append(f"solana: signature source incomplete ({error.code})")
            if any(not s.heads and not s.done for s in state.sources) or calls >= 8:
                break
            candidates = [s for s in state.sources if s.heads]
            if not candidates:
                break
            # Slot order remains useful when the RPC omits blockTime.
            source = max(
                candidates, key=lambda s: integer(JSON.validate_python(s.heads[0].get("slot")))
            )
            head = source.heads.pop(0)
            signature = validate_tx_hash("solana", str(head.get("signature", "")))
            if signature in seen:
                continue
            seen.add(signature)
            state.seen.append(signature)
            time_value = JSON.validate_python(head.get("blockTime"))
            if time_value is not None and integer(time_value) < state.since:
                source.heads.clear()
                source.done = True
                continue
            if time_value is not None and integer(time_value) > state.until:
                continue
            calls += 1
            try:
                result, tx = await self.dated_transaction(signature)
                rows, warnings = normalize.movements(
                    tx, signature, address, result.provenance, target.label
                )
                state.warnings.extend(warnings)
                state.ready.extend(
                    r for r in rows if state.since <= int(r.time.timestamp()) <= state.until
                )
            except ProviderError as error:
                state.warnings.append(
                    f"solana: transaction {signature} skipped ({error.code}); history incomplete"
                )
        await self.decorate(output)
        state.warnings = list(dict.fromkeys(state.warnings))
        more = bool(state.ready) or any(s.heads or not s.done for s in state.sources)
        next_cursor = (
            await self.cursors.save(
                "solana_history", request, obj(JSON.validate_python(state.model_dump(mode="json")))
            )
            if more
            else None
        )
        warnings = list(state.warnings)
        if more and not output:
            warnings.append("Solana lookahead is in progress; follow next_cursor")
        return Page(items=output, warnings=warnings, next_cursor=next_cursor)

    async def transaction(
        self, signature: str, *, explanation: bool = False
    ) -> TransactionInfo | Failure:
        signature = validate_tx_hash("solana", signature)
        try:
            result, tx = await self.dated_transaction(signature)
            meta = obj(tx["meta"])
            account_keys = normalize.keys(tx)
            owners = set(normalize.token_owners(meta, account_keys).values())
            pre, post = meta.get("preBalances"), meta.get("postBalances")
            if (
                not isinstance(pre, list)
                or not isinstance(post, list)
                or len(pre) != len(post)
                or len(pre) != len(account_keys)
            ):
                raise ProviderError(
                    "invalid_response", "Inconsistent Solana account balance arrays"
                )
            owners.update(k for k, a, b in zip(account_keys, pre, post, strict=True) if a != b)
            owners.add(account_keys[0])
            movements: list[Activity] = []
            warnings = [
                "Net account perspectives: debit/credit rows describe the same economic movement"
            ]
            for wallet in sorted(owners):
                rows, notes = normalize.movements(tx, signature, wallet, result.provenance)
                movements.extend(rows)
                warnings.extend(notes)
            await self.decorate(movements)
            status: Literal["failed", "success"] = (
                "failed" if meta.get("err") is not None else "success"
            )
            fee = Amount.from_raw(str(integer(meta.get("fee"))), 9)
            summary = (
                f"Solana transaction {signature} {status}; "
                f"fee payer {account_keys[0]} paid {fee.value} SOL. "
                "Movements show net account changes, including possible rent effects."
                if explanation
                else None
            )
            return TransactionInfo(
                chain="solana",
                tx_hash=signature,
                status=status,
                block=integer(tx.get("slot")),
                time=timestamp(tx["blockTime"]) if tx.get("blockTime") is not None else None,
                sender=account_keys[0],
                recipient=None,
                fee=fee,
                movements=movements,
                method=None,
                summary=summary,
                provenance=result.provenance,
                warnings=list(dict.fromkeys(warnings)),
            )
        except ProviderError as error:
            return error.output("solana")

    async def info(self, mint: str) -> TokenInfo | Failure:
        mint = validate_address("solana", mint)
        try:
            result = await self.rpc.read("getTokenSupply", mint)
            info = obj(obj(result.data).get("value"))
            decimals = integer(info.get("decimals"))
            return TokenInfo(
                asset=normalize.asset(mint, decimals),
                supply=Amount.from_raw(str(integer(info.get("amount"))), decimals),
                provenance=result.provenance,
                warnings=[
                    "RPC supply has no verified symbol, name or holder count; none is guessed"
                ],
            )
        except ProviderError as error:
            return error.output("solana")

    async def holders(
        self, mint: str, limit: int, cursor: str | None
    ) -> Page[TokenHolder] | Failure:
        check_limit(limit)
        mint = validate_address("solana", mint)
        request = binding("solana_holders", {"mint": mint, "limit": limit})
        try:
            if cursor:
                state = await self.cursors.load(cursor, "solana_holders", request)
                rows = [TokenHolder.model_validate(r) for r in records(state.get("rows"))]
            else:
                result = await self.rpc.read("getTokenLargestAccounts", mint)
                rows = [
                    TokenHolder(
                        chain="solana",
                        address=text(r.get("address")),
                        rank=i + 1,
                        asset=normalize.asset(mint, integer(r.get("decimals"))),
                        amount=Amount.from_raw(
                            str(integer(r.get("amount"))), integer(r.get("decimals"))
                        ),
                        provenance=result.provenance,
                    )
                    for i, r in enumerate(records(obj(result.data).get("value"))[:20])
                ]
            next_cursor = (
                await self.cursors.save(
                    "solana_holders",
                    request,
                    {"rows": [r.model_dump(mode="json") for r in rows[limit:]]},
                )
                if len(rows) > limit
                else None
            )
            return Page(
                items=rows[:limit],
                next_cursor=next_cursor,
                warnings=["Top 20 token accounts; owners are not aggregated; list is incomplete"],
            )
        except ProviderError as error:
            return error.output("solana")

    async def status(self) -> ChainStatus | Failure:
        try:
            result = await self.rpc.read("getSlot")
            slot = integer(result.data)
            when = await self.rpc.read("getBlockTime", slot=slot)
            if when.data is None:
                raise ProviderError(
                    "time_unavailable", "Finalized slot block time unavailable", "solana_rpc"
                )
            return ChainStatus(
                chain="solana",
                block=slot,
                time=timestamp(when.data),
                gas_price=None,
                provenance=result.provenance,
                warnings=["Finalized slot; fee estimate is not supplied by this tool"],
            )
        except ProviderError as error:
            return error.output("solana")
