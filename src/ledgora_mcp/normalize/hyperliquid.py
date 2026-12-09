"""Exact HyperCore amounts and normalized read records; no guessed USD valuations."""

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext

from pydantic import JsonValue

from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import integer, obj, records, text
from ledgora_mcp.models import Activity, Amount, Asset, Balance, HLPosition, Provenance
from ledgora_mcp.safety import clean_text, validate_tx_hash

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def ms_time(value: JsonValue) -> datetime:
    try:
        return EPOCH + timedelta(milliseconds=integer(value))
    except OverflowError:
        raise ProviderError(
            "invalid_response", "Hyperliquid returned an invalid millisecond timestamp"
        ) from None


def decimal(value: JsonValue) -> Decimal:
    if (
        not isinstance(value, str)
        or len(value) > 512
        or not re.fullmatch(
            r"[+-]?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?",
            value.strip(),
        )
    ):
        raise ProviderError(
            "invalid_response", "Expected an exact Hyperliquid decimal string; floats are rejected"
        )
    number = Decimal(value.strip())
    exponent = number.as_tuple().exponent
    if not isinstance(exponent, int) or abs(exponent) > 255 or len(number.as_tuple().digits) > 256:
        raise ProviderError("invalid_response", "Hyperliquid decimal exceeds supported precision")
    return number


def decimal_text(value: JsonValue) -> str:
    return format(decimal(value), "f")


def amount(number: Decimal, minimum_decimals: int = 0) -> Amount:
    if not number.is_finite() or number < 0:
        raise ProviderError("invalid_response", "Amount magnitude must be finite and nonnegative")
    number = number.copy_abs() if number.is_zero() else number
    value = format(number, "f")
    whole, _, fraction = value.partition(".")
    fraction = fraction.rstrip("0")
    decimals = max(minimum_decimals, len(fraction))
    if decimals > 255:
        raise ProviderError("invalid_response", "Amount exceeds supported precision")
    raw = (whole + fraction.ljust(decimals, "0")).lstrip("0") or "0"
    return Amount.from_raw(raw, decimals)


def product(left: JsonValue, right: JsonValue) -> Decimal:
    a, b = decimal(left), decimal(right)
    with localcontext() as context:
        context.prec = 1024
        return a * b


def asset(identifier: str, symbol: str | None, decimals: int, *, kind: str = "other") -> Asset:
    return Asset.model_validate(
        {
            "chain": "hyperliquid",
            "kind": kind,
            "id": identifier,
            "symbol": clean_text(symbol, 64) if symbol else None,
            "name": None,
            "decimals": decimals,
        }
    )


def spot_assets(meta: dict[str, JsonValue]) -> dict[int, Asset]:
    catalog: dict[int, Asset] = {}
    for token in records(meta.get("tokens", [])):
        index = integer(token.get("index"))
        precision = integer(token.get("weiDecimals"))
        identifier = text(token.get("tokenId"))
        if not re.fullmatch(r"0x[0-9a-fA-F]{32}", identifier) or precision > 255:
            raise ProviderError(
                "invalid_response", "Invalid HyperCore spot token identity or decimals"
            )
        catalog[index] = asset(
            identifier.lower(), text(token.get("name")) or None, precision, kind="spot"
        )
    return catalog


def spot_balances(
    wallet: str,
    label: str | None,
    state: dict[str, JsonValue],
    catalog: dict[int, Asset],
    provenance: Provenance,
) -> tuple[list[Balance], list[str]]:
    result: list[Balance] = []
    warnings: list[str] = []
    for row in records(state.get("balances", [])):
        if row.get("token") is None:
            warnings.append(
                "Hyperliquid spot row has no token index; omitted rather than matched by symbol"
            )
            continue
        index = integer(row["token"])
        if index not in catalog:
            warnings.append(f"Hyperliquid token index {index} has no metadata; balance omitted")
            continue
        token = catalog[index]
        quantity = decimal(row.get("total"))
        if quantity < 0:
            warnings.append(
                f"Hyperliquid {token.id}: negative debt is excluded from unsigned balances"
            )
            continue
        scaled = amount(quantity, token.decimals or 0)
        if scaled.decimals != token.decimals:
            warnings.append(f"Hyperliquid {token.id}: precision exceeds metadata; balance omitted")
            continue
        result.append(
            Balance(
                chain="hyperliquid",
                wallet=wallet,
                wallet_label=label,
                asset=token,
                amount=scaled,
                as_of=provenance.fetched_at,
                block=None,
                value=None,
                provenance=provenance,
            )
        )
    return result, warnings


