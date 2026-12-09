"""Fixed-host, read-only subset of Blockchain.com's Explorer OpenAPI 1.0.0."""

from pydantic import JsonValue

from ledgora_mcp import blockchain_safety as safety
from ledgora_mcp.config import Settings
from ledgora_mcp.errors import ProviderError
from ledgora_mcp.http import ProviderHTTP
from ledgora_mcp.json_types import obj
from ledgora_mcp.models import Provenance
from ledgora_mcp.providers.etherscan_compat import RawResult
from ledgora_mcp.store import Store

CHARTS = frozenset(
    {
        "hash-rate",
        "avg-confirmation-time",
        "total-bitcoins",
        "difficulty",
        "n-transactions",
        "market-price",
        "transaction-fees",
        "n-transactions-per-block",
        "avg-block-size",
        "market-cap",
        "blocks-size",
        "n-transactions-total",
        "utxo-count",
        "n-unique-addresses",
        "pools",
    }
)
READS = frozenset(
    {
        "address",
        "address/transactions",
        "address/tokens",
        "transaction",
        "blocks",
        "block",
        "block/transactions",
    }
)


def validate_response(data: JsonValue) -> None:
    root = obj(data)
    if root.get("error") and not any(k in root for k in ("hash", "txId")):
        raise ProviderError(
            "provider_error", "Blockchain.com returned an API error", "blockchain_com"
        )


def validate_shape(data: JsonValue, chain: str, operation: str, metric: str | None) -> None:
    validate_response(data)
    root = obj(data)
    required: set[str]
    if operation == "address":
        required = (
            {"address", "confirmed"}
            if chain in {"btc", "bch"}
            else {"address", "balance", "transactions"}
        )
    elif operation in {"address/transactions", "block/transactions"}:
        required = {"transactions"}
        if operation == "block/transactions":
            required.add("total")
    elif operation == "address/tokens":
        required = {"tokens"}
    elif operation == "transaction":
        required = {"hash"} if chain == "eth" else {"txId"}
    elif operation == "blocks":
        required = {"blocks"}
    elif operation == "block":
        required = {"height", "hash"} if chain in {"btc", "bch"} else {"blockId", "hash"}
    else:
        required = set() if metric == "pools" else {"status", "values", "unit"}
    if not required <= root.keys():
        raise ProviderError(
            "invalid_response", "Explorer response is missing required fields", "blockchain_com"
        )
    for name in ("transactions", "tokens", "blocks", "values"):
        if name in required and not isinstance(root[name], list):
            raise ProviderError(
                "invalid_response", "Explorer returned an invalid collection", "blockchain_com"
            )


class BlockchainExplorer:
    def __init__(self, settings: Settings, store: Store) -> None:
        self.base = settings.api_endpoints.url("BLOCKCHAIN_API_URL")
        self.headers = (
            {"X-Explorer-Auth-Key": settings.blockchain_api_key}
            if settings.blockchain_api_key
            else {}
        )
        self.http = ProviderHTTP("blockchain_com", store)

    async def close(self) -> None:
        await self.http.close()

    async def read(
        self,
        chain: str,
        operation: str,
        *,
        address: str | None = None,
        tx_hash: str | None = None,
        height: int | None = None,
        limit: int = 10,
        offset: int = 0,
        before: str | None = None,
        metric: str | None = None,
        timespan: str = "30d",
    ) -> RawResult:
        selected = safety.network(chain)
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("limit must be an integer between 1 and 50")
        if type(offset) is not int or not 0 <= offset <= 1000000:
            raise ValueError("Invalid explorer pagination offset")
        if height is not None and (type(height) is not int or not 0 <= height <= 2**63 - 1):
            raise ValueError("Invalid block height")
        body: dict[str, JsonValue] = {}
        explorer = None
        if operation == "chart":
            if selected != "btc" or metric not in CHARTS:
                raise ValueError("Expected an allowlisted Bitcoin chart metric")
            if timespan not in {"24h", "7d", "30d", "90d", "1y"}:
                raise ValueError("Chart timespan must be 24h, 7d, 30d, 90d or 1y")
            path = "/charts/" + metric
            body = (
                {"timespan": timespan}
                if metric == "pools"
                else {"timespan": timespan, "sampled": True, "format": "json"}
            )
            if metric == "pools" and timespan not in {"24h", "7d"}:
                raise ValueError("Mining pools support 24h or 7d")
        else:
            if operation not in READS:
                raise ValueError("Not an allowlisted Blockchain.com read")
            if selected in {"eth", "sol"}:
                body["network"] = selected.upper()
            if operation.startswith("address"):
                if operation == "address/transactions" and selected in {"eth", "sol"}:
                    raise ValueError("ETH/SOL histories are part of the address endpoint")
                if operation == "address/tokens" and selected not in {"eth", "sol"}:
                    raise ValueError("UTXO token portfolios are not documented")
                body["address"] = safety.address(selected, address or "")
                explorer = (
                    f"https://www.blockchain.com/explorer/addresses/{selected}/{body['address']}"
                )
                if operation != "address/tokens":
                    if selected == "eth":
                        body.update({"page": offset + 1, "size": limit})
                    elif selected == "sol":
                        if offset:
                            raise ValueError("Solana uses before, not offset")
                        body["limit"] = limit
                        if before is not None:
                            body["before"] = safety.tx_hash("sol", before)
                    elif operation.endswith("transactions"):
                        body.update({"limit": limit, "offset": offset})
            elif operation == "transaction":
                body["txId"] = safety.tx_hash(selected, tx_hash or "")
                if selected == "eth":
                    body["transfers"] = True
                explorer = (
                    f"https://www.blockchain.com/explorer/transactions/{selected}/{body['txId']}"
                )
            elif operation == "blocks":
                body["limit"] = min(limit, 20) if selected in {"eth", "sol"} else limit
            else:
                if height is None:
                    raise ValueError("A block height is required")
                body["height" if selected in {"btc", "bch"} else "blockId"] = height
                if operation == "block":
                    body["includeTransactions"] = False
                else:
                    body.update({"limit": limit, "offset": offset})
            path = "/" + selected + "/" + operation
        result = await self.http.request(
            selected,
            path,
            self.base + path,
            {},
            body=body,
            headers=self.headers,
            mode="rest",
            exact_numbers=True,
            validate_response=lambda data: validate_shape(data, selected, operation, metric),
            ttl=300 if operation == "chart" else 30,
        )
        return RawResult(
            result.data,
            Provenance(
                provider="blockchain_com",
                endpoint="POST " + path,
                fetched_at=result.fetched_at,
                explorer_url=explorer,
            ),
            [],
        )
