"""TRON and NEAR orchestration; core tools never return provider JSON."""

from typing import Literal

from pydantic import Field, JsonValue

from ledgora_mcp.config import Settings
from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import JSON, integer, obj, records, text
from ledgora_mcp.models import (
    Activity,
    Amount,
    Asset,
    Balance,
    ChainStatus,
    Failure,
    Model,
    Page,
    TokenHolder,
    TokenInfo,
    TransactionInfo,
)
from ledgora_mcp.normalize import near, tron
from ledgora_mcp.normalize.exact import epoch_time
from ledgora_mcp.providers.etherscan_compat import RawResult
from ledgora_mcp.providers.nearblocks import NearBlocks
from ledgora_mcp.providers.tronscan import Tronscan
from ledgora_mcp.safety import clean_text, validate_address, validate_tx_hash
from ledgora_mcp.services.evm_common import Cursors, Target, binding, check_limit, time_window
from ledgora_mcp.store import Store

M4_CHAINS = {"tron", "near"}
STREAMS = {
    "tron": ["trx", "trc20", "tronfees"],
    "near": ["receipts", "fts", "txns"],
}


class ExplorerState(Model):
    marker: str | None = None
    offset: int = 0
    occurrences: dict[str, int] = Field(default_factory=dict)
    ready: list[Activity] = Field(default_factory=list)
    done: bool = False
    since: int = 0
    until: int = 0
    warnings: list[str] = Field(default_factory=list)