def positions(state: dict[str, JsonValue], provenance: Provenance) -> list[HLPosition]:
    output = []
    for record in records(state.get("assetPositions", [])):
        row = obj(record.get("position"))
        leverage = obj(row.get("leverage", {}))
        output.append(
            HLPosition(
                coin=clean_text(text(row.get("coin")), 64),
                size=decimal_text(row.get("szi")),
                entry_price=decimal_text(row["entryPx"])
                if row.get("entryPx") is not None
                else None,
                position_value=decimal_text(row.get("positionValue")),
                unrealized_pnl=decimal_text(row.get("unrealizedPnl")),
                margin_used=decimal_text(row.get("marginUsed")),
                liquidation_price=decimal_text(row["liquidationPx"])
                if row.get("liquidationPx") is not None
                else None,
                leverage=integer(leverage["value"]) if leverage.get("value") is not None else None,
                leverage_type=clean_text(text(leverage.get("type")), 64) or None,
                provenance=provenance,
            )
        )
    return output


def _provenance(source: Provenance, tx_hash: str | None) -> Provenance:
    return source.model_copy(
        update={
            "explorer_url": f"https://app.hyperliquid.xyz/explorer/tx/{tx_hash}"
            if tx_hash
            else None
        }
    )


def display_json(value: JsonValue, field: str = "") -> JsonValue:
    """Keep provider extras as data, with bounded untrusted text."""
    if isinstance(value, str):
        numeric_fields = {
            "px",
            "sz",
            "fee",
            "closedPnl",
            "usdc",
            "amount",
            "fundingRate",
            "szi",
            "startPosition",
            "commission",
            "netWithdrawnUsd",
            "requestedUsd",
            "basis",
            "closingCost",
        }
        if field in numeric_fields and len(value) <= 512 and re.fullmatch(r"[+\-0-9.eE]+", value):
            return value
        return clean_text(value, 64 if field in {"coin", "symbol", "feeToken"} else 256)
    if isinstance(value, list):
        return [display_json(item, field) for item in value]
    if isinstance(value, dict):
        return {key: display_json(item, key) for key, item in value.items()}
    return value


