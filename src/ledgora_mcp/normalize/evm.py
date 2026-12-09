"""Exact, deterministic EVM normalization. Untrusted names are display-only."""

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from typing import Literal

from pydantic import JsonValue

from ledgora_mcp.chains import Chain
from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import integer, text, timestamp
from ledgora_mcp.models import Activity, Amount, Asset, Balance, Provenance
from ledgora_mcp.safety import validate_address

ZERO = "0x" + "0" * 40


@dataclass(frozen=True)
class SourceRow:
    action: str
    row: dict[str, JsonValue]
    provenance: Provenance


def native_asset(chain: Chain) -> Asset:
    return Asset(
        chain=chain.key,
        kind="native",
        id="native",
        symbol=chain.native_symbol,
        name=None,
        decimals=chain.native_decimals,
    )


def direction(
    sender: str, recipient: str, wallet: str
) -> Literal[
    "transfer_in",
    "transfer_out",
    "self_transfer",
]:
    if sender == recipient == wallet:
        return "self_transfer"
    return "transfer_out" if sender == wallet else "transfer_in"


def token_asset(chain: Chain, row: dict[str, JsonValue], nft: bool = False) -> Asset:
    decimals = 0 if nft else integer(row.get("tokenDecimal"))
    if not 0 <= decimals <= 255:
        raise ProviderError("invalid_response", "Invalid token decimals")
    try:
        token = validate_address(chain.key, text(row.get("contractAddress")))
    except ValueError:
        raise ProviderError(
            "invalid_response", "Invalid token contract in provider response"
        ) from None
    return Asset(
        chain=chain.key,
        kind="nft" if nft else "fungible",
        id=token,
        symbol=text(row.get("tokenSymbol")) or None,
        name=text(row.get("tokenName")) or None,
        decimals=decimals,
    )


def fingerprint(row: dict[str, JsonValue]) -> str:
    fields = (
        "hash",
        "from",
        "to",
        "value",
        "contractAddress",
        "tokenID",
        "tokenValue",
        "traceId",
        "logIndex",
    )
    return hashlib.sha256(json.dumps([row.get(f) for f in fields]).encode()).hexdigest()[:20]


def fee_amount(chain: Chain, row: dict[str, JsonValue]) -> tuple[Amount, bool]:
    fee = integer(row.get("gasUsed")) * integer(row.get("effectiveGasPrice", row.get("gasPrice")))
    partial = chain.key in {"base", "optimism", "arbitrum"} and "l1Fee" not in row
    if "l1Fee" in row:
        fee += integer(row["l1Fee"])
    return Amount.from_raw(str(fee), chain.native_decimals), partial


