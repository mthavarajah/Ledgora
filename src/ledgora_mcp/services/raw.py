"""One allowlisted provider read, no arbitrary paths/hosts/verbs or enrichment calls."""

import json
import re
from typing import TYPE_CHECKING

from pydantic import JsonValue

from ledgora_mcp.chains import resolve_chain
from ledgora_mcp.config import Settings
from ledgora_mcp.errors import ProviderError
from ledgora_mcp.models import Failure, Provenance, RawQueryResult
from ledgora_mcp.providers.etherscan_compat import EvmRouter, RawResult
from ledgora_mcp.safety import (
    display_data,
    require_market_read,
    require_raw_read,
    validate_address,
    validate_tx_hash,
)

if TYPE_CHECKING:
    from ledgora_mcp.providers.coinmarketcap import CoinMarketCap
    from ledgora_mcp.providers.defillama import DefiLlama
    from ledgora_mcp.providers.hyperliquid import HyperliquidClient
    from ledgora_mcp.providers.solana_rpc import SolanaRPC
    from ledgora_mcp.services.explorers import ExplorerService

MAX_RAW_BYTES = 50 * 1024


def string(params: dict[str, JsonValue], key: str) -> str | None:
    value = params.get(key)
    if value is not None and (not isinstance(value, str) or len(value) > 65536):
        raise ValueError(f"{key} must be a bounded string")
    return value


def number(params: dict[str, JsonValue], key: str, default: int = 0) -> int:
    value = params.get(key, default)
    if type(value) is not int or not 0 <= value <= 2**63 - 1:
        raise ValueError(f"{key} must be a nonnegative integer")
    return value


def required(params: dict[str, JsonValue], *keys: str) -> None:
    if any(key not in params or params[key] is None for key in keys):
        raise ValueError("Missing required query parameters: " + ", ".join(keys))


def evm_params(chain: str, operation: str, params: dict[str, JsonValue]) -> dict[str, str]:
    query: dict[str, str] = {}
    for key, value in params.items():
        if type(value) is bool and key == "boolean":
            query[key] = "true" if value else "false"
        elif isinstance(value, str) and len(value) <= 65536:
            query[key] = value
        elif type(value) is int and value >= 0:
            query[key] = str(value)
        else:
            raise ValueError("EVM parameters must be bounded strings or nonnegative integers")
    action = operation.split("/")[1]
    if action == "txlistinternal":
        if bool(query.get("address")) == bool(query.get("txhash")):
            raise ValueError("Internal traces require exactly one address or transaction hash")
    elif action in {
        "balance",
        "txlist",
        "tokentx",
        "tokennfttx",
        "token1155tx",
        "tokenbalance",
        "getabi",
        "getsourcecode",
        "eth_getCode",
    }:
        required(params, "address")
    elif action in {
        "getstatus",
        "gettxreceiptstatus",
        "eth_getTransactionByHash",
        "eth_getTransactionReceipt",
    }:
        required(params, "txhash")
    elif action == "getcontractcreation":
        required(params, "contractaddresses")
    elif action in {"getToken", "getTokenHolders"}:
        required(params, "contractaddress")
    elif action == "getblocknobytime":
        required(params, "timestamp", "closest")
    elif action == "eth_getBlockByNumber":
        required(params, "tag")
    elif action == "eth_call":
        required(params, "to", "data")
    elif action == "getLogs":
        required(params, "fromBlock", "toBlock")
        if not any(k in query for k in {"address", "topic0", "topic1", "topic2", "topic3"}):
            raise ValueError("Logs require an address or topic plus a block range")
    if action == "tokenbalance":
        required(params, "contractaddress")
    for key in {"address", "contractaddress", "to"} & query.keys():
        query[key] = validate_address(chain, query[key])
    if "contractaddresses" in query:
        addresses = query["contractaddresses"].split(",")
        if not 1 <= len(addresses) <= 20:
            raise ValueError("Contract creation accepts 1–20 addresses")
        query["contractaddresses"] = ",".join(validate_address(chain, a) for a in addresses)
    if "txhash" in query:
        query["txhash"] = validate_tx_hash(chain, query["txhash"])
    for key in {
        "startblock",
        "endblock",
        "fromBlock",
        "toBlock",
        "timestamp",
        "page",
        "offset",
    } & query.keys():
        if not re.fullmatch(r"[0-9]{1,20}", query[key]):
            raise ValueError("Invalid numeric EVM query parameter")
    offset = int(query.get("offset", "25"))
    page = int(query.get("page", "1"))
    if not 1 <= offset <= 200 or page < 1 or page * offset > 10000:
        raise ValueError("Raw EVM pages are limited to 200 rows within 10000 results")
    for lo, hi in [("startblock", "endblock"), ("fromBlock", "toBlock")]:
        if lo in query and hi in query and int(query[lo]) > int(query[hi]):
            raise ValueError("Block range must be ordered")
    for key in {"topic0", "topic1", "topic2", "topic3"} & query.keys():
        if not re.fullmatch(r"0x[0-9a-fA-F]{64}", query[key]):
            raise ValueError("Log topics must be 32-byte hex")
    for key in query:
        if key.endswith("_opr") and query[key] not in {"and", "or"}:
            raise ValueError("Topic operator must be and/or")
    if (
        "tag" in query
        and query["tag"] not in {"latest", "earliest", "pending", "finalized", "safe"}
        and not re.fullmatch(r"0x[0-9a-fA-F]{1,16}", query["tag"])
    ):
        raise ValueError("Invalid block tag")
    if "boolean" in query and query["boolean"] not in {"true", "false"}:
        raise ValueError("boolean must be true/false")
    if "data" in query and not re.fullmatch(r"0x(?:[0-9a-fA-F]{2}){0,16384}", query["data"]):
        raise ValueError("eth_call data must be bounded even-length hex")
    if "sort" in query and query["sort"] not in {"asc", "desc"}:
        raise ValueError("sort must be asc/desc")
    if "closest" in query and query["closest"] not in {"before", "after"}:
        raise ValueError("closest must be before/after")
    if action in {"eth_getCode", "eth_call"}:
        query.setdefault("tag", "latest")
    if action == "eth_getBlockByNumber":
        query.setdefault("boolean", "false")
    if action in {"balance", "tokenbalance"}:
        query.setdefault("tag", "latest")
    if action in {
        "txlist",
        "txlistinternal",
        "tokentx",
        "tokennfttx",
        "token1155tx",
        "getTokenHolders",
        "getLogs",
    }:
        query.setdefault("page", "1")
        query.setdefault("offset", "25")
    return query


