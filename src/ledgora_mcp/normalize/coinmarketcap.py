"""Normalize CMC metadata, quotes and numeric rows without exposing raw provider JSON."""

from urllib.parse import urlsplit

from pydantic import JsonValue

from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import integer, obj, text
from ledgora_mcp.models import AssetReference, ContractReference, Provenance, Quote
from ledgora_mcp.normalize.defillama import decimal_text
from ledgora_mcp.services.evm_common import parse_time


def entries(data: JsonValue) -> list[dict[str, JsonValue]]:
    if isinstance(data, list):
        return [v for v in data if isinstance(v, dict)]
    if isinstance(data, dict):
        if "id" in data or "symbol" in data:
            return [data]
        output = []
        for value in data.values():
            if isinstance(value, dict):
                output.append(value)
            elif isinstance(value, list):
                output.extend(v for v in value if isinstance(v, dict))
        return output
    raise ProviderError("invalid_response", "CMC data is not a collection")


def quote(data: dict[str, JsonValue], provenance: Provenance) -> Quote:
    usd = obj(obj(data.get("quote") or {}).get("USD") or {})
    price = usd.get("price")
    return Quote(
        asset_id="cmc:" + str(integer(data.get("id"))),
        symbol=text(data.get("symbol")) or None,
        name=text(data.get("name")) or None,
        price_usd=decimal_text(price) if price is not None else None,
        market_cap_usd=decimal_text(usd["market_cap"])
        if usd.get("market_cap") is not None
        else None,
        volume_24h_usd=decimal_text(usd["volume_24h"])
        if usd.get("volume_24h") is not None
        else None,
        change_pct={
            k.removeprefix("percent_change_"): decimal_text(v)
            for k, v in usd.items()
            if k.startswith("percent_change_") and v is not None
        },
        rank=integer(data["cmc_rank"]) if data.get("cmc_rank") is not None else None,
        as_of=parse_time(
            text(usd.get("last_updated") or data.get("last_updated")) or None, provenance.fetched_at
        ),
        provenance=provenance,
    )


def metadata(data: dict[str, JsonValue], provenance: Provenance) -> AssetReference:
    contracts = []
    platform = data.get("platform")
    if isinstance(platform, dict) and platform.get("token_address"):
        contracts.append(
            ContractReference(
                chain=text(platform.get("name")), address=text(platform.get("token_address"))
            )
        )
    contract_rows = data.get("contract_address")
    for row in contract_rows[:200] if isinstance(contract_rows, list) else []:
        if isinstance(row, dict):
            name = text(obj(row.get("platform") or {}).get("name"))
            if name and row.get("contract_address"):
                contracts.append(
                    ContractReference(chain=name, address=text(row.get("contract_address")))
                )
    urls: list[str] = []
    for group in obj(data.get("urls") or {}).values():
        if isinstance(group, list):
            urls.extend(
                v[:1024]
                for v in group
                if isinstance(v, str) and urlsplit(v).scheme in {"https", "http"}
            )
    return AssetReference(
        id="cmc:" + str(integer(data.get("id"))),
        symbol=text(data.get("symbol")) or None,
        name=text(data.get("name")) or None,
        description=text(data.get("description")) or None,
        contracts=contracts,
        urls=urls[:20],
        provenance=provenance,
    )