def normalize_activity(
    chain: Chain,
    wallet: str,
    wallet_label: str | None,
    sources: list[SourceRow],
    labels: dict[str, str],
    saved: set[str],
) -> list[Activity]:
    output: list[Activity] = []
    counts: dict[str, int] = defaultdict(int)
    paid: set[str] = set()
    failed = {
        text(s.row.get("hash"))
        for s in sources
        if s.action == "txlist"
        and (s.row.get("isError") == "1" or s.row.get("txreceipt_status") == "0")
    }
    root = {
        (
            text(s.row.get("hash")),
            text(s.row.get("from")).lower(),
            text(s.row.get("to")).lower(),
            text(s.row.get("value")),
        )
        for s in sources
        if s.action == "txlist"
    }
    for source in sources:
        row = source.row
        sender, recipient = text(row.get("from")).lower(), text(row.get("to")).lower()
        if not recipient:
            recipient = text(row.get("contractAddress")).lower()
        if wallet not in {sender, recipient}:
            continue
        tx_hash = text(row.get("hash")).lower()
        status = "failed" if tx_hash in failed or row.get("isError") == "1" else "success"
        counterparty = recipient if sender == wallet else sender
        details: dict[str, JsonValue] = {}
        endpoint = source.action
        nft = endpoint in {"tokennfttx", "token1155tx"}
        kind: str = direction(sender, recipient, wallet)
        if endpoint == "txlistinternal":
            if status == "failed":
                continue
            if (tx_hash, sender, recipient, text(row.get("value"))) in root and text(
                row.get("traceId")
            ) in {"0", ""}:
                continue  # Do not double-count a provider's root call as an internal transfer.
            if kind != "self_transfer":
                kind = "internal_out" if sender == wallet else "internal_in"
            details["trace_id"] = text(row.get("traceId"))
        if endpoint in {"txlist", "txlistinternal"}:
            asset = native_asset(chain)
            raw = integer(row.get("value", "0"))
            if status == "failed":
                details["attempted_raw"] = str(raw)
                raw, kind = 0, "contract_call"
            elif raw == 0:
                if endpoint == "txlistinternal":
                    continue
                kind = (
                    "approval"
                    if text(row.get("input")).startswith("0x095ea7b3")
                    else "contract_call"
                )
            amount = Amount.from_raw(str(raw), chain.native_decimals)
            details["transaction_index"] = integer(row.get("transactionIndex", "0"))
            if endpoint == "txlist":
                details["method_id"] = text(row.get("methodId"))[:10]
        else:
            if status == "failed":
                continue
            asset = token_asset(chain, row, nft)
            raw = integer(row.get("tokenValue", "1")) if nft else integer(row.get("value"))
            amount = Amount.from_raw(str(raw), asset.decimals or 0)
            if sender == ZERO:
                kind = "mint"
            elif recipient == ZERO:
                kind = "burn"
            if raw == 0:
                details["spam_flags"] = ["zero_value_transfer"]
            if nft:
                details["token_id"] = text(row.get("tokenID"))
                details["token_standard"] = "ERC-1155" if endpoint == "token1155tx" else "ERC-721"
            if row.get("logIndex") is not None:
                details["log_index"] = integer(row["logIndex"])
        key = f"{endpoint}:{fingerprint(row)}"
        ordinal = counts[key]
        counts[key] += 1
        provenance = source.provenance.model_copy(
            update={"explorer_url": chain.explorer_tx_url.format(h=tx_hash)}
        )
        output.append(
            Activity.model_validate(
                {
                    "id": f"{chain.key}:{tx_hash}:{key}:{ordinal}:{wallet}",
                    "chain": chain.key,
                    "time": timestamp(row.get("timeStamp")),
                    "block": integer(row.get("blockNumber")),
                    "tx_hash": tx_hash,
                    "type": kind,
                    "wallet": wallet,
                    "wallet_label": wallet_label,
                    "counterparty": counterparty or None,
                    "counterparty_label": labels.get(counterparty),
                    "asset": asset,
                    "amount": amount,
                    "fee": None,
                    "status": status,
                    "is_internal": counterparty in saved and counterparty != wallet,
                    "details": details,
                    "provenance": provenance,
                }
            )
        )
        if endpoint == "txlist" and sender == wallet and tx_hash not in paid:
            paid.add(tx_hash)
            fee, partial = fee_amount(chain, row)
            fee_details: dict[str, JsonValue] = {"fee_partial": partial}
            output.append(
                Activity(
                    id=f"{chain.key}:{tx_hash}:fee:{wallet}",
                    chain=chain.key,
                    time=timestamp(row.get("timeStamp")),
                    block=integer(row.get("blockNumber")),
                    tx_hash=tx_hash,
                    type="fee",
                    wallet=wallet,
                    wallet_label=wallet_label,
                    counterparty=None,
                    counterparty_label=None,
                    asset=native_asset(chain),
                    amount=fee,
                    fee=None,
                    status="failed" if status == "failed" else "success",
                    is_internal=False,
                    details=fee_details,
                    provenance=provenance,
                )
            )
    groups: dict[str, list[Activity]] = defaultdict(list)
    for activity in output:
        if activity.asset.kind == "fungible" and activity.type in {"transfer_in", "transfer_out"}:
            groups[activity.tx_hash or ""].append(activity)
    for tx_hash, group in groups.items():
        if {r.type for r in group} >= {"transfer_in", "transfer_out"}:
            for activity_row in group:
                activity_row.details["direction"] = (
                    "in" if activity_row.type == "transfer_in" else "out"
                )
                activity_row.details["swap_group"] = f"{chain.key}:{tx_hash}:{wallet}"
                activity_row.type = "swap"
    return output


def normalize_balance(
    chain: Chain,
    wallet: str,
    label: str | None,
    raw: JsonValue,
    asset: Asset,
    provenance: Provenance,
) -> Balance:
    return Balance(
        chain=chain.key,
        wallet=wallet,
        wallet_label=label,
        asset=asset,
        amount=Amount.from_raw(str(integer(raw)), asset.decimals or 0),
        as_of=provenance.fetched_at,
        block=None,
        value=None,
        provenance=provenance,
    )
