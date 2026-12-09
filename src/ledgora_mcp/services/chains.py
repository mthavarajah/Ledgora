"""Configuration readiness, not provider health or implemented data capability."""

from ledgora_mcp.chains import CHAINS, Chain
from ledgora_mcp.config import Provider, Settings
from ledgora_mcp.models import ChainSupport, Page
from ledgora_mcp.services.pagination import paginate

_PAID_ETHERSCAN = {"base", "bnb", "optimism", "avalanche"}


def _evm_support(chain: Chain, settings: Settings) -> ChainSupport:
    routes = settings.routes[chain.key]
    keys = {
        "etherscan_v2": settings.etherscan_api_key,
        "blockscout": settings.blockscout_api_key,
        "routescan": True,
    }
    provider: Provider | None = next(
        (p for p in routes if keys[p] and not (p == "routescan" and chain.key == "bnb")),
        None,
    )
    status = (
        "unavailable"
        if provider is None
        else ("available" if provider == routes[0] else "degraded")
    )
    caveats = [
        "Configuration only; provider connectivity and plan have not been verified.",
        "EVM tools are implemented in M1; no health probe is performed here.",
    ]
    if chain.key in _PAID_ETHERSCAN:
        caveats.append(
            "Etherscan activity requires a paid plan; key presence does not confirm access."
        )
        if provider == "etherscan_v2":
            status = "degraded"
    if chain.key == "bnb":
        caveats.append("Routescan BNB is RPC-only; no indexed Data API fallback is available.")
    if chain.key == "arbitrum":
        caveats.append(
            "Etherscan free community-pool access may be throttled (unverified spec claim)."
        )
    if provider is None:
        caveats.append("Configure a suitable API key; paid Etherscan access is required for BNB.")
    return ChainSupport(
        chain=chain.key,
        family=chain.family,
        chainid=chain.chainid,
        native_symbol=chain.native_symbol,
        native_decimals=chain.native_decimals,
        status="available"
        if status == "available"
        else "degraded"
        if status == "degraded"
        else "unavailable",
        provider=provider,
        data_tools_implemented=True,
        capabilities={
            "native_balances": "configured" if provider else "unavailable",
            "fungible_balances": "full_portfolio"
            if settings.blockscout_api_key
            and chain.key in {"ethereum", "base", "arbitrum", "polygon", "optimism"}
            else "known_contracts_only",
            "activity": "configured" if provider else "unavailable",
            "transactions": "configured" if provider else "unavailable",
            "token_holders": "free"
            if settings.blockscout_api_key
            and chain.key in {"ethereum", "base", "arbitrum", "polygon", "optimism"}
            else "not_available_on_free_tier",
            "usd_valuation": "disabled"
            if settings.pricing == "off"
            else "exact_asset_identity_only",
        },
        features=[
            "wallet_memory",
            "get_balances",
            "get_activity",
            "get_transaction",
            "explain_transaction",
            "get_contract",
            "get_token_info",
            "get_token_holders",
            "get_chain_status",
        ],
        caveats=caveats,
        licence_notes=[
            "Etherscan free data requires attribution (per spec); check provider terms."
        ],
    )


