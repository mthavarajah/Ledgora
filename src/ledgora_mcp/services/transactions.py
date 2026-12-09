"""EVM receipt inspection and factual, deterministic transaction explanations."""

import json

from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import integer, obj, records, text, timestamp
from ledgora_mcp.models import Activity, Failure, TransactionInfo
from ledgora_mcp.normalize.evm import ZERO, SourceRow, fee_amount, normalize_activity
from ledgora_mcp.normalize.evm_logs import transfer_logs
from ledgora_mcp.providers.etherscan_compat import EvmRouter, evm_chain
from ledgora_mcp.safety import validate_address, validate_tx_hash
from ledgora_mcp.services.evm_common import label_maps
from ledgora_mcp.services.tokens import TokenService, abi_entries, method_from_abi
from ledgora_mcp.store import Store


def explain(info: TransactionInfo) -> str:
    if info.status == "pending":
        return (
            f"Transaction {info.tx_hash} is pending; "
            "no confirmed asset movements or paid fee are reported."
        )
    if info.status == "failed":
        result = f"Transaction {info.tx_hash} failed; reverted asset movements are excluded."
    else:
        messages: list[str] = []
        for row in info.movements:
            if row.type in {"fee", "contract_call", "approval"}:
                continue
            symbol = json.dumps(row.asset.symbol) if row.asset.symbol else row.asset.id
            # Quote attacker-controlled names and labels.
            label = f" ({json.dumps(row.counterparty_label)})" if row.counterparty_label else ""
            destination = row.counterparty or "unknown counterparty"
            action = "received" if row.type in {"transfer_in", "internal_in", "mint"} else "sent"
            messages.append(
                f"{row.wallet} {action} {row.amount.value} {symbol} "
                f"{'from' if action == 'received' else 'to'} {destination}{label}"
            )
        result = (
            "; ".join(messages)
            if messages
            else f"Transaction {info.tx_hash} succeeded with no decoded asset transfers"
        )
    if info.fee is not None:
        result += (
            f"; {info.sender} paid {info.fee.value} "
            f"{evm_chain(info.chain).native_symbol} in network fees"
        )
        if any(r.details.get("fee_partial") is True for r in info.movements if r.type == "fee"):
            result += " (L1 data fee unavailable; fee is partial)"
    return result + "."


