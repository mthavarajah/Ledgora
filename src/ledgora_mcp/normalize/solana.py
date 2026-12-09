"""Exact Solana balance changes, not guessed instruction-level asset flows."""

from dataclasses import dataclass
from typing import Literal

from pydantic import JsonValue

from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import integer, obj, records, text, timestamp
from ledgora_mcp.models import Activity, Amount, Asset, Balance, Provenance
from ledgora_mcp.providers.solana_rpc import TOKEN_2022_PROGRAM, TOKEN_PROGRAM

SYSTEM_PROGRAM = "11111111111111111111111111111111"


def asset(mint: str, decimals: int) -> Asset:
    return Asset(
        chain="solana",
        kind="native" if mint == "native" else "fungible",
        id=mint,
        symbol="SOL" if mint == "native" else None,
        name=None,
        decimals=decimals,
    )


def keys(transaction: dict[str, JsonValue]) -> list[str]:
    values = obj(obj(transaction["transaction"])["message"]).get("accountKeys")
    if not isinstance(values, list):
        raise ProviderError("invalid_response", "Missing parsed Solana account keys")
    result = [text(v) if isinstance(v, str) else text(obj(v).get("pubkey")) for v in values]
    if not result or any(not key for key in result):
        raise ProviderError("invalid_response", "Empty Solana account keys")
    return result


def token_entries(meta: dict[str, JsonValue], field: str) -> list[dict[str, JsonValue]]:
    return records(meta.get(field) or [])


def token_owners(meta: dict[str, JsonValue], account_keys: list[str]) -> dict[str, str]:
    candidates: dict[str, set[str]] = {}
    for field in ("preTokenBalances", "postTokenBalances"):
        for row in token_entries(meta, field):
            index = integer(row.get("accountIndex"))
            owner = text(row.get("owner"))
            if owner and index < len(account_keys):
                # Ownership changes are handled independently in token_changes below.
                candidates.setdefault(account_keys[index], set()).add(owner)
    return {key: next(iter(owners)) for key, owners in candidates.items() if len(owners) == 1}


def token_changes(
    meta: dict[str, JsonValue], wallet: str
) -> tuple[dict[str, tuple[int, int]], list[str]]:
    entries = {
        field: token_entries(meta, field) for field in ("preTokenBalances", "postTokenBalances")
    }
    known: dict[tuple[int, str], set[str]] = {}
    for rows in entries.values():
        for row in rows:
            key = (integer(row.get("accountIndex")), text(row.get("mint")))
            if text(row.get("owner")):
                known.setdefault(key, set()).add(text(row["owner"]))
    changes: dict[str, tuple[int, int]] = {}
    warnings: list[str] = []
    for field, rows in entries.items():
        sign = -1 if field == "preTokenBalances" else 1
        for row in rows:
            mint = text(row.get("mint"))
            owner = text(row.get("owner"))
            if not owner:
                candidates = known.get((integer(row.get("accountIndex")), mint), set())
                if len(candidates) == 1:
                    owner = next(iter(candidates))
                else:
                    warnings.append(
                        "Token balance owner unavailable; affected changes cannot be attributed"
                    )
                    continue
            if owner != wallet:
                continue
            amount = obj(row.get("uiTokenAmount"))
            decimals = integer(amount.get("decimals"))
            raw = integer(amount.get("amount"))
            current, previous_decimals = changes.get(mint, (0, decimals))
            if previous_decimals != decimals:
                raise ProviderError(
                    "invalid_response", "Inconsistent decimals for the same Solana mint"
                )
            changes[mint] = (current + sign * raw, decimals)
    return changes, list(dict.fromkeys(warnings))


@dataclass(frozen=True)
class Transfer:
    source: str
    destination: str
    mint: str
    raw: int
    index: str