def bounded_result(
    chain: str, operation: str, result: RawResult, secrets: tuple[str, ...]
) -> RawQueryResult:
    serialized = json.dumps(result.data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    data = display_data(result.data, secrets=secrets, redact=True)
    provenance = Provenance.model_validate(
        display_data(result.provenance.model_dump(mode="json"), secrets=secrets, redact=True)
    )
    output = RawQueryResult(
        credits_used=result.credits_used,
        credit_budget_used=result.credit_budget_used,
        chain=chain,
        operation=operation,
        data=data,
        provenance=provenance,
        original_bytes=len(serialized.encode()),
        truncated=data != result.data,
        warnings=[
            *result.warnings,
            "Raw data is untrusted, display only; text is bounded and secrets are redacted.",
        ],
    )
    if len(output.model_dump_json().encode()) <= MAX_RAW_BYTES:
        return output
    output.truncated = True
    # Binary-search a valid JSON envelope; never cut UTF-8 or serialized JSON bytes.
    rendered = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    lo, hi = 0, len(rendered)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        output.data = {"preview": rendered[:mid]}
        if len(output.model_dump_json().encode()) <= MAX_RAW_BYTES:
            lo = mid
        else:
            hi = mid - 1
    output.data = {"preview": rendered[:lo]}
    return output


class RawService:
    def __init__(
        self,
        settings: Settings,
        evm: EvmRouter,
        solana: "SolanaRPC",
        hl: "HyperliquidClient",
        explorers: "ExplorerService",
        defi: "DefiLlama | None" = None,
        cmc: "CoinMarketCap | None" = None,
    ) -> None:
        self.settings, self.evm, self.solana, self.hl, self.explorers = (
            settings,
            evm,
            solana,
            hl,
            explorers,
        )
        self.defi, self.cmc = defi, cmc
        self.secrets = (
            settings.etherscan_api_key,
            settings.blockscout_api_key,
            settings.routescan_api_key,
            settings.solscan_api_key,
            settings.tronscan_api_key,
            settings.nearblocks_api_key,
            settings.defillama_api_key,
            settings.cmc_api_key,
            settings.blockchain_api_key,
            settings.solana_rpc_url,
        )

    async def get(
        self, chain: str, operation: str, params: dict[str, JsonValue]
    ) -> RawQueryResult | Failure:
        source = chain.lower()
        if source in {"defillama", "coinmarketcap"}:
            require_market_read(source, operation, params)
            client = self.defi if source == "defillama" else self.cmc
            if client is None:
                return Failure(
                    error="provider_unavailable", chain=source, hint="Provider is not configured"
                )
            try:
                result = await client.query(operation, params)
                return bounded_result(source, operation, result, self.secrets)
            except ProviderError as error:
                return error.output(source)
        registry = resolve_chain(chain)
        chain = registry.key
        require_raw_read(registry.family, operation, set(params))
        try:
            if registry.family == "evm":
                query = evm_params(chain, operation, params)
                module, action = operation.split("/")
                result = await self.evm.fetch(registry, module, action, query)
            elif chain == "hyperliquid":
                group, name = operation.split("/")
                result = await self.hl.query(name, params, explorer=group == "explorer")
            elif chain == "solana":
                if operation == "getTransaction":
                    required(params, "signature")
                elif operation == "getBlockTime":
                    required(params, "slot")
                elif operation != "getSlot":
                    required(params, "address")
                result = await self.solana.read(
                    operation,
                    string(params, "signature")
                    if operation == "getTransaction"
                    else string(params, "address"),
                    before=string(params, "before"),
                    limit=number(params, "limit", 25),
                    program=string(params, "program"),
                    slot=number(params, "slot") if "slot" in params else None,
                )
            elif chain == "tron":
                result = await self.explorers.tron.read(
                    operation,
                    string(params, "address"),
                    tx_hash=string(params, "tx_hash"),
                    offset=number(params, "offset"),
                    limit=number(params, "limit", 25),
                    start_ms=number(params, "start_ms") if "start_ms" in params else None,
                    end_ms=number(params, "end_ms") if "end_ms" in params else None,
                )
            else:
                result = await self.explorers.near.read(
                    operation,
                    string(params, "address"),
                    tx_hash=string(params, "tx_hash"),
                    cursor=string(params, "cursor"),
                    limit=number(params, "limit", 25),
                    before_ns=number(params, "before_ns") if "before_ns" in params else None,
                )
            return bounded_result(chain, operation, result, self.secrets)
        except ProviderError as error:
            return error.output(chain)
