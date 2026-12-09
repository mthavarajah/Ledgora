"""Annotate suspicious activity without removing rows or claiming unknown verification."""

import json
import time
from typing import TYPE_CHECKING

from pydantic import JsonValue

from ledgora_mcp.chains import resolve_chain
from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import JSON, obj
from ledgora_mcp.models import Activity, Wallet
from ledgora_mcp.safety import clean_text, validate_address
from ledgora_mcp.store import Store

if TYPE_CHECKING:
    from ledgora_mcp.providers.etherscan_compat import EvmRouter

TOKEN_CHECK_BUDGET = 4
TRANSFER_TYPES = {
    "transfer_in",
    "transfer_out",
    "self_transfer",
    "internal_in",
    "internal_out",
    "swap",
    "mint",
    "burn",
}


def address_group(chain: str, address: str) -> tuple[str, str]:
    family = resolve_chain(chain).family
    return ("evm", address.lower()) if family in {"evm", "hyperliquid"} else (family, address)


def fingerprint(chain: str, address: str) -> tuple[str, str, str]:
    family, canonical = address_group(chain, address)
    visible = canonical[2:] if family == "evm" else canonical
    return family, visible[:4], visible[-4:]


def annotate(
    rows: list[Activity], wallets: list[Wallet], verification: dict[tuple[str, str], bool | None]
) -> None:
    index: dict[tuple[str, str, str], list[tuple[str, str]]] = {}
    for wallet in wallets:
        for chain in wallet.chains:
            _, canonical = address_group(chain, wallet.address)
            entry = (canonical, wallet.label)
            matches = index.setdefault(fingerprint(chain, wallet.address), [])
            if entry not in matches:
                matches.append(entry)
    for row in rows:
        existing = row.details.get("spam_flags")
        flags = {v for v in existing if isinstance(v, str)} if isinstance(existing, list) else set()
        flags.difference_update({"address_poisoning", "unverified_contract", "zero_value_transfer"})
        row.details.pop("poisoning_match_labels", None)
        if (
            row.asset.kind in {"fungible", "nft", "spot"}
            and row.type in TRANSFER_TYPES
            and int(row.amount.raw) == 0
            and not row.details.get("amount_unavailable")
        ):
            flags.add("zero_value_transfer")
        if row.counterparty:
            _, counterparty = address_group(row.chain, row.counterparty)
            poisoning_labels = [
                label
                for address, label in index.get(fingerprint(row.chain, row.counterparty), [])
                if address != counterparty
            ]
            # An exact saved address is not a lookalike, even if it resembles another wallet.
            exact = any(
                address == counterparty
                for address, _ in index.get(fingerprint(row.chain, row.counterparty), [])
            )
            if poisoning_labels and not exact:
                flags.add("address_poisoning")
                row.details["poisoning_match_labels"] = [
                    clean_text(v, 128) for v in sorted(set(poisoning_labels))[:5]
                ]
        if resolve_chain(row.chain).family == "evm" and row.asset.kind in {"fungible", "nft"}:
            key = (row.chain, row.asset.id.lower())
            verified = verification.get(key)
            row.details["contract_verification"] = (
                "verified" if verified is True else "unverified" if verified is False else "unknown"
            )
            if verified is False:
                flags.add("unverified_contract")
        row.details["spam_flags"] = JSON.validate_python(sorted(flags))


def verified_source(data: JsonValue) -> bool | None:
    if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
        return None
    value = data[0]
    source = value.get("SourceCode")
    if isinstance(source, str):
        if source.strip():
            return True
        if "ABI" in value:
            return False
    return None


class ActivitySafety:
    def __init__(self, store: Store, router: "EvmRouter | None" = None) -> None:
        self.store, self.router = store, router

    async def apply(self, rows: list[Activity]) -> list[str]:
        statuses: dict[tuple[str, str], bool | None] = {}
        warnings = []
        lookups = 0
        for row in rows:
            if resolve_chain(row.chain).family != "evm" or row.asset.kind not in {
                "fungible",
                "nft",
            }:
                continue
            address = validate_address(row.chain, row.asset.id)
            key = (row.chain, address)
            if key in statuses:
                continue
            cache = "verification:" + row.chain + ":" + address
            cached = await self.store.cache_get(cache, int(time.time()))
            if cached is not None:
                value = obj(JSON.validate_json(cached)).get("verified")
                if type(value) is bool:
                    statuses[key] = value
                    continue
            statuses[key] = None
            if self.router is None:
                continue
            if lookups >= TOKEN_CHECK_BUDGET:
                warnings.append(
                    "Token verification lookup budget reached; remaining verification is unknown"
                )
                continue
            lookups += 1
            try:
                result = await self.router.fetch(
                    resolve_chain(row.chain),
                    "contract",
                    "getsourcecode",
                    {"address": address},
                    ttl=3600,
                )
                statuses[key] = verified_source(result.data)
            except ProviderError as error:
                if error.code == "contract_not_verified":
                    statuses[key] = False
                else:
                    warnings.append(
                        f"{row.chain}: verification unavailable ({error.code}); status unknown"
                    )
            if statuses[key] is not None:
                await self.store.cache_put(
                    cache,
                    json.dumps({"verified": statuses[key]}),
                    int(time.time()) + (86400 if statuses[key] else 3600),
                )
        annotate(rows, await self.store.list_wallets(), statuses)
        return list(dict.fromkeys(warnings))