def chain_support(chain: Chain, settings: Settings) -> ChainSupport:
    if chain.family == "evm":
        return _evm_support(chain, settings)
    if chain.key == "hyperliquid":
        return ChainSupport(
            chain=chain.key,
            family=chain.family,
            chainid=None,
            native_symbol=chain.native_symbol,
            native_decimals=chain.native_decimals,
            status="available",
            provider="hyperliquid_info",
            data_tools_implemented=True,
            features=[
                "wallet_memory",
                "get_balances",
                "get_activity",
                "hl_account",
                "hl_fills",
                "hl_funding_payments",
                "hl_ledger",
                "hl_open_orders",
                "hl_market",
                "hl_l1_transactions",
            ],
            capabilities={
                "account": "keyless",
                "activity": "keyless_with_history_limits",
                "explorer": "recent_transactions_only",
                "usd_valuation": "canonical_USDC_only_other_HyperCore_assets_unpriced",
            },
            caveats=[
                "Configuration readiness only; this tool makes no network probe.",
                "Info and Explorer share 1200 request weight per minute per IP.",
                "Only the 10,000 most recent fills are accessible.",
                "Default perp DEX summary; unified equity is not double-counted.",
            ],
        )

    if chain.key == "solana":
        return ChainSupport(
            chain="solana",
            family="solana",
            chainid=None,
            native_symbol="SOL",
            native_decimals=9,
            status="available",
            provider="solana_rpc",
            data_tools_implemented=True,
            features=[
                "wallet_memory",
                "get_balances",
                "get_activity",
                "get_transaction",
                "explain_transaction",
                "get_token_info",
                "get_token_holders",
                "get_chain_status",
            ],
            capabilities={
                "balances": "SPL_and_Token_2022",
                "activity": "net_balance_changes",
                "token_holders": "top_20_token_accounts_not_owners",
                "usd_valuation": "disabled"
                if settings.pricing == "off"
                else "exact_asset_identity_only",
            },
            caveats=[
                "Configuration only; no network probe is performed.",
                "Public RPC may throttle or disable expensive reads; configure SOLANA_RPC_URL.",
                "History uses currently owned token accounts and provider retention.",
                "Optional paid Solscan integration awaits a key and live verification.",
            ],
        )

    provider = {"tron": "tronscan", "near": "nearblocks"}[chain.key]
    has_key = bool(settings.tronscan_api_key) if chain.key == "tron" else True
    caveats = [
        "Configuration only; no live health/plan probe is performed.",
        "USD valuation is optional; unsupported identities and missing prices remain null.",
    ]
    licences = []
    if chain.key == "tron":
        caveats.extend(
            [
                "Tronscan accounts/balances and sender fee history require TRONSCAN_API_KEY.",
                "History/holders have a 10000-result window; keyless reads are not guaranteed.",
            ]
        )
    if chain.key == "near":
        caveats.extend(
            [
                "NearBlocks v3 only; conservative six requests/minute and pages up to 25.",
                "Receipt deposits and refunds are gross flows; account perspectives overlap.",
            ]
        )
        licences.append(
            "Powered by Nearblocks.io APIs; confirm plan/attribution terms before commercial use."
        )
    return ChainSupport(
        chain=chain.key,
        family=chain.family,
        chainid=None,
        native_symbol=chain.native_symbol,
        native_decimals=chain.native_decimals,
        status="available" if has_key else "degraded",
        provider=provider,
        data_tools_implemented=True,
        capabilities={
            "balances": "configured" if has_key else "requires_api_key",
            "activity": "configured_with_completeness_warnings",
            "transactions": "configured",
            "token_holders": "provider_indexed",
            "usd_valuation": "disabled"
            if settings.pricing == "off"
            else "exact_asset_identity_only",
        },
        features=[
            "wallet_memory",
            "get_balances",
            "get_activity",
            "get_transaction",
            "explain_transaction",
            "get_token_info",
            "get_token_holders",
            "get_chain_status",
        ],
        caveats=caveats,
        licence_notes=licences,
    )


def list_supported_chains(
    settings: Settings,
    limit: int = 25,
    cursor: str | None = None,
) -> Page[ChainSupport]:
    items = [chain_support(c, settings) for c in CHAINS]
    display_names = {
        "ethereum": "Ethereum",
        "base": "Base",
        "arbitrum": "Arbitrum One",
        "bnb": "BNB Smart Chain (BscScan)",
        "polygon": "Polygon PoS",
        "avalanche": "Avalanche C-Chain",
        "optimism": "OP Mainnet",
        "solana": "Solana",
        "tron": "TRON",
        "hyperliquid": "Hyperliquid HyperCore",
        "near": "NEAR",
    }
    for item, chain in zip(items, CHAINS, strict=True):
        item.name = display_names[chain.key]
        item.aliases = list(chain.aliases)
        item.explorer_url = chain.explorer_tx_url.split("{h}")[0]
        if item.data_tools_implemented:
            item.features.append("raw_query")
            item.capabilities["raw_query"] = "strict_read_allowlist"
            item.capabilities["spam_flags"] = "non_destructive_heuristics"
    return paginate(items, limit, cursor, "chains")
