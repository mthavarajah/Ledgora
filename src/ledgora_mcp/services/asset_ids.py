"""Chain-aware identities; base58/currency identities never pass through lowercasing."""

from ledgora_mcp.chains import resolve_chain
from ledgora_mcp.safety import validate_address


def validate_asset(chain: str, value: str) -> str:
    chain = resolve_chain(chain).key
    if value == "native":
        return value
    return validate_address(chain, value)


def supports_asset(chain: str, value: str) -> bool:
    if chain == "hyperliquid":
        # HyperCore tool filters use market names or explicit token identities.
        return (
            value != "native" and not value.startswith("0x") and (":" in value or len(value) < 32)
        )
    try:
        validate_asset(chain, value)
        return True
    except ValueError:
        return False