class ExplorerBalances(Model):
    initialized: bool = False
    done: bool = False
    marker: str | None = None
    offset: int = 0
    buffer: list[Balance] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ExplorerService:
    def __init__(self, settings: Settings, store: Store) -> None:
        self.store = store
        self.cursors = Cursors(store)
        self.tron = Tronscan(settings, store)
        self.near = NearBlocks(settings, store)

    async def close(self) -> None:
        await self.tron.close()
        await self.near.close()

    async def decorate(self, rows: list[Activity]) -> None:
        wallets = await self.store.list_wallets()
        for row in rows:
            labels = {w.address: w.label for w in wallets if row.chain in w.chains}
            row.wallet_label = labels.get(row.wallet, row.wallet_label)
            if row.counterparty:
                label = await self.store.get_label(row.chain, row.counterparty)
                row.counterparty_label = (
                    label.label if label else labels.get(row.counterparty, row.counterparty_label)
                )
                row.is_internal = row.counterparty in labels

    def balance(
        self,
        target: Target,
        asset: Asset,
        amount: Amount,
        result: RawResult,
        block: int | None = None,
    ) -> Balance:
        return Balance(
            chain=target.chain,
            wallet=target.address,
            wallet_label=target.label,
            asset=asset,
            amount=amount,
            as_of=result.provenance.fetched_at,
            block=block,
            value=None,
            provenance=result.provenance,
        )

    async def balances(
        self, target: Target, limit: int, cursor: str | None, tokens: list[str] | None = None
    ) -> Page[Balance]:
        check_limit(limit)
        address = validate_address(target.chain, target.address)
        request = binding(
            "explorer_balances", {"target": target.model_dump(), "limit": limit, "tokens": tokens}
        )
        state = (
            ExplorerBalances.model_validate(
                await self.cursors.load(cursor, "explorer_balances", request)
            )
            if cursor
            else ExplorerBalances()
        )
        if not state.initialized:
            if target.chain == "near":
                result = await self.near.read("balance", address)
                data = obj(obj(result.data).get("data"))
                state.buffer.append(
                    self.balance(
                        target,
                        near.native(),
                        Amount.from_raw(str(integer(data.get("amount"))), 24),
                        result,
                    )
                )
                state.warnings.append("NEAR includes storage reserve; staked NEAR is excluded")
            else:
                result = await self.tron.read("account", address)
                state.buffer.append(
                    self.balance(
                        target,
                        tron.native(),
                        Amount.from_raw(str(integer(obj(result.data).get("balance"))), 6),
                        result,
                    )
                )
                state.warnings.append("TRX liquid balance excludes frozen/staked resources")
            state.initialized = True
        if len(state.buffer) < limit and not state.done:
            try:
                if target.chain == "near":
                    result = await self.near.read(
                        "holdings", address, cursor=state.marker, limit=min(limit, 100)
                    )
                    data = obj(result.data)
                    for record in records(data.get("data") or []):
                        try:
                            identity = near.asset(
                                text(record.get("contract")), obj(record.get("meta") or {})
                            )
                            row = self.balance(
                                target,
                                identity,
                                Amount.from_raw(
                                    str(integer(record.get("amount"))), identity.decimals or 0
                                ),
                                result,
                            )
                            if tokens is None or row.asset.id in tokens:
                                state.buffer.append(row)
                        except ProviderError:
                            state.warnings.append(
                                "NEAR token metadata missing decimals; affected holding omitted"
                            )
                    next_marker = text(obj(data.get("meta") or {}).get("next_page")) or None
                    if next_marker == state.marker and next_marker:
                        raise ProviderError(
                            "invalid_response", "NearBlocks balance cursor did not advance"
                        )
                    state.marker = next_marker
                    state.done = not next_marker
                else:
                    result = await self.tron.read(
                        "holdings", address, offset=state.offset, limit=min(limit, 50)
                    )
                    data = obj(result.data)
                    batch = records(data.get("data") or [])
                    for record in batch:
                        identity = tron.asset(record)
                        if identity.id == "native":
                            continue
                        row = self.balance(
                            target,
                            identity,
                            Amount.from_raw(
                                str(integer(record.get("balance"))), identity.decimals or 0
                            ),
                            result,
                        )
                        if tokens is None or row.asset.id in tokens:
                            state.buffer.append(row)
                    state.offset += len(batch)
                    state.done = len(batch) < min(limit, 50) or state.offset >= integer(
                        data.get("total", state.offset)
                    )
                    if state.offset > 10000 - min(limit, 50):
                        state.done = True
                        state.warnings.append(
                            "TRON 10000-result window reached; holdings may be incomplete"
                        )
            except ProviderError as error:
                state.done = True
                state.warnings.append(f"{target.chain}: token balances incomplete ({error.code})")
        output, state.buffer = state.buffer[:limit], state.buffer[limit:]
        more = bool(state.buffer) or not state.done
        token = (
            await self.cursors.save(
                "explorer_balances",
                request,
                obj(JSON.validate_python(state.model_dump(mode="json"))),
            )
            if more
            else None
        )
        return Page(items=output, next_cursor=token, warnings=list(dict.fromkeys(state.warnings)))

    async def history_target(
        self,
        target: Target,
        operation: str,
        start: str | None,
        end: str | None,
        limit: int,
        cursor: str | None,
    ) -> Page[Activity]:
        check_limit(limit)
        validate_address(target.chain, target.address)
        if operation not in STREAMS[target.chain]:
            raise ValueError("Unsupported explorer history stream")
        request = binding(
            "explorer_history",
            {
                "target": target.model_dump(),
                "operation": operation,
                "start": start,
                "end": end,
                "limit": limit,
            },
        )
        if cursor:
            state = ExplorerState.model_validate(
                await self.cursors.load(cursor, "explorer_history", request)
            )
        else:
            since, until = time_window(start, end)
            state = ExplorerState(since=since, until=until)
            if target.chain == "tron":
                state.warnings.append(
                    "TRON history has a 10000-result window; fees use transaction details"
                )
        if len(state.ready) < limit and not state.done:
            if target.chain == "near":
                result = await self.near.read(
                    operation,
                    target.address,
                    cursor=state.marker,
                    limit=min(limit, 100),
                    before_ns=(state.until + 1) * 1000000000,
                )
                data = obj(result.data)
                batch = records(data.get("data") or [])
                times = []
                for record in batch:
                    ns = record.get("block_timestamp", record.get("included_in_block_timestamp"))
                    if ns is not None:
                        times.append(epoch_time(ns, 1000000000))
                    try:
                        row = near.event(
                            record,
                            target.address,
                            result.provenance,
                            stream=operation,
                            label=target.label,
                        )
                    except ProviderError:
                        state.warnings.append(
                            "NEAR metadata missing; event omitted, history incomplete"
                        )
                        continue
                    if row:
                        state.ready.append(row)
                next_marker = text(obj(data.get("meta") or {}).get("next_page")) or None
            else:
                page_size = min(limit, 3 if operation == "tronfees" else 50)
                result = await self.tron.read(
                    "transactions" if operation == "tronfees" else operation,
                    target.address,
                    offset=state.offset,
                    limit=page_size,
                    start_ms=state.since * 1000,
                    end_ms=(state.until + 1) * 1000 - 1,
                )
                data = obj(result.data)
                batch = records(
                    data.get("token_transfers" if operation == "trc20" else "data") or []
                )
                times = []
                duplicate_counts = state.occurrences
                for record in batch:
                    if operation == "tronfees":
                        times.append(epoch_time(record.get("timestamp"), 1000))
                        if record.get("ownerAddress") != target.address:
                            continue
                        detail = await self.tron.read(
                            "transaction", tx_hash=text(record.get("hash"))
                        )
                        row = tron.fee_activity(
                            obj(detail.data), target.address, detail.provenance, target.label
                        )
                    else:
                        times.append(
                            epoch_time(
                                record.get(
                                    "block_ts" if operation == "trc20" else "block_timestamp"
                                ),
                                1000,
                            )
                        )
                        row = tron.transfer(
                            record,
                            target.address,
                            result.provenance,
                            token=operation == "trc20",
                            label=target.label,
                        )
                        if row:
                            count = duplicate_counts.get(row.id, 0)
                            duplicate_counts[row.id] = count + 1
                            row.id += f":occurrence:{count}"
                    if row:
                        state.ready.append(row)
                state.offset += len(batch)
                next_marker = str(state.offset) if len(batch) == page_size else None
                if state.offset > 10000 - page_size:
                    next_marker = None
                    state.warnings.append(
                        "TRON result cap; history incomplete; narrow the time range"
                    )
            if next_marker and next_marker == state.marker:
                raise ProviderError("invalid_response", "Explorer cursor did not advance")
            state.marker = next_marker
            state.done = not next_marker or bool(
                times and min(t.timestamp() for t in times) < state.since
            )
            state.ready = [
                r for r in state.ready if state.since <= int(r.time.timestamp()) <= state.until
            ]
            state.ready.sort(key=lambda r: (r.time, r.id), reverse=True)
        output, state.ready = state.ready[:limit], state.ready[limit:]
        await self.decorate(output)
        more = bool(state.ready) or not state.done
        next_cursor = (
            await self.cursors.save(
                "explorer_history",
                request,
                obj(JSON.validate_python(state.model_dump(mode="json"))),
            )
            if more
            else None
        )
        warnings = list(dict.fromkeys(state.warnings))
        if more and not output:
            warnings.append("Explorer lookahead is in progress; follow next_cursor")
        return Page(items=output, next_cursor=next_cursor, warnings=warnings)

    async def transaction(
        self, chain: str, tx_hash: str, *, explanation: bool = False
    ) -> TransactionInfo | Failure:
        tx_hash = validate_tx_hash(chain, tx_hash)
        try:
            warnings = []
            method: str | None
            state: Literal["success", "failed", "pending"]
            details: dict[str, JsonValue] = {}
            movements: list[Activity] = []
            if chain == "tron":
                result = await self.tron.read("transaction", tx_hash=tx_hash)
                tx = obj(result.data)
                if not tx.get("hash"):
                    raise ProviderError("not_found", "TRON transaction not found", "tronscan")
                sender = text(tx.get("ownerAddress"))
                recipient = text(tx.get("toAddress")) or None
                state = (
                    "pending"
                    if not tx.get("confirmed")
                    else "success"
                    if tx.get("contractRet") == "SUCCESS" and not tx.get("revert")
                    else "failed"
                )
                when = epoch_time(tx.get("timestamp"), 1000)
                block = integer(tx.get("block"))
                fee = tron.network_fee(tx)
                movements = tron.transaction_movements(tx, result.provenance)
                method = clean_text(
                    text(obj(tx.get("trigger_info") or {}).get("method")), 128
                ) or str(tx.get("contractType"))
                warnings.extend(
                    [
                        "TRON uses decoded transfers; full execution traces are not reconstructed",
                        "Fee sums resource burns; historical receipt data may be partial",
                    ]
                )
                details = {
                    "execution_result": tx.get("contractRet"),
                    "confirmed": tx.get("confirmed"),
                    "fee_partial": True,
                }
            else:
                result = await self.near.read("transaction", tx_hash=tx_hash)
                tx = obj(obj(result.data).get("data"))
                sender = text(tx.get("signer_account_id"))
                recipient = text(tx.get("receiver_account_id")) or None
                state = (
                    "success" if obj(tx.get("outcomes") or {}).get("status") is True else "failed"
                )
                when = epoch_time(tx.get("block_timestamp"), 1000000000)
                block = integer(obj(tx.get("block")).get("block_height"))
                fee = Amount.from_raw(
                    str(integer(obj(tx.get("outcomes_agg") or {}).get("transaction_fee"))), 24
                )
                actions = records(tx.get("actions") or [])
                method = clean_text(text(actions[0].get("method")), 128) if actions else None
                tree = await self.near.read("tree", tx_hash=tx_hash)
                events, summaries = near.receipt_tree(obj(tree.data).get("data"), tx_hash)
                details["receipts"] = JSON.validate_python(summaries)
                for record in events:
                    for wallet in dict.fromkeys(
                        [
                            text(record.get("predecessor_account_id")),
                            text(record.get("receiver_account_id")),
                        ]
                    ):
                        if wallet:
                            row = near.event(record, wallet, result.provenance, stream="receipts")
                            if row:
                                movements.append(row)
                fts = await self.near.read("txfts", tx_hash=tx_hash)
                for record in records(obj(fts.data).get("data") or []):
                    try:
                        row = near.event(
                            {
                                **record,
                                "transaction_hash": tx_hash,
                                "block": record.get("block", tx.get("block")),
                            },
                            text(record.get("affected_account_id")),
                            fts.provenance,
                            stream="fts",
                        )
                    except ProviderError:
                        warnings.append(
                            "NEAR metadata unavailable; transaction movements incomplete"
                        )
                        continue
                    if row:
                        movements.append(row)
                row = near.event(tx, sender, result.provenance, stream="txns")
                if row:
                    movements.append(row)
                warnings.append(
                    "Receipt deposits/refunds are gross flows; account perspectives overlap"
                )
            await self.decorate(movements)
            symbol = {"tron": "TRX", "near": "NEAR"}[chain]
            summary = (
                (
                    f"{chain} transaction {tx_hash} {state}. "
                    + (
                        f"Fee payer {sender} paid {fee.value} {symbol}. "
                        if fee
                        else "Fee unavailable. "
                    )
                    + "Movements describe the provider's observed execution; see coverage warnings."
                )
                if explanation
                else None
            )
            return TransactionInfo(
                chain=chain,
                tx_hash=tx_hash,
                status=state,
                block=block,
                time=when,
                sender=sender,
                recipient=recipient,
                fee=fee,
                movements=movements,
                method=method,
                summary=summary,
                provenance=result.provenance,
                warnings=list(dict.fromkeys(warnings)),
                details=details,
            )
        except ProviderError as error:
            return error.output(chain)

    async def info(self, chain: str, token: str) -> TokenInfo | Failure:
        token = validate_address(chain, token)
        try:
            if chain == "near":
                result = await self.near.read("token", token)
                data = obj(obj(result.data).get("data"))
                identity = near.asset(token, data)
                # NearBlocks live supply is decimal display units despite the OpenAPI raw example.
                # Until independently verified, return metadata without a guessed supply.
                supply = None
                count = None
                warnings = [
                    "NearBlocks supply conflicts with OpenAPI; supply omitted pending verification"
                ]
            else:
                result = await self.tron.read("token", token)
                rows = records(obj(result.data).get("trc20_tokens") or [])
                if not rows:
                    raise ProviderError("not_found", "TRON token not found", "tronscan")
                data = rows[0]
                identity = tron.asset(data, token)
                supply = Amount.from_raw(
                    str(integer(data.get("total_supply_with_decimals"))), identity.decimals or 0
                )
                count = (
                    integer(data["holders_count"])
                    if data.get("holders_count") is not None
                    else None
                )
                warnings = []
            return TokenInfo(
                asset=identity,
                supply=supply,
                holder_count=count,
                provenance=result.provenance,
                warnings=warnings,
            )
        except ProviderError as error:
            return error.output(chain)

    async def holders(
        self, chain: str, token: str, limit: int, cursor: str | None
    ) -> Page[TokenHolder] | Failure:
        check_limit(limit)
        token = validate_address(chain, token)
        request = binding("explorer_holders", {"chain": chain, "token": token, "limit": limit})
        saved = await self.cursors.load(cursor, "explorer_holders", request) if cursor else {}
        offset = integer(saved.get("offset", 0))
        marker = text(saved.get("marker")) or None
        try:
            info = await self.info(chain, token)
            if isinstance(info, Failure):
                return info
            if chain == "near":
                result = await self.near.read(
                    "holders", token, limit=min(limit, 100), cursor=marker
                )
                data = obj(result.data)
                rows = records(data.get("data") or [])
                next_marker = text(obj(data.get("meta") or {}).get("next_page")) or None
                more = bool(next_marker)
            else:
                result = await self.tron.read("holders", token, offset=offset, limit=min(limit, 50))
                data = obj(result.data)
                rows = records(data.get("trc20_tokens") or [])
                next_marker = None
                more = len(rows) == min(limit, 50) and offset + len(rows) < min(
                    10000, integer(data.get("total", 10000))
                )
            output = [
                TokenHolder(
                    chain=chain,
                    address=text(r.get("account" if chain == "near" else "holder_address")),
                    rank=offset + i + 1,
                    asset=info.asset,
                    amount=Amount.from_raw(
                        str(integer(r.get("amount" if chain == "near" else "balance"))),
                        info.asset.decimals or 0,
                    ),
                    provenance=result.provenance,
                )
                for i, r in enumerate(rows)
            ]
            if marker and next_marker == marker:
                raise ProviderError("invalid_response", "Holder cursor did not advance")
            next_cursor = (
                await self.cursors.save(
                    "explorer_holders",
                    request,
                    {"offset": offset + len(rows), "marker": next_marker},
                )
                if more
                else None
            )
            return Page(
                items=output,
                next_cursor=next_cursor,
                warnings=["Holder ranking is provider indexed; no USD valuation is inferred"],
            )
        except ProviderError as error:
            return error.output(chain)

    async def status(self, chain: str) -> ChainStatus | Failure:
        if chain not in M4_CHAINS:
            raise ValueError("Unsupported explorer chain")
        try:
            if chain == "near":
                result = await self.near.read("block")
                block = records(obj(result.data).get("data"))[0]
                index = integer(block.get("block_height"))
                when = epoch_time(block.get("block_timestamp"), 1000000000)
                gas = Amount.from_raw(str(integer(block.get("gas_price"))), 24)
            else:
                result = await self.tron.read("block", limit=1)
                block = records(obj(result.data).get("data"))[0]
                index = integer(block.get("number"))
                when = epoch_time(block.get("timestamp"), 1000)
                gas = None
            return ChainStatus(
                chain=chain,
                block=index,
                time=when,
                gas_price=gas,
                provenance=result.provenance,
                warnings=["Network fee/per-gas estimate; future total transaction fee is unknown"],
            )
        except ProviderError as error:
            return error.output(chain)