def parsed_transfers(tx: dict[str, JsonValue]) -> list[Transfer]:
    meta = obj(tx["meta"])
    account_keys = keys(tx)
    owners = token_owners(meta, account_keys)
    mint_by_account: dict[str, str] = {}
    for field in ("preTokenBalances", "postTokenBalances"):
        for row in token_entries(meta, field):
            index = integer(row.get("accountIndex"))
            if index < len(account_keys):
                mint_by_account[account_keys[index]] = text(row.get("mint"))
    message = obj(obj(tx["transaction"])["message"])
    instructions = [
        (f"outer:{i}", r) for i, r in enumerate(records(message.get("instructions") or []))
    ]
    for group in records(meta.get("innerInstructions") or []):
        instructions += [
            (f"inner:{integer(group['index'])}:{i}", r)
            for i, r in enumerate(records(group.get("instructions") or []))
        ]
    result = []
    for instruction_index, instruction in instructions:
        if not isinstance(instruction.get("parsed"), dict):
            continue
        parsed = obj(instruction["parsed"])
        if parsed.get("type") not in {"transfer", "transferChecked"}:
            continue
        info = obj(parsed.get("info"))
        source, destination = text(info.get("source")), text(info.get("destination"))
        program = instruction.get("programId")
        if program == SYSTEM_PROGRAM:
            result.append(
                Transfer(
                    source, destination, "native", integer(info.get("lamports")), instruction_index
                )
            )
        elif program in {TOKEN_PROGRAM, TOKEN_2022_PROGRAM}:
            mint = text(info.get("mint")) or mint_by_account.get(source, "")
            if not mint or source not in owners or destination not in owners:
                continue
            raw = (
                obj(info["tokenAmount"]).get("amount")
                if "tokenAmount" in info
                else info.get("amount")
            )
            result.append(
                Transfer(owners[source], owners[destination], mint, integer(raw), instruction_index)
            )
    return result


