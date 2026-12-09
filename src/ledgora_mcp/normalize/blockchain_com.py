"""Exact documented explorer fields, with UTXO ownership and history caveats."""

from datetime import datetime

from pydantic import JsonValue

from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import integer, obj, records, text
from ledgora_mcp.models import (
    Amount,
    Asset,
    Balance,
    ExplorerBlock,
    ExplorerLeg,
    ExplorerReport,
    ExplorerTransaction,
    MetricPoint,
    MetricSeries,
    Provenance,
)
from ledgora_mcp.normalize.exact import epoch_time, number
from ledgora_mcp.providers.etherscan_compat import RawResult
from ledgora_mcp.safety import clean_text

NATIVES = {
    "btc": ("bitcoin", "BTC", 8),
    "bch": ("bitcoin-cash", "BCH", 8),
    "eth": ("ethereum", "ETH", 18),
    "sol": ("solana", "SOL", 9),
}


def native(chain: str) -> Asset:
    canonical, symbol, decimals = NATIVES[chain]
    return Asset(
        chain=canonical, kind="native", id="native", symbol=symbol, name=symbol, decimals=decimals
    )


def amount(value: JsonValue, decimals: int) -> Amount:
    return Amount.from_raw(str(integer(value)), decimals)


def optional_integer(value: JsonValue) -> int | None:
    return integer(value) if value is not None else None


def time(value: JsonValue) -> datetime | None:
    return epoch_time(value, 1) if value is not None else None


def balance(
    data: dict[str, JsonValue],
    chain: str,
    address: str,
    provenance: Provenance,
    *,
    token: bool = False,
) -> Balance:
    asset = native(chain)
    raw = data.get("confirmed") if chain in {"btc", "bch"} else data.get("balance")
    if token:
        decimals = optional_integer(data.get("decimals"))
        if decimals is None:
            raise ProviderError(
                "missing_decimals",
                "Token decimals are unavailable; refusing to guess",
                "blockchain_com",
            )
        asset = Asset(
            chain=asset.chain,
            kind="fungible",
            id=text(data.get("contractAddress") or data.get("mint")),
            symbol=text(data.get("symbol")) or None,
            name=text(data.get("name")) or None,
            decimals=decimals,
        )
    return Balance(
        chain=asset.chain,
        wallet=address,
        wallet_label=None,
        asset=asset,
        amount=amount(raw, asset.decimals or 0),
        as_of=provenance.fetched_at,
        block=None,
        value=None,
        provenance=provenance,
    )


def transaction(
    data: dict[str, JsonValue], chain: str, provenance: Provenance
) -> ExplorerTransaction:
    asset = native(chain)
    decimals = asset.decimals or 0
    hashed = text(data.get("txId") or data.get("hash"))
    if not hashed:
        raise ProviderError("invalid_response", "Transaction identity is missing", "blockchain_com")
    status = "unknown"
    if chain in {"btc", "bch"}:
        status = (
            "pending"
            if data.get("mempool") is True
            else "success"
            if data.get("blockHeight") is not None
            else "unknown"
        )
        if data.get("deleted") is True:
            status = "unknown"
    elif chain == "eth":
        if data.get("blockNumber") is None and data.get("state") == "PENDING":
            status = "pending"
        elif data.get("success") is True or data.get("status") == 1:
            status = "success"
        elif data.get("success") is False or data.get("status") == 0:
            status = "failed"
    else:
        status = text(data.get("status"))
        if status not in {"success", "failed", "pending"}:
            status = "unknown"
    output = ExplorerTransaction(
        chain=asset.chain,
        tx_hash=hashed,
        block=optional_integer(
            data.get("blockHeight", data.get("blockNumber", data.get("blockId")))
        ),
        time=time(data.get("time", data.get("timestamp", data.get("mempoolTime")))),
        status="success"
        if status == "success"
        else "failed"
        if status == "failed"
        else "pending"
        if status == "pending"
        else "unknown",
        sender=text(data.get("from") or data.get("feePayer")) or None,
        recipient=text(data.get("to")) or None,
        fee=amount(data["fee"], decimals) if data.get("fee") is not None else None,
        value=amount(data["value"], decimals)
        if chain == "eth" and data.get("value") is not None
        else None,
        provenance=provenance,
    )
    if chain in {"btc", "bch"}:
        for key in ("inputs", "outputs"):
            for leg in records(data.get(key, []))[:200]:
                output.legs.append(
                    ExplorerLeg(
                        address=text(leg.get("address")) or None,
                        asset=asset,
                        amount=amount(leg["value"], 8) if leg.get("value") is not None else None,
                        direction="input" if key == "inputs" else "output",
                        coinbase=leg.get("coinbase") is True,
                    )
                )
    elif chain == "sol":
        for leg in records(data.get("movements", []))[:200]:
            identifier = text(leg.get("identifier"))
            d = optional_integer(leg.get("decimals"))
            token = (
                asset
                if identifier == "native"
                else Asset(
                    chain="solana",
                    kind="fungible",
                    id=identifier,
                    symbol=text(leg.get("symbol")) or None,
                    name=None,
                    decimals=d,
                )
            )
            direction = text(leg.get("type"))
            if direction not in {"sent", "received"}:
                raise ProviderError(
                    "invalid_response", "Unknown explorer movement direction", "blockchain_com"
                )
            output.legs.append(
                ExplorerLeg(
                    address=text(leg.get("address")) or None,
                    asset=token,
                    amount=amount(leg["amount"], d) if d is not None else None,
                    raw_amount=str(integer(leg["amount"])),
                    direction="sent" if direction == "sent" else "received",
                )
            )
    return output


def block(data: dict[str, JsonValue], chain: str, provenance: Provenance) -> ExplorerBlock:
    return ExplorerBlock(
        chain=NATIVES[chain][0],
        height=integer(
            data.get("blockId") if chain == "sol" else data.get("height", data.get("blockId"))
        ),
        hash=text(data.get("hash") or data.get("blockHash")) or None,
        time=time(data.get("time", data.get("timestamp", data.get("blockTime")))),
        transaction_count=optional_integer(data.get("txCount", data.get("transactionCount"))),
        provenance=provenance,
    )


def chart(result: RawResult, metric: str) -> ExplorerReport:
    root = obj(result.data)
    output = ExplorerReport(chain="bitcoin", provenance=[result.provenance])
    if metric == "pools":
        output.statistics = {
            clean_text(k, 128): str(integer(v)) for k, v in list(root.items())[:200]
        }
        return output
    points = [
        MetricPoint(time=epoch_time(row.get("x"), 1), value=format(number(row.get("y")), "f"))
        for row in records(root.get("values", []))
    ]
    if len(points) > 2000:
        output.warnings.append("Chart trimmed to the most recent 2000 points.")
    points = sorted(points, key=lambda point: point.time)[-2000:]
    output.series.append(
        MetricSeries(
            metric=metric,
            entity="bitcoin",
            unit=clean_text(text(root.get("unit")), 128),
            points=points,
            latest=points[-1] if points else None,
            changes={},
            provenance=result.provenance,
        )
    )
    return output
