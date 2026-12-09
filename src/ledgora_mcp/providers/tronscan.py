"""Tronscan GET allowlist. Authenticated account paths wait for a configured key."""

from pydantic import JsonValue

from ledgora_mcp.cache_policy import transaction_ttl
from ledgora_mcp.config import Settings
from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import obj
from ledgora_mcp.providers.etherscan_compat import RawResult
from ledgora_mcp.providers.rest import RESTReader
from ledgora_mcp.safety import validate_address, validate_tx_hash
from ledgora_mcp.store import Store


def validate_envelope(data: JsonValue) -> None:
    envelope = obj(data)
    if envelope.get("code") not in {None, 0, 200}:
        raise ProviderError("provider_error", "Tronscan rejected this read", "tronscan")


class Tronscan(RESTReader):
    def __init__(self, settings: Settings, store: Store) -> None:
        self.key_configured = bool(settings.tronscan_api_key)
        headers = (
            {"TRON-PRO-API-KEY": settings.tronscan_api_key} if settings.tronscan_api_key else {}
        )
        super().__init__(
            "tronscan", "tron", settings.api_endpoints.url("TRONSCAN_API_URL"), store, headers
        )

    async def read(
        self,
        operation: str,
        address: str | None = None,
        *,
        tx_hash: str | None = None,
        offset: int = 0,
        limit: int = 25,
        start_ms: int | None = None,
        end_ms: int | None = None,
    ) -> RawResult:
        paths = {
            "account": "/accountv2",
            "transactions": "/new/transaction",
            "holdings": "/account/tokens",
            "trx": "/transfer/trx",
            "trc20": "/token_trc20/transfers",
            "transaction": "/transaction-info",
            "token": "/token_trc20",
            "holders": "/token_trc20/holders",
            "block": "/block",
        }
        if operation not in paths:
            raise ValueError("Not an allowlisted Tronscan read")
        if (
            type(offset) is not int
            or type(limit) is not int
            or not 1 <= limit <= 50
            or not 0 <= offset <= 10000 - limit
        ):
            raise ValueError("Tronscan pages require limit 1–50 and start + limit <= 10000")
        if operation in {"account", "holdings", "trx", "trc20", "token", "holders", "transactions"}:
            address = validate_address("tron", address or "")
        if operation == "transaction":
            tx_hash = validate_tx_hash("tron", tx_hash or "")
        params: dict[str, str] = {}
        if operation in {"account", "holdings", "trx", "transactions"}:
            params["address"] = str(address)
        elif operation == "trc20":
            params["relatedAddress"] = str(address)
        elif operation in {"token", "holders"}:
            params["contract" if operation == "token" else "contract_address"] = str(address)
        elif operation == "transaction":
            params["hash"] = str(tx_hash)
        if operation in {"holdings", "trx", "trc20", "holders", "block", "transactions"}:
            params.update(start=str(offset), limit=str(limit))
        if operation == "holdings":
            params.update(hidden="1", show="2")
        if operation == "trx":
            params.update(direction="0", reverse="true", fee="false")
        if operation == "transactions":
            params.pop("address", None)
            params["fromAddress"] = str(address)
            params["sort"] = "-timestamp"
        if operation == "block":
            params["sort"] = "-number"
        for key, value in (("start_timestamp", start_ms), ("end_timestamp", end_ms)):
            if value is not None:
                if (
                    operation not in {"trx", "trc20", "transactions"}
                    or type(value) is not int
                    or value < 0
                ):
                    raise ValueError("Invalid Tronscan time filter")
                params[key] = str(value)
        if start_ms is not None and end_ms is not None and start_ms > end_ms:
            raise ValueError("Tronscan time range must be ordered")
        if operation in {"account", "holdings", "transactions"} and not self.key_configured:
            raise ProviderError(
                "missing_api_key",
                "Set TRONSCAN_API_KEY for Tronscan account, balances and sender fee history",
                "tronscan",
            )
        return await self._get(
            paths[operation],
            params,
            validate=validate_envelope,
            ttl=60 if operation == "token" else 30,
            cache_ttl=(lambda data: transaction_ttl("tronscan", data))
            if operation == "transaction"
            else None,
            explorer="https://tronscan.org/#/transaction/" + str(tx_hash) if tx_hash else None,
        )