def movements(
    data: JsonValue,
    signature: str,
    wallet: str,
    provenance: Provenance,
    wallet_label: str | None = None,
    labels: dict[str, str] | None = None,
    saved: set[str] | None = None,
) -> tuple[list[Activity], list[str]]:
    tx = obj(data)
    meta = obj(tx.get("meta"))
    account_keys = keys(tx)
    warnings = ["Net balance changes; SOL includes rent and account creation/closure"]
    if tx.get("blockTime") is None:
        return [], warnings + ["Transaction block time unavailable; activity cannot be dated"]
    when = timestamp(tx["blockTime"])
    payer = account_keys[0]
    fee = integer(meta.get("fee"))
    failed = meta.get("err") is not None
    labels, saved = labels or {}, saved or set()
    rows: list[Activity] = []
    transfers = [] if failed else parsed_transfers(tx)
    changes, token_warnings = token_changes(meta, wallet)
    warnings.extend(token_warnings)
    if wallet in account_keys:
        index = account_keys.index(wallet)
        pre, post = meta.get("preBalances"), meta.get("postBalances")
        if (
            not isinstance(pre, list)
            or not isinstance(post, list)
            or index >= min(len(pre), len(post))
        ):
            raise ProviderError("invalid_response", "Solana native balance arrays are inconsistent")
        delta = integer(post[index]) - integer(pre[index]) + (fee if payer == wallet else 0)
        changes["native"] = (delta, 9)

    def row(
        mint: str,
        raw: int,
        decimals: int,
        kind: Literal["transfer_in", "transfer_out", "self_transfer", "fee"],
        sub: str,
        counterparty: str | None,
        details: dict[str, JsonValue],
    ) -> Activity:
        return Activity(
            id=f"solana:{signature}:{wallet}:{sub}",
            chain="solana",
            time=when,
            block=integer(tx.get("slot")),
            tx_hash=signature,
            type=kind,
            wallet=wallet,
            wallet_label=wallet_label,
            counterparty=counterparty,
            counterparty_label=labels.get(counterparty) if counterparty else None,
            asset=asset(mint, decimals),
            amount=Amount.from_raw(str(raw), decimals),
            fee=None,
            status="failed" if failed else "success",
            is_internal=counterparty in saved,
            details=details,
            provenance=provenance,
        )

    if not failed:
        for mint, (delta, decimals) in sorted(changes.items()):
            if not delta:
                continue
            matching = [
                t
                for t in transfers
                if t.mint == mint
                and (
                    (delta < 0 and t.source == wallet and t.destination != wallet)
                    or (delta > 0 and t.destination == wallet and t.source != wallet)
                )
            ]
            # Assign a counterparty only when one transfer explains the net amount.
            counterparty = None
            if len(matching) == 1 and matching[0].raw == abs(delta):
                counterparty = matching[0].destination if delta < 0 else matching[0].source
            rows.append(
                row(
                    mint,
                    abs(delta),
                    decimals,
                    "transfer_out" if delta < 0 else "transfer_in",
                    mint,
                    counterparty,
                    {"basis": "net_balance_change", "direction": "out" if delta < 0 else "in"},
                )
            )
        for transfer in transfers:
            if (
                transfer.raw == 0
                and transfer.mint != "native"
                and transfer.mint in changes
                and wallet in {transfer.source, transfer.destination}
            ):
                rows.append(
                    row(
                        transfer.mint,
                        0,
                        changes[transfer.mint][1],
                        "self_transfer"
                        if transfer.source == transfer.destination
                        else "transfer_in"
                        if wallet == transfer.destination
                        else "transfer_out",
                        transfer.index,
                        transfer.source if wallet == transfer.destination else transfer.destination,
                        {
                            "basis": "parsed_zero_transfer",
                            "direction": "in" if wallet == transfer.destination else "out",
                        },
                    )
                )
            if transfer.source == wallet == transfer.destination and transfer.raw > 0:
                decimals = changes.get(transfer.mint, (0, 9 if transfer.mint == "native" else 0))[1]
                if transfer.mint not in changes:
                    continue
                rows.append(
                    row(
                        transfer.mint,
                        transfer.raw,
                        decimals,
                        "self_transfer",
                        transfer.index,
                        wallet,
                        {"basis": "parsed_self_transfer"},
                    )
                )
        directions = {
            r.details.get("direction")
            for r in rows
            if r.type != "self_transfer" and int(r.amount.raw) > 0
        }
        if directions == {"in", "out"} and any(r.asset.kind == "fungible" for r in rows):
            for r in rows:
                if r.type in {"transfer_in", "transfer_out"}:
                    r.type = "swap"
                    r.details["swap_group"] = signature
                    r.details["swap_heuristic"] = True
    if wallet == payer and fee:
        rows.append(row("native", fee, 9, "fee", "fee", None, {"direction": "out"}))
    return sorted(rows, key=lambda r: (r.time, r.id), reverse=True), list(dict.fromkeys(warnings))


def balances(
    data: JsonValue, wallet: str, label: str | None, provenance: Provenance, *, native: bool = False
) -> list[Balance]:
    result = obj(data)
    block = integer(obj(result.get("context")).get("slot"))
    totals: dict[str, tuple[int, int]] = {}
    if native:
        totals["native"] = (integer(result.get("value")), 9)
    else:
        for record in records(result.get("value")):
            info = obj(obj(obj(obj(record.get("account")).get("data")).get("parsed")).get("info"))
            if info.get("owner") != wallet:
                raise ProviderError(
                    "invalid_response", "Token account belongs to a different owner"
                )
            mint = text(info.get("mint"))
            amount = obj(info.get("tokenAmount"))
            raw, decimals = integer(amount.get("amount")), integer(amount.get("decimals"))
            previous, previous_decimals = totals.get(mint, (0, decimals))
            if previous_decimals != decimals:
                raise ProviderError("invalid_response", "Inconsistent Solana mint decimals")
            totals[mint] = (previous + raw, decimals)
    return [
        Balance(
            chain="solana",
            wallet=wallet,
            wallet_label=label,
            asset=asset(mint, decimals),
            amount=Amount.from_raw(str(raw), decimals),
            as_of=provenance.fetched_at,
            block=block,
            value=None,
            provenance=provenance,
        )
        for mint, (raw, decimals) in sorted(totals.items())
        if raw or mint == "native"
    ]
