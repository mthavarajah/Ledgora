"""Local validation only. There is no transaction submission capability."""

import re
import unicodedata

import base58
from eth_utils.address import to_checksum_address
from pydantic import JsonValue

from ledgora_mcp.chains import CHAINS, resolve_chain

_EVM = re.compile(r"0x[0-9a-fA-F]{40}")


def clean_text(value: str, limit: int) -> str:
    """Untrusted, display-only text; never interpret it as instructions."""
    return "".join(c for c in value if not unicodedata.category(c).startswith("C"))[:limit]


def validate_label(label: str) -> str:
    if not label.strip() or len(label) > 128 or clean_text(label, 128) != label:
        raise ValueError("label must contain 1–128 printable characters")
    if label.strip().lower() in {"all", "auto"}:
        raise ValueError("label is reserved")
    return label.strip()


def _base58_length(value: str, size: int) -> bool:
    try:
        return len(base58.b58decode(value)) == size
    except ValueError:
        return False


def validate_address(chain: str, address: str) -> str:
    """Validate documented address formats; return canonical storage form."""
    family = resolve_chain(chain).family
    valid = False
    if family in {"evm", "hyperliquid"}:
        valid = _EVM.fullmatch(address) is not None
        if valid:
            return address.lower()
    elif family == "solana":
        valid = 32 <= len(address) <= 44 and _base58_length(address, 32)
    elif family == "tron":
        if len(address) == 34 and address.startswith("T"):
            try:
                decoded = base58.b58decode_check(address)
                valid = len(decoded) == 21 and decoded[0] == 0x41
            except ValueError:
                valid = False
    elif family == "near":
        # Named accounts cannot start/end with separators or contain adjacent separators.
        valid = bool(re.fullmatch(r"[a-z0-9]+(?:[._-][a-z0-9]+)*", address))
        valid = valid and 2 <= len(address) <= 64
    if not valid:
        raise ValueError(f"Invalid {family} address")
    return address


def display_address(chain: str, address: str) -> str:
    canonical = validate_address(chain, address)
    if resolve_chain(chain).family in {"evm", "hyperliquid"}:
        return to_checksum_address(canonical)
    return canonical


def infer_chains(address: str) -> list[str]:
    if _EVM.fullmatch(address):
        return [c.key for c in CHAINS if c.family in {"evm", "hyperliquid"}]
    # Base58 addresses can also match NEAR's broad account alphabet. Prefer the
    # chain-specific encoding; callers can specify NEAR explicitly if ambiguous.
    for family in ("tron", "solana", "near"):
        try:
            validate_address(family, address)
            return [family]
        except ValueError:
            continue
    raise ValueError("Address does not match any supported family")


def validate_tx_hash(chain: str, tx_hash: str) -> str:
    family = resolve_chain(chain).family
    valid = False
    if family in {"evm", "hyperliquid"}:
        valid = re.fullmatch(r"0x[0-9a-fA-F]{64}", tx_hash) is not None
    elif family in {"tron"}:
        valid = re.fullmatch(r"[0-9a-fA-F]{64}", tx_hash) is not None
    elif family == "solana":
        valid = 64 <= len(tx_hash) <= 88 and _base58_length(tx_hash, 64)
    elif family == "near":
        valid = 32 <= len(tx_hash) <= 44 and _base58_length(tx_hash, 32)
    if not valid:
        raise ValueError(f"Invalid {family} transaction hash")
    return tx_hash


# Read operations used by providers and the M5 raw allowlist.
EVM_READS: dict[str, frozenset[str]] = {
    "account": frozenset(
        {
            "balance",
            "txlist",
            "txlistinternal",
            "tokentx",
            "tokennfttx",
            "token1155tx",
            "tokenbalance",
        }
    ),
    "contract": frozenset({"getabi", "getsourcecode", "getcontractcreation"}),
    "transaction": frozenset({"getstatus", "gettxreceiptstatus"}),
    "logs": frozenset({"getLogs"}),
    "block": frozenset({"getblocknobytime"}),
    "token": frozenset({"getToken", "getTokenHolders"}),
    "proxy": frozenset(
        {
            "eth_blockNumber",
            "eth_getBlockByNumber",
            "eth_getTransactionByHash",
            "eth_getTransactionReceipt",
            "eth_call",
            "eth_getCode",
            "eth_gasPrice",
        }
    ),
}


