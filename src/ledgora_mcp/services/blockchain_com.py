"""Explicit Blockchain.com reads alongside the existing cross-chain providers."""

from pydantic import JsonValue

from ledgora_mcp import blockchain_safety as safety
from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import integer, obj, records, text
from ledgora_mcp.models import ExplorerReport
from ledgora_mcp.normalize import blockchain_com as normalize
from ledgora_mcp.providers.blockchain_com import BlockchainExplorer
from ledgora_mcp.services.evm_common import Cursors, binding
from ledgora_mcp.store import Store


class BlockchainService:
    def __init__(self, client: BlockchainExplorer, store: Store) -> None:
        self.client = client
        self.cursors = Cursors(store)

    async def address(
        self, chain: str, address: str, include_tokens: bool = False
    ) -> ExplorerReport:
        selected = safety.network(chain)
        checked = safety.address(selected, address)
        result = await self.client.read(selected, "address", address=checked, limit=1)
        root = obj(result.data)
        output = ExplorerReport(
            chain=normalize.NATIVES[selected][0],
            address=checked,
            balances=[normalize.balance(root, selected, checked, result.provenance)],
            provenance=[result.provenance],
            warnings=[
                "Blockchain.com snapshot only; these tools do not perform USD valuation "
                "or saved-wallet aggregation."
            ],
        )
        if selected in {"btc", "bch"}:
            output.statistics = {
                key: str(integer(root[key]))
                for key in ("confirmed", "utxo", "txCount", "received")
                if root.get(key) is not None
            }
            unconfirmed = root.get("unconfirmed")
            if type(unconfirmed) is int or isinstance(unconfirmed, str):
                # Pending balance can be a signed net delta, so never force it into Amount.
                from ledgora_mcp.normalize.exact import number

                output.statistics["unconfirmed_satoshis"] = format(number(unconfirmed), "f")
            output.warnings.append(
                "Balance is confirmed satoshis only. Pending net delta is separate; "
                "an address is not an entire HD wallet."
            )
            if include_tokens:
                output.warnings.append("BTC/BCH token portfolios are not documented by this API.")
        elif include_tokens:
            try:
                tokens = await self.client.read(selected, "address/tokens", address=checked)
                output.provenance.append(tokens.provenance)
                rows = records(obj(tokens.data).get("tokens", []))
                for row in rows[:200]:
                    try:
                        output.balances.append(
                            normalize.balance(row, selected, checked, tokens.provenance, token=True)
                        )
                    except ProviderError as error:
                        if error.code != "missing_decimals":
                            raise
                        output.warnings.append(
                            "A token was omitted because its decimals were unavailable."
                        )
                if len(rows) > 200:
                    output.warnings.append(
                        "Token holdings truncated to 200; this is an incomplete portfolio."
                    )
            except ProviderError as error:
                output.warnings.append("Token holdings unavailable: " + error.code)
        return output

    async def transactions(
        self, chain: str, address: str, limit: int = 10, cursor: str | None = None
    ) -> ExplorerReport:
        selected = safety.network(chain)
        checked = safety.address(selected, address)
        scope = "blockchain_address_history"
        request = binding(scope, {"chain": selected, "address": checked, "limit": limit})
        state = await self.cursors.load(cursor, scope, request) if cursor else {}
        offset = integer(state.get("offset", 0))
        before = text(state.get("before")) or None
        operation = "address/transactions" if selected in {"btc", "bch"} else "address"
        result = await self.client.read(
            selected, operation, address=checked, limit=limit, offset=offset, before=before
        )
        root = obj(result.data)
        rows = records(root.get("transactions", []))
        output = ExplorerReport(
            chain=normalize.NATIVES[selected][0],
            address=checked,
            transactions=[
                normalize.transaction(row, selected, result.provenance) for row in rows[:limit]
            ],
            provenance=[result.provenance],
            warnings=[
                "Address history only; UTXO inputs/outputs do not establish wallet "
                "ownership or fee attribution.",
                "Offset/page history can change while new blocks arrive; "
                "this is not a frozen full-history export.",
            ],
        )
        if len(rows) > limit:
            raise ProviderError(
                "invalid_response", "Explorer exceeded the requested page size", "blockchain_com"
            )
        next_state: dict[str, JsonValue] | None = None
        if selected == "sol":
            next_before = text(root.get("nextPageCursor"))
            if next_before and next_before != before:
                safety.tx_hash("sol", next_before)
                next_state = {"before": next_before}
            elif next_before:
                output.warnings.append(
                    "Provider repeated its cursor; pagination stopped, history is incomplete."
                )
        elif len(rows) == limit:
            next_state = {"offset": offset + (1 if selected == "eth" else limit)}
        if next_state is not None:
            output.next_cursor = await self.cursors.save(scope, request, next_state)
        self._leg_warnings(rows, output)
        return output

    async def transaction(self, chain: str, tx_hash: str) -> ExplorerReport:
        selected = safety.network(chain)
        result = await self.client.read(selected, "transaction", tx_hash=tx_hash)
        root = obj(result.data)
        output = ExplorerReport(
            chain=normalize.NATIVES[selected][0],
            transactions=[normalize.transaction(root, selected, result.provenance)],
            provenance=[result.provenance],
        )
        if selected in {"btc", "bch"}:
            output.warnings.append(
                "Inputs and outputs are UTXOs, not inferred transfers between owners. "
                "Transaction fee is a summary, not attributed to any one input owner."
            )
        if selected == "eth":
            output.warnings.append(
                "Native transaction summary only; use core Ethereum transaction tools "
                "for normalized token/internal activity."
            )
        if selected == "sol":
            output.warnings.append(
                "Movements are net balance changes; the API reports network fees separately."
            )
        self._leg_warnings([root], output)
        return output

    async def blocks(
        self,
        chain: str,
        height: int | None = None,
        include_transactions: bool = False,
        limit: int = 10,
        cursor: str | None = None,
    ) -> ExplorerReport:
        selected = safety.network(chain)
        if include_transactions and height is None:
            raise ValueError("Specify a block height to page transactions")
        if cursor and not include_transactions:
            raise ValueError("Only block transaction pages use a cursor")
        scope = "blockchain_block_transactions"
        request = binding(scope, {"chain": selected, "height": height, "limit": limit})
        state = await self.cursors.load(cursor, scope, request) if cursor else {}
        offset = integer(state.get("offset", 0))
        operation = (
            "block/transactions"
            if include_transactions
            else "blocks"
            if height is None
            else "block"
        )
        result = await self.client.read(
            selected, operation, height=height, limit=limit, offset=offset
        )
        root = obj(result.data)
        output = ExplorerReport(
            chain=normalize.NATIVES[selected][0], provenance=[result.provenance]
        )
        if include_transactions:
            rows = records(root.get("transactions", []))
            if len(rows) > limit:
                raise ProviderError(
                    "invalid_response",
                    "Explorer exceeded the requested page size",
                    "blockchain_com",
                )
            output.transactions = [
                normalize.transaction(row, selected, result.provenance) for row in rows
            ]
            total = integer(root.get("total"))
            output.statistics["total_transactions"] = str(total)
            if rows and offset + len(rows) < total:
                output.next_cursor = await self.cursors.save(
                    scope, request, {"offset": offset + len(rows)}
                )
            elif not rows and offset < total:
                output.warnings.append(
                    "Provider returned an empty page before its total; history is incomplete."
                )
            self._leg_warnings(rows, output)
        else:
            rows = records(root.get("blocks", [])) if height is None else [root]
            output.blocks = [
                normalize.block(row, selected, result.provenance) for row in rows[:limit]
            ]
            if height is None:
                output.warnings.append(
                    "Latest block sample only; no full-chain history is implied."
                )
        return output

    async def chart(self, metric: str, timespan: str = "30d") -> ExplorerReport:
        result = await self.client.read("btc", "chart", metric=metric, timespan=timespan)
        return normalize.chart(result, metric)

    @staticmethod
    def _leg_warnings(rows: list[dict[str, JsonValue]], output: ExplorerReport) -> None:
        values = [row.get(key) for row in rows for key in ("inputs", "outputs", "movements")]
        if any(isinstance(value, list) and len(value) > 200 for value in values):
            output.warnings.append(
                "Transaction legs truncated to 200 per collection; details are incomplete."
            )