def normalize_event(
    operation: str,
    row: dict[str, JsonValue],
    wallet: str,
    label: str | None,
    provenance: Provenance,
    quotes: dict[str, Asset],
    labels: dict[str, str],
    saved: set[str],
) -> tuple[list[Activity], list[str]]:
    occurred = ms_time(row.get("time"))
    tx_hash = text(row.get("hash")) or None
    if tx_hash:
        validate_tx_hash("hyperliquid", tx_hash)
    details = dict(row)
    warnings: list[str] = []
    identity = hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()[:24]
    coin = clean_text(text(row.get("coin")), 64)
    counterparty: str | None = None
    kind: str
    fee_number = Decimal(0)
    fee_asset: Asset | None = None
    if operation == "userFillsByTime":
        notional = product(row.get("px"), row.get("sz"))
        if notional < 0:
            raise ProviderError("invalid_response", "Fill price/size must be nonnegative")
        quantity = amount(notional)
        quote = quotes.get(text(row.get("coin")))
        unit = quote.symbol if quote else None
        token = asset(
            coin,
            unit,
            quantity.decimals,
            kind="spot" if coin.startswith("@") or "/" in coin else "perp",
        )
        kind = "swap" if token.kind == "spot" else "perp_fill"
        details["amount_unit"] = (
            f"{unit} notional" if unit else "quote notional; quote asset unavailable"
        )
        details["market"] = coin
        if quote:
            details["quote_asset_id"] = quote.id
        else:
            warnings.append(
                f"Hyperliquid {json.dumps(coin)}: quote identity unknown; currency not guessed"
            )
        identity = f"fill:{integer(row.get('tid'))}"
        fee_number = decimal(row.get("fee", "0"))
        fee_symbol = text(row.get("feeToken")).strip()
        # The API names fee denominations but does not supply a token ID here.
        fee_asset = asset(
            f"fee-denomination:{fee_symbol}",
            fee_symbol or None,
            amount(fee_number.copy_abs()).decimals,
        )
    else:
        delta = obj(row.get("delta"))
        subtype = text(delta.get("type"))
        details["delta"] = delta
        if operation == "userFunding":
            number = decimal(delta.get("usdc"))
            quantity = amount(number.copy_abs(), 6)
            token = asset("funding-denomination:USDC", "USDC", quantity.decimals)
            kind = "funding"
            details["direction"] = "in" if number >= 0 else "out"
            details["market"] = clean_text(text(delta.get("coin")), 64)
        else:
            raw_number: JsonValue = delta.get("usdc", delta.get("amount"))
            if subtype == "vaultWithdraw":
                raw_number = delta.get("netWithdrawnUsd")
            if raw_number is None:
                quantity = Amount.from_raw("0", 0)
                token = asset("unresolved-ledger-amount", None, 0)
                kind = "liquidation" if subtype == "liquidation" else "other"
                details["amount_unavailable"] = True
                warnings.append(
                    f"Hyperliquid ledger {subtype}: amount unknown; retained as an unscaled event"
                )
            else:
                number = decimal(raw_number)
                quantity = amount(number.copy_abs())
                symbol = "USDC" if "usdc" in delta or subtype == "vaultWithdraw" else None
                token = asset(
                    "ledger-denomination:USDC"
                    if symbol
                    else text(delta.get("token")) or "unresolved-ledger-token",
                    symbol,
                    quantity.decimals,
                )
                if subtype in {"vaultDeposit", "vaultWithdraw"}:
                    vault_is_wallet = text(delta.get("vault")).lower() == wallet
                    incoming = vault_is_wallet == (subtype == "vaultDeposit")
                    kind = "deposit" if incoming else "withdrawal"
                elif subtype == "deposit":
                    kind, incoming = "deposit", True
                elif subtype in {"withdraw", "withdrawal"}:
                    kind, incoming = "withdrawal", False
                elif subtype == "liquidation":
                    kind, incoming = "liquidation", number >= 0
                elif subtype == "accountClassTransfer":
                    kind = "self_transfer"
                    incoming = delta.get("toPerp") is True
                    details["within_account"] = True
                    details["from_compartment"] = "spot" if incoming else "perps"
                    details["to_compartment"] = "perps" if incoming else "spot"
                else:
                    sender, recipient = (
                        text(delta.get("user")).lower(),
                        text(delta.get("destination")).lower(),
                    )
                    kind = (
                        "self_transfer"
                        if sender == recipient == wallet
                        else "transfer_out"
                        if sender == wallet
                        else "transfer_in"
                        if recipient == wallet
                        else "other"
                    )
                    incoming = kind == "transfer_in" or number >= 0 and kind == "other"
                details["direction"] = (
                    "internal"
                    if details.get("within_account")
                    else "unknown"
                    if kind == "other"
                    else "in"
                    if incoming
                    else "out"
                )
                if details["direction"] == "unknown":
                    warnings.append(
                        f"Ledger {json.dumps(subtype)}: direction unknown; retained as other"
                    )
                candidates = [text(delta.get(k)).lower() for k in ("destination", "user", "vault")]
                counterparty = next(
                    (c for c in candidates if re.fullmatch(r"0x[0-9a-f]{40}", c) and c != wallet),
                    None,
                )
                # Vault ledger feeds can describe the external user's action. Preserve scope.
                details["ledger_type"] = subtype
                if symbol is None:
                    details["amount_unit"] = "provider token amount; denomination not inferred"
                if subtype in {"withdraw", "withdrawal"} and delta.get("fee") is not None:
                    fee_number = decimal(delta["fee"])
                    fee_asset = asset(
                        "ledger-denomination:USDC", "USDC", amount(fee_number.copy_abs()).decimals
                    )
    event = Activity.model_validate(
        {
            "id": f"hyperliquid:{tx_hash or identity}:{identity}:{wallet}",
            "chain": "hyperliquid",
            "time": occurred,
            "block": None,
            "tx_hash": tx_hash,
            "type": kind,
            "wallet": wallet,
            "wallet_label": label,
            "counterparty": counterparty,
            "counterparty_label": labels.get(counterparty or ""),
            "asset": token,
            "amount": quantity,
            "fee": None,
            "status": "success",
            "is_internal": counterparty in saved,
            "details": display_json(details),
            "provenance": _provenance(provenance, tx_hash),
        }
    )
    output = [event]
    if fee_number != 0 and fee_asset is not None:
        fee_amount = amount(fee_number.copy_abs())
        output.append(
            event.model_copy(
                update={
                    "id": event.id + ":fee",
                    "type": "fee",
                    "asset": fee_asset,
                    "amount": fee_amount,
                    "counterparty": None,
                    "counterparty_label": None,
                    "is_internal": False,
                    "details": {
                        "direction": "in" if fee_number < 0 else "out",
                        "fee_rebate": fee_number < 0,
                    },
                }
            )
        )
    return output, warnings
