"""Validate local-memory operations before any SQLite mutation."""

from typing import Literal

from ledgora_mcp.chains import resolve_chain
from ledgora_mcp.models import AddressLabel, Page, Removal, Wallet
from ledgora_mcp.safety import display_address, infer_chains, validate_address, validate_label
from ledgora_mcp.services.pagination import paginate
from ledgora_mcp.store import Store


class WalletService:
    def __init__(self, store: Store) -> None:
        self.store = store

    async def save_wallet(
        self,
        label: str,
        address: str,
        chains: list[str] | Literal["auto"] = "auto",
    ) -> Wallet:
        label = validate_label(label)
        resolved = (
            infer_chains(address)
            if chains == "auto"
            else list(dict.fromkeys(resolve_chain(c).key for c in chains))
        )
        if not resolved:
            raise ValueError("At least one chain is required")
        addresses = [validate_address(c, address) for c in resolved]
        families = {resolve_chain(c).family for c in resolved} - {"hyperliquid"}
        if len(families) > 1 or (
            "hyperliquid" in {resolve_chain(c).family for c in resolved} and families - {"evm"}
        ):
            raise ValueError("Wallet chains must share an address family")
        return await self.store.save_wallet(
            Wallet(
                label=label,
                address=addresses[0],
                display_address=display_address(resolved[0], address),
                chains=resolved,
            )
        )

    async def list_wallets(self, limit: int = 25, cursor: str | None = None) -> Page[Wallet]:
        return paginate(await self.store.list_wallets(), limit, cursor, "wallets")

    async def remove_wallet(self, label: str) -> Removal:
        return await self.store.remove_wallet(validate_label(label))

    async def label_address(
        self,
        chain: str,
        address: str,
        label: str,
        category: str | None = None,
    ) -> AddressLabel:
        canonical = resolve_chain(chain).key
        if category is not None:
            category = validate_label(category)
        return await self.store.label_address(
            AddressLabel(
                chain=canonical,
                address=validate_address(canonical, address),
                label=validate_label(label),
                category=category,
            )
        )
