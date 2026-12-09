"""NearBlocks v3 event/receipt identities and nanosecond timestamps."""

from typing import Literal

from pydantic import JsonValue

from ledgora_mcp.json_types import integer, obj, records, text
from ledgora_mcp.models import Activity, Amount, Asset, Provenance
from ledgora_mcp.normalize.exact import epoch_time, number
from ledgora_mcp.safety import clean_text


def native() -> Asset:
    return Asset(chain="near", kind="native", id="native", symbol="NEAR", name="NEAR", decimals=24)


def asset(contract: str, meta: dict[str, JsonValue]) -> Asset:
    return Asset(
        chain="near",
        kind="fungible",
        id=contract,
        symbol=text(meta.get("symbol")) or None,
        name=text(meta.get("name")) or None,
        decimals=integer(meta.get("decimals")),
    )


def event(
    data: dict[str, JsonValue],
    wallet: str,
    provenance: Provenance,
    *,
    stream: str,
    label: str | None = None,
) -> Activity | None:
    hashed = text(data.get("transaction_hash"))
    receipt = text(data.get("receipt_id"))
    block = obj(data.get("block") or {})
    ns = data.get(
        "block_timestamp", data.get("included_in_block_timestamp", block.get("block_timestamp"))
    )
    counterparty = None
    kind: Literal["transfer_in", "transfer_out", "self_transfer", "mint", "burn", "fee"]
    details: dict[str, JsonValue] = {"receipt_id": receipt}
    status: Literal["success", "failed", "pending"] = "success"
    if stream == "fts":
        if data.get("affected_account_id") != wallet:
            return None
        signed = number(data.get("delta_amount"))
        if signed != signed.to_integral_value():
            return None
        amount_raw = str(int(signed.copy_abs()))
        identity = asset(text(data.get("contract_account_id")), obj(data.get("meta") or {}))
        counterparty = text(data.get("involved_account_id")) or None
        kind = (
            "mint"
            if data.get("cause") == "MINT"
            else "burn"
            if data.get("cause") == "BURN"
            else "self_transfer"
            if counterparty == wallet
            else "transfer_out"
            if signed < 0
            else "transfer_in"
        )
        sub = (
            f"ft:{receipt}:{integer(data.get('event_index'))}:"
            f"{text(data.get('contract_account_id'))}:{data.get('event_type')}"
        )
        details["direction"] = "out" if signed < 0 else "in"
    elif stream == "receipts":
        sender = text(data.get("predecessor_account_id"))
        recipient = text(data.get("receiver_account_id"))
        if (
            wallet not in {sender, recipient}
            or obj(data.get("outcome") or {}).get("status") is not True
        ):
            return None
        raw = integer(obj(data.get("actions_agg") or {}).get("deposit", "0"))
        if not raw:
            return None
        amount_raw = str(raw)
        identity = native()
        counterparty = sender if recipient == wallet else recipient
        kind = (
            "self_transfer"
            if sender == recipient
            else "transfer_in"
            if recipient == wallet
            else "transfer_out"
        )
        sub = "receipt:" + receipt
        details["basis"] = "executed_receipt_attached_deposit"
    else:
        if data.get("signer_account_id") != wallet:
            return None
        raw = integer(obj(data.get("outcomes_agg") or {}).get("transaction_fee", "0"))
        if not raw:
            return None
        amount_raw = str(raw)
        identity = native()
        kind = "fee"
        sub = "fee"
        status = "failed" if obj(data.get("outcomes") or {}).get("status") is False else "success"
    return Activity(
        id=f"near:{hashed}:{wallet}:{sub}",
        chain="near",
        time=epoch_time(ns, 1000000000),
        block=integer(block.get("block_height")),
        tx_hash=hashed,
        type=kind,
        wallet=wallet,
        wallet_label=label,
        counterparty=counterparty,
        counterparty_label=None,
        asset=identity,
        amount=Amount.from_raw(amount_raw, identity.decimals or 0),
        fee=None,
        status=status,
        is_internal=False,
        details=details,
        provenance=provenance.model_copy(
            update={"explorer_url": "https://nearblocks.io/txns/" + hashed}
        ),
    )


def receipt_tree(
    data: JsonValue, tx_hash: str
) -> tuple[list[dict[str, JsonValue]], list[dict[str, JsonValue]]]:
    """Flatten execution receipts; never expose embedded signed payloads or method args."""
    root = obj(data)
    stack = [root]
    events: list[dict[str, JsonValue]] = []
    summaries: list[dict[str, JsonValue]] = []
    visited = set()
    while stack:
        node = stack.pop()
        identifier = text(node.get("receipt_id"))
        if not identifier or identifier in visited:
            continue
        visited.add(identifier)
        actions = records(node.get("actions") or [])
        deposit = sum(integer(obj(a.get("args") or {}).get("deposit", "0")) for a in actions)
        block = obj(node.get("block") or {})
        record: dict[str, JsonValue] = {
            **node,
            "transaction_hash": tx_hash,
            "actions_agg": {"deposit": str(deposit)},
            "included_in_block_timestamp": block.get("block_timestamp"),
        }
        events.append(record)
        summaries.append(
            {
                "receipt_id": identifier,
                "predecessor": node.get("predecessor_account_id"),
                "receiver": node.get("receiver_account_id"),
                "status": obj(node.get("outcome") or {}).get("status"),
                "deposit": str(deposit),
                "methods": [clean_text(text(a.get("method")), 128) for a in actions],
            }
        )
        children = node.get("receipts") or []
        if isinstance(children, list):
            stack.extend(obj(v) for v in reversed(children))
    return events, summaries
