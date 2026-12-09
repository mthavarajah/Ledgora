"""Central API endpoint configuration constrained to documented read-provider routes."""

from collections.abc import Mapping
from dataclasses import dataclass, field

# These are non-secret defaults and the trusted endpoint allowlist. Credentials live only
# in environment/.env; listing an API URL never enables write actions or arbitrary hosts.
API_DEFAULTS: dict[str, str] = {
    "BLOCKCHAIN_API_URL": "https://api.blockchain.info/explorer-gateway-kt",
    "ETHERSCAN_API_URL": "https://api.etherscan.io/v2/api",
    "BLOCKSCOUT_API_URL": "https://api.blockscout.com/v2/api",
    "BLOCKSCOUT_BASE_URL": "https://api.blockscout.com",
    "ROUTESCAN_BASE_URL": "https://api.routescan.io/v2/network/mainnet/evm",
    "SOLSCAN_API_URL": "https://pro-api.solscan.io/v2.0",
    "TRONSCAN_API_URL": "https://apilist.tronscanapi.com/api",
    "NEARBLOCKS_API_URL": "https://api.nearblocks.io",
    "HYPERLIQUID_API_URL": "https://api.hyperliquid.xyz/info",
    "HYPERLIQUID_EXPLORER_API_URL": "https://rpc.hyperliquid.xyz/explorer",
    "DEFILLAMA_API_URL": "https://api.llama.fi",
    "DEFILLAMA_COINS_API_URL": "https://coins.llama.fi",
    "DEFILLAMA_STABLECOINS_API_URL": "https://stablecoins.llama.fi",
    "DEFILLAMA_PRO_API_URL": "https://pro-api.llama.fi",
    "CMC_API_URL": "https://pro-api.coinmarketcap.com",
    "CMC_WEBSOCKET_URL": "wss://pro-stream.coinmarketcap.com/v1",
}


@dataclass(frozen=True)
class APIEndpoints:
    values: dict[str, str] = field(default_factory=lambda: dict(API_DEFAULTS), repr=False)

    def url(self, name: str) -> str:
        return self.values[name]

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "APIEndpoints":
        values = {}
        for name, expected in API_DEFAULTS.items():
            value = env.get(name, expected).rstrip("/")
            if value != expected:
                raise ValueError(f"{name} must use its documented allowlisted endpoint")
            values[name] = value
        return cls(values)
