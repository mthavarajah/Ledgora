"""Chain registry; TVL names and contract-price namespaces are distinct."""

from dataclasses import dataclass
from typing import Literal

Family = Literal["evm", "solana", "tron", "hyperliquid", "near"]


@dataclass(frozen=True)
class Chain:
    key: str
    aliases: tuple[str, ...]
    family: Family
    chainid: int | None
    native_symbol: str
    native_decimals: int
    explorer_tx_url: str
    defillama_key: (
        str | None
    )  # Price namespace verified by real contract quotes; None = unsupported.
    native_price_id: str | None  # Verified via native quotes and /v2/chains gasTokenGeckoId.
    cmc_native_id: int | None = None  # VERIFY: populate from CMC map in M4b.
    pricing_verified: bool = True  # DefiLlama only; does not verify CMC identity/plan.

    @property
    def defillama_name(self) -> str:
        return {
            "ethereum": "Ethereum",
            "base": "Base",
            "arbitrum": "Arbitrum",
            "bnb": "BSC",
            "polygon": "Polygon",
            "avalanche": "Avalanche",
            "optimism": "OP Mainnet",
            "solana": "Solana",
            "tron": "Tron",
            "near": "Near",
            "hyperliquid": "Hyperliquid L1",
        }[self.key]


CHAINS: tuple[Chain, ...] = (
    Chain(
        "ethereum",
        ("eth", "mainnet"),
        "evm",
        1,
        "ETH",
        18,
        "https://etherscan.io/tx/{h}",
        "ethereum",
        "coingecko:ethereum",
    ),
    Chain(
        "base",
        (),
        "evm",
        8453,
        "ETH",
        18,
        "https://basescan.org/tx/{h}",
        "base",
        "coingecko:ethereum",
    ),
    Chain(
        "arbitrum",
        ("arb", "arbitrum-one"),
        "evm",
        42161,
        "ETH",
        18,
        "https://arbiscan.io/tx/{h}",
        "arbitrum",
        "coingecko:ethereum",
    ),
    Chain(
        "bnb",
        ("bsc", "bscscan", "bnb-chain", "bnb-smart-chain", "binance-smart-chain"),
        "evm",
        56,
        "BNB",
        18,
        "https://bscscan.com/tx/{h}",
        "bsc",
        "coingecko:binancecoin",
    ),
    Chain(
        "polygon",
        ("matic", "pol"),
        "evm",
        137,
        "POL",
        18,
        "https://polygonscan.com/tx/{h}",
        "polygon",
        "coingecko:polygon-ecosystem-token",
    ),
    Chain(
        "avalanche",
        ("avax", "avalanche-c"),
        "evm",
        43114,
        "AVAX",
        18,
        "https://snowtrace.io/tx/{h}",
        "avax",
        "coingecko:avalanche-2",
    ),
    Chain(
        "optimism",
        ("op", "op-mainnet"),
        "evm",
        10,
        "ETH",
        18,
        "https://optimistic.etherscan.io/tx/{h}",
        "optimism",
        "coingecko:ethereum",
    ),
    Chain(
        "solana",
        ("sol",),
        "solana",
        None,
        "SOL",
        9,
        "https://solscan.io/tx/{h}",
        "solana",
        "coingecko:solana",
    ),
    Chain(
        "tron",
        ("trx",),
        "tron",
        None,
        "TRX",
        6,
        "https://tronscan.org/#/transaction/{h}",
        "tron",
        "coingecko:tron",
    ),
    # VERIFY HyperCore explorer URL; USDC is margin denomination, not an L1 native coin.
    Chain(
        "hyperliquid",
        ("hl", "hypercore"),
        "hyperliquid",
        None,
        "USDC",
        6,
        "https://app.hyperliquid.xyz/explorer/tx/{h}",
        None,
        "coingecko:usd-coin",
    ),
    Chain(
        "near",
        (),
        "near",
        None,
        "NEAR",
        24,
        "https://nearblocks.io/txns/{h}",
        "near",
        "coingecko:near",
    ),
)
_LOOKUP = {alias: chain for chain in CHAINS for alias in (chain.key, *chain.aliases)}


def resolve_chain(name: str) -> Chain:
    """Resolve canonical names and documented aliases, case-insensitively."""
    try:
        return _LOOKUP[name.strip().lower()]
    except KeyError:
        raise ValueError("Unknown chain; use list_supported_chains") from None