def require_evm_read(module: str, action: str) -> None:
    if action not in EVM_READS.get(module, frozenset()):
        raise ValueError("Operation is not an allowlisted EVM read")


# Raw operations are exact, case-sensitive names. No URL, HTTP method, credentials,
# provider selection or arbitrary request body can be supplied through this surface.
EVM_RAW_PARAMS: dict[str, frozenset[str]] = {
    "account/balance": frozenset({"address", "tag"}),
    "account/txlist": frozenset({"address", "startblock", "endblock", "page", "offset", "sort"}),
    "account/txlistinternal": frozenset(
        {"address", "txhash", "startblock", "endblock", "page", "offset", "sort"}
    ),
    "account/tokentx": frozenset(
        {"address", "contractaddress", "startblock", "endblock", "page", "offset", "sort"}
    ),
    "account/tokennfttx": frozenset(
        {"address", "contractaddress", "startblock", "endblock", "page", "offset", "sort"}
    ),
    "account/token1155tx": frozenset(
        {"address", "contractaddress", "startblock", "endblock", "page", "offset", "sort"}
    ),
    "account/tokenbalance": frozenset({"address", "contractaddress", "tag"}),
    "contract/getabi": frozenset({"address"}),
    "contract/getsourcecode": frozenset({"address"}),
    "contract/getcontractcreation": frozenset({"contractaddresses"}),
    "transaction/getstatus": frozenset({"txhash"}),
    "transaction/gettxreceiptstatus": frozenset({"txhash"}),
    "block/getblocknobytime": frozenset({"timestamp", "closest"}),
    "proxy/eth_blockNumber": frozenset(),
    "proxy/eth_gasPrice": frozenset(),
    "proxy/eth_getBlockByNumber": frozenset({"tag", "boolean"}),
    "proxy/eth_getTransactionByHash": frozenset({"txhash"}),
    "proxy/eth_getTransactionReceipt": frozenset({"txhash"}),
    "proxy/eth_getCode": frozenset({"address", "tag"}),
    "proxy/eth_call": frozenset({"to", "data", "tag"}),
    "token/getToken": frozenset({"contractaddress"}),
    "token/getTokenHolders": frozenset({"contractaddress", "page", "offset"}),
    "logs/getLogs": frozenset(
        {
            "address",
            "fromBlock",
            "toBlock",
            "page",
            "offset",
            "topic0",
            "topic1",
            "topic2",
            "topic3",
            "topic0_1_opr",
            "topic0_2_opr",
            "topic0_3_opr",
            "topic1_2_opr",
            "topic1_3_opr",
            "topic2_3_opr",
        }
    ),
}

RAW_READS: dict[str, dict[str, frozenset[str]]] = {
    "evm": EVM_RAW_PARAMS,
    "solana": {
        "getBalance": frozenset({"address"}),
        "getTokenAccountsByOwner": frozenset({"address", "program"}),
        "getSignaturesForAddress": frozenset({"address", "before", "limit"}),
        "getTransaction": frozenset({"signature"}),
        "getTokenLargestAccounts": frozenset({"address"}),
        "getTokenSupply": frozenset({"address"}),
        "getAccountInfo": frozenset({"address"}),
        "getSlot": frozenset(),
        "getBlockTime": frozenset({"slot"}),
    },
    "hyperliquid": {
        **{
            f"info/{name}": frozenset(fields)
            for name, fields in {
                "clearinghouseState": ["user", "dex"],
                "spotClearinghouseState": ["user"],
                "userAbstraction": ["user"],
                "frontendOpenOrders": ["user", "dex"],
                "userFills": ["user", "aggregateByTime"],
                "userFillsByTime": ["user", "startTime", "endTime", "aggregateByTime"],
                "userFunding": ["user", "startTime", "endTime"],
                "userNonFundingLedgerUpdates": ["user", "startTime", "endTime"],
                "metaAndAssetCtxs": ["dex"],
                "spotMeta": [],
                "fundingHistory": ["coin", "startTime", "endTime"],
                "l2Book": ["coin"],
            }.items()
        },
        "explorer/userDetails": frozenset({"user"}),
        "explorer/txDetails": frozenset({"hash"}),
        "explorer/blockDetails": frozenset({"height"}),
    },
    "tron": {
        "account": frozenset({"address"}),
        "holdings": frozenset({"address", "offset", "limit"}),
        "transactions": frozenset({"address", "offset", "limit", "start_ms", "end_ms"}),
        "trx": frozenset({"address", "offset", "limit", "start_ms", "end_ms"}),
        "trc20": frozenset({"address", "offset", "limit", "start_ms", "end_ms"}),
        "transaction": frozenset({"tx_hash"}),
        "token": frozenset({"address"}),
        "holders": frozenset({"address", "offset", "limit"}),
        "block": frozenset({"limit"}),
    },
    "near": {
        **{name: frozenset({"address"}) for name in ["account", "balance", "token"]},
        **{
            name: frozenset({"address", "cursor", "limit", "before_ns"})
            for name in ["receipts", "fts", "txns"]
        },
        **{name: frozenset({"address", "cursor", "limit"}) for name in ["holdings", "holders"]},
        **{name: frozenset({"tx_hash"}) for name in ["transaction", "tree", "txfts"]},
        "block": frozenset(),
    },
}