class TransactionService:
    def __init__(self, router: EvmRouter, store: Store, tokens: TokenService) -> None:
        self.router, self.store, self.tokens = router, store, tokens

    async def get(
        self, name: str, tx_hash: str, *, explanation: bool = False
    ) -> TransactionInfo | Failure:
        try:
            info = await self._get(name, tx_hash)
            if explanation:
                info.summary = explain(info)
            return info
        except ProviderError as error:
            return error.output(name)

    async def _get(self, name: str, tx_hash: str) -> TransactionInfo:
        chain = evm_chain(name)
        tx_hash = validate_tx_hash(chain.key, tx_hash).lower()
        fetched = await self.router.fetch(
            chain, "proxy", "eth_getTransactionByHash", {"txhash": tx_hash}
        )
        if fetched.data is None:
            raise ProviderError("not_found", "Transaction was not found")
        tx = obj(fetched.data)
        sender = validate_address(chain.key, text(tx.get("from")))
        recipient = validate_address(chain.key, text(tx.get("to"))) if tx.get("to") else None
        receipt_result = await self.router.fetch(
            chain, "proxy", "eth_getTransactionReceipt", {"txhash": tx_hash}
        )
        warnings = fetched.warnings + receipt_result.warnings
        if receipt_result.data is None or tx.get("blockNumber") is None:
            return TransactionInfo(
                chain=chain.key,
                tx_hash=tx_hash,
                status="pending",
                block=None,
                time=None,
                sender=sender,
                recipient=recipient,
                fee=None,
                movements=[],
                method=None,
                provenance=fetched.provenance,
                warnings=warnings,
            )
        receipt = obj(receipt_result.data)
        block_number = integer(tx.get("blockNumber"))
        block_result = await self.router.fetch(
            chain, "proxy", "eth_getBlockByNumber", {"tag": hex(block_number), "boolean": "false"}
        )
        block = obj(block_result.data)
        occurred = timestamp(block.get("timestamp"))
        warnings.extend(block_result.warnings)
        succeeded = integer(receipt.get("status")) == 1
        root = {
            **tx,
            "hash": tx_hash,
            "blockNumber": str(block_number),
            "timeStamp": str(int(occurred.timestamp())),
            "value": str(integer(tx.get("value", "0"))),
            "isError": "0" if succeeded else "1",
            "txreceipt_status": "1" if succeeded else "0",
            "gasUsed": str(integer(receipt.get("gasUsed"))),
            "gasPrice": str(integer(receipt.get("effectiveGasPrice", tx.get("gasPrice")))),
            "transactionIndex": str(integer(tx.get("transactionIndex", "0"))),
        }
        if "l1Fee" in receipt:
            root["l1Fee"] = receipt["l1Fee"]
        if receipt.get("contractAddress"):
            root["contractAddress"] = receipt["contractAddress"]
        sources = [SourceRow("txlist", root, receipt_result.provenance)]
        fee, partial_fee = fee_amount(chain, root)
        if partial_fee:
            warnings.append(f"{chain.key}: L1 data fee unavailable; network fee is partial")
        if succeeded:
            try:
                for page in range(1, 51):
                    internals = await self.router.fetch(
                        chain,
                        "account",
                        "txlistinternal",
                        {"txhash": tx_hash, "page": str(page), "offset": "200", "sort": "asc"},
                    )
                    warnings.extend(internals.warnings)
                    rows = records(internals.data)
                    for row in rows:
                        filled = {
                            **row,
                            "hash": tx_hash,
                            "blockNumber": str(block_number),
                            "timeStamp": str(int(occurred.timestamp())),
                        }
                        sources.append(SourceRow("txlistinternal", filled, internals.provenance))
                    if internals.provenance.provider != "blockscout":
                        if len(rows) >= 10000:
                            warnings.append(
                                "Unpaged traces reached the provider cap; movements are partial"
                            )
                        break
                    if len(rows) < 200:
                        break
                else:
                    warnings.append("Internal transfers hit 10,000 records; movements are partial")
            except ProviderError as error:
                warnings.append(
                    f"{chain.key}: internal transfers unavailable ({error.code}); partial movements"
                )
            decoded, log_warnings = transfer_logs(
                receipt, tx_hash, block_number, int(occurred.timestamp())
            )
            warnings.extend(log_warnings)
            metadata_cache = {}
            for action, row in decoded:
                token = text(row["contractAddress"])
                try:
                    if token not in metadata_cache:
                        metadata_cache[token] = await self.tokens.metadata(chain.key, token)
                    metadata = metadata_cache[token]
                    warnings.extend(metadata.warnings)
                    if action == "tokentx" and metadata.asset.decimals is None:
                        raise ProviderError("metadata_unavailable", "Token decimals are unknown")
                    row.update(
                        tokenDecimal=str(metadata.asset.decimals or 0),
                        tokenName=metadata.asset.name,
                        tokenSymbol=metadata.asset.symbol,
                    )
                    sources.append(SourceRow(action, row, receipt_result.provenance))
                except ProviderError as error:
                    if action != "tokentx":
                        sources.append(SourceRow(action, row, receipt_result.provenance))
                    else:
                        warnings.append(
                            f"{chain.key}: {token} decimals unavailable ({error.code}); "
                            "this transfer is unscaled and omitted from movements"
                        )
        labels, saved = await label_maps(self.store, chain)
        subjects = {sender}
        for source in sources:
            from_address = text(source.row.get("from")).lower()
            to_address = text(source.row.get("to")).lower()
            subjects.add(to_address if from_address == ZERO else from_address)
            for address in (from_address, to_address):
                local = await self.store.get_label(chain.key, address)
                if local:
                    labels[address] = local.label
        movements: list[Activity] = []
        for subject in sorted(subjects - {"", ZERO}):
            activity_rows = normalize_activity(
                chain, subject, labels.get(subject), sources, labels, saved
            )
            # One row per movement, viewed from its sender (mint viewed from recipient).
            # Receivers of transfers are not duplicated as separate transaction movements.
            movements.extend(
                r
                for r in activity_rows
                if r.type not in {"transfer_in", "internal_in"}
                and not (r.type == "swap" and r.details.get("direction") == "in")
            )
        method = None
        data = text(tx.get("input"))
        if recipient and len(data) >= 10:
            try:
                abi = await self.router.fetch(
                    chain, "contract", "getabi", {"address": recipient}, ttl=2592000
                )
                warnings.extend(abi.warnings)
                method = method_from_abi(data, abi_entries(abi.data))
            except ProviderError:
                method = data[:10]
                warnings.append("Destination ABI unavailable; only the method selector is reported")
        return TransactionInfo(
            chain=chain.key,
            tx_hash=tx_hash,
            status="success" if succeeded else "failed",
            block=block_number,
            time=occurred,
            sender=sender,
            recipient=recipient,
            fee=fee,
            movements=movements,
            method=method,
            provenance=receipt_result.provenance,
            warnings=list(dict.fromkeys(warnings)),
        )
