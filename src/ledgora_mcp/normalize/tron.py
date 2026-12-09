"""Tronscan raw-string amounts, execution-aware transfers and resource burn fees."""

import hashlib
import json
from typing import Literal

from pydantic import JsonValue

from ledgora_mcp.json_types import integer, obj, records, text
from ledgora_mcp.models import Activity, Amount, Asset, Provenance
from ledgora_mcp.normalize.exact import epoch_time


def native() -> Asset:
    return Asset(chain="tron", kind="native", id="native", symbol="TRX", name="TRON", decimals=6)


def asset(info: dict[str, JsonValue], identifier: str | None = None) -> Asset:
    mint = identifier or text(info.get("tokenId")) or text(info.get("contract_address"))
    if mint == "_" or mint == "native":
        return native()
    return Asset(
        chain="tron",
        kind="fungible",
        id=mint,
        symbol=text(info.get("tokenAbbr")) or text(info.get("symbol")) or None,
        name=text(info.get("tokenName")) or text(info.get("name")) or None,
        decimals=integer(info.get("tokenDecimal", info.get("decimals"))),
    )


def transfer(
    data: dict[str, JsonValue],
    wallet: str,
    provenance: Provenance,
    *,
    token: bool = False,
    label: str | None = None,
) -> Activity | None:
    sender = text(data.get("from_address" if token else "from"))
    recipient = text(data.get("to_address" if token else "to"))
    if wallet not in {sender, recipient}:
        return None
    if token and data.get("event_type") == "Approval":
        return None
    hashed = text(data.get("transaction_id" if token else "hash"))
    successful = (
        data.get("finalResult", data.get("contract_ret", data.get("contractRet", "SUCCESS")))
        == "SUCCESS"
        and data.get("revert") not in {True}
        and (not token or data.get("status", 0) == 0)
    )
    if not successful:
        return None
    info = obj(data.get("tokenInfo") or {})
    if token and info.get("tokenType") in {"trc721", "trc1155"}:
        return None
    identity = (
        asset(obj(data.get("tokenInfo") or {}), text(data.get("contract_address")))
        if token
        else native()
    )
    discriminator = (
        text(data.get("internal_hash"))
        or hashlib.sha256(
            json.dumps(
                [
                    sender,
                    recipient,
                    identity.id,
                    data.get("quant" if token else "amount"),
                    data.get("event_index"),
                    data.get("log_index"),
                ],
                sort_keys=True,
            ).encode()
        ).hexdigest()[:24]
    )
    kind: Literal["self_transfer", "transfer_in", "transfer_out", "internal_in", "internal_out"] = (
        "self_transfer"
        if sender == recipient
        else "internal_in"
        if data.get("internal_transaction") and wallet == recipient
        else "internal_out"
        if data.get("internal_transaction")
        else "transfer_in"
        if wallet == recipient
        else "transfer_out"
    )
    return Activity(
        id=f"tron:{hashed}:{wallet}:{discriminator}",
        chain="tron",
        time=epoch_time(data.get("block_ts" if token else "block_timestamp"), 1000),
        block=integer(data.get("block")),
        tx_hash=hashed,
        type=kind,
        wallet=wallet,
        wallet_label=label,
        counterparty=sender if wallet == recipient else recipient,
        counterparty_label=None,
        asset=identity,
        amount=Amount.from_raw(
            str(integer(data.get("quant" if token else "amount"))), identity.decimals or 0
        ),
        fee=None,
        status="success" if data.get("confirmed") in {True} else "pending",
        is_internal=False,
        details={
            "internal_transaction": bool(data.get("internal_transaction")),
            "direction": "in" if wallet == recipient else "out",
        },
        provenance=provenance.model_copy(
            update={"explorer_url": "https://tronscan.org/#/transaction/" + hashed}
        ),
    )


def network_fee(tx: dict[str, JsonValue]) -> Amount | None:
    cost = obj(tx.get("cost") or {})
    if not all(k in cost for k in ("fee", "net_fee", "energy_fee")):
        return None
    return Amount.from_raw(str(sum(integer(cost[k]) for k in ("fee", "net_fee", "energy_fee"))), 6)


def fee_activity(
    tx: dict[str, JsonValue], wallet: str, provenance: Provenance, label: str | None = None
) -> Activity | None:
    fee = network_fee(tx)
    if (
        tx.get("ownerAddress") != wallet
        or fee is None
        or not integer(fee.raw)
        or not tx.get("confirmed")
    ):
        return None
    hashed = text(tx.get("hash"))
    return Activity(
        id=f"tron:{hashed}:{wallet}:fee",
        chain="tron",
        time=epoch_time(tx.get("timestamp"), 1000),
        block=integer(tx.get("block")),
        tx_hash=hashed,
        type="fee",
        wallet=wallet,
        wallet_label=label,
        counterparty=None,
        counterparty_label=None,
        asset=native(),
        amount=fee,
        fee=None,
        status="success"
        if tx.get("contractRet") == "SUCCESS" and not tx.get("revert")
        else "failed",
        is_internal=False,
        details={"direction": "out", "fee_source": "Tronscan resource burn sum"},
        provenance=provenance.model_copy(
            update={"explorer_url": "https://tronscan.org/#/transaction/" + hashed}
        ),
    )


def transaction_movements(tx: dict[str, JsonValue], provenance: Provenance) -> list[Activity]:
    rows = []
    hashed = text(tx.get("hash"))
    successful = (
        tx.get("contractRet") == "SUCCESS" and not tx.get("revert") and bool(tx.get("confirmed"))
    )
    transfers = []
    if successful:
        if tx.get("contractType") == 1:
            transfers.append(
                {
                    "from_address": tx.get("ownerAddress"),
                    "to_address": tx.get("toAddress"),
                    "token_id": "_",
                    "amount_str": obj(tx.get("contractData") or {}).get("amount"),
                    "decimals": 6,
                }
            )
        transfers_value = tx.get("transfersAllList")
        if isinstance(transfers_value, list):
            transfers.extend(obj(v) for v in transfers_value)
        elif isinstance(tx.get("trc20TransferInfo"), list):
            transfers.extend(
                obj(v)
                for v in records(tx["trc20TransferInfo"])
                if isinstance(v, dict) and v.get("status") == 0
            )
        for i, item in enumerate(transfers):
            if item.get("type") == "Approval":
                continue
            identifier = text(item.get("token_id")) or text(item.get("contract_address"))
            identity = asset(item, identifier)
            # Adapt only execution-backed records to the shared transfer normalizer.
            record: dict[str, JsonValue] = {
                "from_address": item.get("from_address"),
                "to_address": item.get("to_address"),
                "contract_address": identifier,
                "tokenInfo": {
                    "tokenId": identity.id,
                    "tokenDecimal": identity.decimals,
                    "symbol": identity.symbol,
                    "name": identity.name,
                },
                "quant": item.get("amount_str"),
                "transaction_id": hashed,
                "block_ts": tx.get("timestamp"),
                "block": tx.get("block"),
                "confirmed": True,
                "status": 0,
                "event_index": i,
            }
            for wallet in dict.fromkeys(
                [text(item.get("from_address")), text(item.get("to_address"))]
            ):
                if not wallet:
                    continue
                row = transfer(record, wallet, provenance, token=True)
                if row:
                    row.id = f"tron:{hashed}:{wallet}:tx-event:{i}"
                    rows.append(row)
    fee = fee_activity(tx, text(tx.get("ownerAddress")), provenance)
    if fee:
        rows.append(fee)
    return rows
