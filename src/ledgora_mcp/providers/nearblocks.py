"""NearBlocks v3 only, with documented cursor query names."""

from pydantic import JsonValue

from ledgora_mcp.cache_policy import transaction_ttl
from ledgora_mcp.config import Settings
from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import obj
from ledgora_mcp.providers.etherscan_compat import RawResult
from ledgora_mcp.providers.rest import RESTReader
from ledgora_mcp.safety import validate_address, validate_tx_hash
from ledgora_mcp.services.evm_common import check_limit
from ledgora_mcp.store import Store


def validate_envelope(data: JsonValue) -> None:
    envelope = obj(data)
    if envelope.get("errors"):
        raise ProviderError("provider_error", "NearBlocks returned API errors", "nearblocks")
    if "data" not in envelope:
        raise ProviderError("invalid_response", "NearBlocks response has no data", "nearblocks")


class NearBlocks(RESTReader):
    def __init__(self, settings: Settings, store: Store) -> None:
        headers = (
            {"Authorization": "Bearer " + settings.nearblocks_api_key}
            if settings.nearblocks_api_key
            else {}
        )
        super().__init__(
            "nearblocks",
            "near",
            settings.api_endpoints.url("NEARBLOCKS_API_URL"),
            store,
            headers,
            rate=settings.nearblocks_rps,
        )

    async def read(
        self,
        operation: str,
        address: str | None = None,
        *,
        tx_hash: str | None = None,
        cursor: str | None = None,
        limit: int = 25,
        before_ns: int | None = None,
    ) -> RawResult:
        check_limit(limit)
        if operation not in {
            "account",
            "balance",
            "holdings",
            "receipts",
            "fts",
            "txns",
            "transaction",
            "tree",
            "txfts",
            "token",
            "holders",
            "block",
        }:
            raise ValueError("Not an allowlisted NearBlocks v3 read")
        if cursor is not None and (len(cursor) > 4096 or any(ord(c) < 32 for c in cursor)):
            raise ValueError("Invalid NearBlocks pagination cursor")
        params: dict[str, str] = {}
        if operation in {"account", "balance", "holdings", "receipts", "fts", "txns"}:
            account = validate_address("near", address or "")
            suffix = {
                "account": "",
                "balance": "/balance",
                "holdings": "/assets/fts",
                "receipts": "/receipts",
                "fts": "/ft-txns",
                "txns": "/txns",
            }[operation]
            path = f"/v3/accounts/{account}{suffix}"
        elif operation in {"transaction", "tree", "txfts"}:
            hashed = validate_tx_hash("near", tx_hash or "")
            suffix = {"transaction": "", "tree": "/receipts", "txfts": "/fts"}[operation]
            path = f"/v3/txns/{hashed}{suffix}"
        elif operation in {"token", "holders"}:
            path = (
                "/v3/fts/"
                + validate_address("near", address or "")
                + ("/holders" if operation == "holders" else "")
            )
        else:
            path = "/v3/blocks/latest"
        if operation in {"holdings", "receipts", "fts", "txns", "holders"}:
            params["limit"] = str(min(limit, 25))
            if cursor is not None:
                params["next"] = cursor
        if operation == "txns":
            params["signer"] = str(address)
        if before_ns is not None:
            if (
                operation not in {"receipts", "fts", "txns"}
                or type(before_ns) is not int
                or before_ns < 0
            ):
                raise ValueError("Invalid NearBlocks timestamp filter")
            params["before_ts"] = str(before_ns)
        return await self._get(
            path,
            params,
            validate=validate_envelope,
            explorer="https://nearblocks.io/txns/" + str(tx_hash) if tx_hash else None,
            ttl=60 if operation == "token" else 30,
            cache_ttl=(lambda data: transaction_ttl("nearblocks", data))
            if operation in {"transaction", "tree", "txfts"}
            else None,
        )