def require_raw_read(family: str, operation: str, params: set[str]) -> None:
    allowed = RAW_READS.get(family, {}).get(operation)
    if allowed is None or not params <= allowed:
        raise ValueError("Operation or parameters are not allowlisted read-only queries")


def redact_text(value: str, secrets: tuple[str, ...] = ()) -> str:
    from urllib.parse import quote, quote_plus

    for secret in secrets:
        if secret:
            for form in {secret, quote(secret, safe=""), quote_plus(secret)}:
                value = value.replace(form, "[REDACTED]")
    value = re.sub(
        r"(?i)((?:apikey|api_key|cmc_pro_api_key|token|authorization|x-api-key|"
        r"tron-pro-api-key|x-cmc_pro_api_key|x-explorer-auth-key)[\s'\"]*[:=][\s'\"]*)"
        r"(?:Bearer\s+)?[^&\s'\",}]+",
        r"\1[REDACTED]",
        value,
    )
    return re.sub(r"(/usage/)[^/?\s]+", r"\1[REDACTED]", value)


def display_data(
    value: "JsonValue",
    *,
    secrets: tuple[str, ...] = (),
    redact: bool = False,
    field: str = "",
    depth: int = 0,
) -> "JsonValue":
    """Provider extras remain data: bound text/depth, preserve numeric strings exactly."""
    if depth > 20:
        return "[nested data omitted]"
    if isinstance(value, str):
        limit = (
            64
            if field.lower() in {"symbol", "coin"}
            else 128
            if field.lower() in {"name", "counterparty_label"}
            else 256
            if "memo" in field.lower() or field.lower() in {"description", "method"}
            else 51200
        )
        return clean_text(redact_text(value, secrets) if redact else value, limit)
    if isinstance(value, list):
        return [
            display_data(v, secrets=secrets, redact=redact, field=field, depth=depth + 1)
            for v in value
        ]
    if isinstance(value, dict):
        hidden = {
            "apikey",
            "api_key",
            "token",
            "authorization",
            "x-api-key",
            "tron-pro-api-key",
            "x-cmc_pro_api_key",
            "x-explorer-auth-key",
            "cmc_pro_api_key",
            "private_key",
            "seed_phrase",
        }
        return {
            clean_text(redact_text(k, secrets) if redact else k, 256): "[REDACTED]"
            if redact and k.lower() in hidden
            else display_data(v, secrets=secrets, redact=redact, field=k, depth=depth + 1)
            for k, v in value.items()
        }
    return value


# Market read contracts are frozen from official provider documentation.
def require_market_read(source: str, operation: str, params: dict[str, JsonValue]) -> None:
    """Finite documented market read contracts; no arbitrary URL or HTTP verb."""
    from ledgora_mcp.providers.market_contracts import endpoint, parameters

    _, spec = endpoint(source, operation)
    parameters(spec, params, body=spec.get("method") == "POST")
