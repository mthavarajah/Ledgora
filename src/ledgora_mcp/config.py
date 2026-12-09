"""Environment-only configuration and static provider routing; no network probes."""

import json
import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from ledgora_mcp.chains import resolve_chain
from ledgora_mcp.endpoints import APIEndpoints

Provider = Literal["etherscan_v2", "blockscout", "routescan"]
DEFAULT_ROUTES: dict[str, tuple[Provider, ...]] = {
    "ethereum": ("etherscan_v2", "blockscout"),
    "polygon": ("etherscan_v2", "blockscout"),
    "arbitrum": ("blockscout", "etherscan_v2"),
    "base": ("blockscout", "etherscan_v2"),
    "optimism": ("blockscout", "etherscan_v2"),
    "avalanche": ("routescan", "etherscan_v2"),
    "bnb": ("etherscan_v2",),
}
PROVIDER_CHAINS: dict[Provider, set[str]] = {
    "etherscan_v2": set(DEFAULT_ROUTES),
    "blockscout": {"ethereum", "polygon", "arbitrum", "base", "optimism"},
    "routescan": {"avalanche"},  # BNB has RPC, but no indexed Data API coverage.
}


@dataclass(frozen=True)
class Settings:
    etherscan_api_key: str = field(default="", repr=False)
    blockscout_api_key: str = field(default="", repr=False)
    routescan_api_key: str = field(default="", repr=False)
    solscan_api_key: str = field(default="", repr=False)
    tronscan_api_key: str = field(default="", repr=False)
    nearblocks_api_key: str = field(default="", repr=False)
    defillama_api_key: str = field(default="", repr=False)
    cmc_api_key: str = field(default="", repr=False)
    blockchain_api_key: str = field(default="", repr=False)
    solana_rpc_url: str = field(default="https://api.mainnet-beta.solana.com", repr=False)
    solana_rpc_rps: float = 2.0
    nearblocks_rps: float = 0.1
    cmc_keyless_base: str = "https://pro-api.coinmarketcap.com/public-api"
    cmc_monthly_credit_cap: int = 15000
    cmc_websocket_enabled: bool = False
    pricing: Literal["defillama", "cmc", "off"] = "defillama"
    db_path: Path = field(default_factory=lambda: Path("~/.ledgora/state.db").expanduser())
    routes: dict[str, tuple[Provider, ...]] = field(default_factory=lambda: dict(DEFAULT_ROUTES))
    log_level: str = "INFO"
    api_endpoints: APIEndpoints = field(default_factory=APIEndpoints)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        values = os.environ if env is None else env
        routes = dict(DEFAULT_ROUTES)
        raw_routes = values.get("LEDGORA_ROUTING", "").strip()
        if raw_routes:
            try:
                overrides: object = json.loads(raw_routes)
                if not isinstance(overrides, dict):
                    raise ValueError
                for key, provider in overrides.items():
                    if not isinstance(key, str) or not isinstance(provider, str):
                        raise ValueError
                    chain = next(
                        (c for c in DEFAULT_ROUTES if str(resolve_chain(c).chainid) == key), key
                    )
                    chain = resolve_chain(chain).key
                    if provider not in PROVIDER_CHAINS or chain not in PROVIDER_CHAINS[provider]:
                        raise ValueError
                    # Narrow to a literal after validating untrusted environment input.
                    selected: Provider = (
                        "etherscan_v2"
                        if provider == "etherscan_v2"
                        else "blockscout"
                        if provider == "blockscout"
                        else "routescan"
                    )
                    routes[chain] = (selected, *(p for p in DEFAULT_ROUTES[chain] if p != selected))
            except (ValueError, TypeError, KeyError):
                raise ValueError(
                    "LEDGORA_ROUTING must map supported EVM chains to providers"
                ) from None
        pricing = values.get("LEDGORA_PRICING", "defillama")
        if pricing not in {"defillama", "cmc", "off"}:
            raise ValueError("LEDGORA_PRICING must be defillama, cmc or off")
        try:
            cap = int(values.get("CMC_MONTHLY_CREDIT_CAP", "15000"))
            if cap <= 0:
                raise ValueError
        except ValueError:
            raise ValueError("CMC_MONTHLY_CREDIT_CAP must be a positive integer") from None
        level = values.get("LEDGORA_LOG_LEVEL", "INFO").upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("LEDGORA_LOG_LEVEL must be a standard logging level")
        try:
            solana_rps = float(values.get("SOLANA_RPC_RPS", "2"))
            if not math.isfinite(solana_rps) or not 0 < solana_rps <= 100:
                raise ValueError
        except ValueError:
            raise ValueError("SOLANA_RPC_RPS must be positive and at most 100") from None
        try:
            near_rps = float(values.get("NEARBLOCKS_RPS", "0.1"))
            if not math.isfinite(near_rps) or not 0 < near_rps <= 100:
                raise ValueError
        except ValueError:
            raise ValueError("NEARBLOCKS_RPS must be positive and at most 100") from None
        return cls(
            etherscan_api_key=values.get("ETHERSCAN_API_KEY", "").strip(),
            blockscout_api_key=values.get("BLOCKSCOUT_API_KEY", "").strip(),
            routescan_api_key=values.get("ROUTESCAN_API_KEY", "").strip(),
            solscan_api_key=values.get("SOLSCAN_API_KEY", "").strip(),
            tronscan_api_key=values.get("TRONSCAN_API_KEY", "").strip(),
            nearblocks_api_key=values.get("NEARBLOCKS_API_KEY", "").strip(),
            defillama_api_key=values.get("DEFILLAMA_API_KEY", "").strip(),
            cmc_api_key=values.get("CMC_API_KEY", "").strip(),
            blockchain_api_key=values.get("BLOCKCHAIN_API_KEY", "").strip(),
            solana_rpc_url=values.get("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com"),
            solana_rpc_rps=solana_rps,
            nearblocks_rps=near_rps,
            cmc_keyless_base=values.get("CMC_KEYLESS_BASE", cls.cmc_keyless_base),
            cmc_monthly_credit_cap=cap,
            cmc_websocket_enabled=values.get("LEDGORA_CMC_WEBSOCKET", "0") == "1",
            pricing="defillama" if pricing == "defillama" else "cmc" if pricing == "cmc" else "off",
            db_path=Path(values.get("LEDGORA_DB", "~/.ledgora/state.db")).expanduser(),
            routes=routes,
            log_level=level,
            api_endpoints=APIEndpoints.from_env(values),
        )
