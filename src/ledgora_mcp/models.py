"""Normalized public records and local-memory tool outputs."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Generic, Literal, Self, TypeVar

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    StrictStr,
    ValidationInfo,
    field_validator,
    model_validator,
)

from ledgora_mcp.safety import clean_text, display_data

T = TypeVar("T")


def decimal_string(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(
        r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", value
    ):
        raise ValueError("expected a finite decimal string, never a float")
    return value


DecimalString = Annotated[str, BeforeValidator(decimal_string)]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("*", mode="after")
    @classmethod
    def normalize_fields(cls, value: object, info: ValidationInfo) -> object:
        if isinstance(value, str) and info.field_name in {"symbol", "name", "coin"}:
            return clean_text(value, 64 if info.field_name in {"symbol", "coin"} else 128)
        if info.field_name == "details" and isinstance(value, dict):
            return display_data(value)
        if isinstance(value, str) and info.field_name == "description":
            return clean_text(value, 256)
        if isinstance(value, datetime):
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError("timestamps must be timezone-aware")
            return value.astimezone(UTC)
        return value


class Provenance(Model):
    provider: str  # "etherscan_v2" | "blockscout" | "routescan" | "solana_rpc" | "solscan"
    # | "tronscan" | "hyperliquid_info" | "hyperliquid_explorer" | "nearblocks"
    # | "defillama" | "defillama_pro" | "coinmarketcap" | "coinmarketcap_keyless"
    endpoint: str  # e.g. "account/tokentx" or "POST /info type=userFills"
    fetched_at: datetime  # UTC
    explorer_url: str | None  # human link, e.g. https://basescan.org/tx/<hash>


class Amount(Model):
    raw: StrictStr  # integer string in smallest unit (wei, lamports, sun, drops, yocto)
    decimals: Annotated[int, Field(strict=True, ge=0, le=255)]
    value: DecimalString  # Decimal as string, exact (never float)

    @model_validator(mode="after")
    def check_exact(self) -> Self:
        if not re.fullmatch(r"[0-9]+", self.raw):
            raise ValueError("raw must be a nonnegative integer string")
        digits = self.raw.lstrip("0") or "0"
        scaled = digits.zfill(self.decimals + 1)
        expected = (
            scaled
            if self.decimals == 0
            else scaled[: -self.decimals] + "." + scaled[-self.decimals :]
        )
        if Decimal(self.value) != Decimal(expected):
            raise ValueError("value must equal raw scaled by decimals")
        return self

    @classmethod
    def from_raw(cls, raw: str, decimals: int) -> Self:
        if type(decimals) is not int or not 0 <= decimals <= 255:
            raise ValueError("decimals must be an integer between 0 and 255")
        if not re.fullmatch(r"[0-9]+", raw):
            raise ValueError("raw must be a nonnegative integer string")
        digits = (raw.lstrip("0") or "0").zfill(decimals + 1)
        value = digits if decimals == 0 else digits[:-decimals] + "." + digits[-decimals:]
        return cls(raw=raw, decimals=decimals, value=value)


class Asset(Model):
    chain: str  # canonical chain key (section 6)
    kind: Literal["native", "fungible", "nft", "perp", "spot", "other"]
    id: str  # canonical asset id: "native", contract/mint address, coin name
    symbol: str | None = Field(description="Untrusted, display only")
    name: str | None = Field(description="Untrusted, display only")
    decimals: int | None


class Activity(Model):
    id: str  # stable: f"{chain}:{tx_hash}:{sub_index}"
    chain: str
    time: datetime  # UTC
    block: int | None  # block / slot / ledger index; None for Hyperliquid info data
    tx_hash: str | None
    type: Literal[
        "transfer_in",
        "transfer_out",
        "self_transfer",
        "internal_in",
        "internal_out",
        "fee",
        "swap",
        "contract_call",
        "mint",
        "burn",
        "approval",
        "stake",
        "unstake",
        "reward",
        "perp_fill",
        "funding",
        "deposit",
        "withdrawal",
        "liquidation",
        "other",
    ]
    wallet: str  # the watched address this row is about
    wallet_label: str | None
    counterparty: str | None
    counterparty_label: str | None  # from our labels table or provider names (NearBlocks)
    asset: Asset
    amount: Amount  # always positive; direction is in `type`
    value: Valuation | None = None
    fee: Amount | None  # network fee paid by `wallet` for this tx (once per tx)
    status: Literal["success", "failed", "pending"]
    is_internal: bool  # counterparty is another saved wallet of the same user
    details: dict[str, JsonValue]  # family-specific extras (e.g. perp side/px/closedPnl)
    provenance: Provenance


class Balance(Model):
    chain: str
    wallet: str
    wallet_label: str | None
    asset: Asset
    amount: Amount
    as_of: datetime
    block: int | None
    value: Valuation | None  # filled when pricing is on
    provenance: Provenance


class FiatValue(Model):
    currency: str
    rate_from_usd: DecimalString
    value: DecimalString
    rate_time: datetime
    provenance: Provenance


class Preferences(Model):
    currency: str
    warnings: list[str] = Field(default_factory=list)


class Valuation(Model):
    display_value: FiatValue | None = None
    currency: Literal["USD"]
    price: DecimalString  # Decimal string
    value: DecimalString  # amount.value * price, Decimal string
    price_source: Literal["defillama", "coinmarketcap"]
    price_time: datetime  # time the price refers to (historical for activity rows)
    confidence: float | None  # DefiLlama confidence if returned
    # Activity gets the same optional `value: Valuation | None` field, priced at the row's time.


class Quote(Model):  # CMC / DefiLlama market quote for one asset
    confidence: float | None = None
    asset_id: str  # "cmc:1027" | "defillama:ethereum:0x..." | "coingecko:ethereum"
    symbol: str | None = Field(description="Untrusted, display only")
    name: str | None = Field(description="Untrusted, display only")
    price_usd: DecimalString | None
    market_cap_usd: DecimalString | None
    volume_24h_usd: DecimalString | None
    change_pct: dict[str, DecimalString]  # {"1h": "...", "24h": "...", "7d": "..."}
    rank: int | None
    as_of: datetime
    provenance: Provenance


class MetricPoint(Model):
    time: datetime
    value: DecimalString  # Decimal string


class MetricSeries(Model):  # TVL, volume, fees, stablecoin mcap, global mcap, F&G...
    metric: str  # "tvl" | "dex_volume" | "fees" | "revenue" | "stablecoin_mcap" | ...
    entity: str  # protocol slug, chain key, stablecoin id, "global"
    unit: str  # "USD" | "index" | "percent"
    latest: MetricPoint | None
    changes: dict[str, DecimalString]  # {"1d": "...", "7d": "...", "30d": "..."} when available
    points: list[MetricPoint]  # trimmed to requested range; default last 30 daily points
    provenance: Provenance


class RankedRow(
    Model
):  # generic row for "top N" style answers (protocols, chains, coins, exchanges)
    rank: int
    id: str
    name: str
    metrics: dict[str, DecimalString]
    provenance: Provenance


class ValueTotals(Model):
    display_value: FiatValue | None = None
    currency: Literal["USD"] = "USD"
    by_chain: dict[str, DecimalString]
    total: DecimalString
    priced_items: int
    unpriced_items: int
    scope: Literal["page", "query_so_far"] = "page"
    complete: bool = False


class Page(Model, Generic[T]):
    totals: ValueTotals | None = None
    items: list[T]
    next_cursor: str | None  # opaque; encode provider + its own cursor/page/block
    warnings: list[str]  # e.g. "Base: free tier unavailable, used Blockscout"


class Wallet(Model):
    label: str
    address: str
    display_address: str
    chains: list[str]


class AddressLabel(Model):
    chain: str
    address: str
    label: str
    category: str | None = None


class Removal(Model):
    label: str
    removed: bool


class ChainSupport(Model):
    name: str | None = None
    aliases: list[str] = Field(default_factory=list)
    explorer_url: str | None = None
    chain: str
    family: str
    chainid: int | None
    native_symbol: str
    native_decimals: int
    status: Literal["available", "degraded", "unavailable"]
    provider: str | None
    verified: bool = False
    data_tools_implemented: bool = False
    capabilities: dict[str, str] = Field(default_factory=dict)
    features: list[str] = Field(default_factory=lambda: ["wallet_memory"])
    caveats: list[str] = Field(default_factory=list)
    licence_notes: list[str] = Field(default_factory=list)


Activity.model_rebuild()
Balance.model_rebuild()


class ContractReference(Model):
    chain: str
    address: str


class AssetReference(Model):
    id: str
    symbol: str | None
    name: str | None
    description: str | None = None
    contracts: list[ContractReference] = Field(default_factory=list)
    urls: list[str] = Field(default_factory=list)
    provenance: Provenance


class DataReport(Model):
    credits_estimated: bool = False
    entity: str
    rows: list[RankedRow] = Field(default_factory=list)
    quotes: list[Quote] = Field(default_factory=list)
    series: list[MetricSeries] = Field(default_factory=list)
    assets: list[AssetReference] = Field(default_factory=list)
    statistics: dict[str, DecimalString] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)
    provenance: list[Provenance] = Field(default_factory=list)
    next_cursor: str | None = None
    warnings: list[str] = Field(default_factory=list)
    credits_used: int = 0
    credit_budget_used: int | None = None


class BlockAtTime(Model):
    chain: str
    height: int
    time: datetime
    requested_at: datetime
    provenance: Provenance


class Failure(Model):
    candidates: list[AssetReference] = Field(default_factory=list)
    error: str
    chain: str | None = None
    provider: str | None = None
    hint: str
    warnings: list[str] = Field(default_factory=list)


class ContractInfo(Model):
    chain: str
    address: str
    verified: bool
    name: str | None
    compiler: str | None
    functions: list[str]
    creator: str | None
    creation_tx: str | None
    provenance: Provenance
    warnings: list[str] = Field(default_factory=list)


class TokenInfo(Model):
    quotes: list[Quote] = Field(default_factory=list)
    asset: Asset
    supply: Amount | None
    holder_count: int | None = None
    creator: str | None = None
    provenance: Provenance
    warnings: list[str] = Field(default_factory=list)


class TokenHolder(Model):
    chain: str
    address: str
    rank: int
    asset: Asset
    amount: Amount
    provenance: Provenance


class ChainStatus(Model):
    chain: str
    block: int
    time: datetime
    gas_price: Amount | None
    provenance: Provenance
    warnings: list[str] = Field(default_factory=list)


class ExplorerLeg(Model):
    """A UTXO leg or a provider-reported balance change, never an inferred trade."""

    address: str | None
    asset: Asset
    amount: Amount | None
    raw_amount: StrictStr | None = None
    direction: Literal["input", "output", "sent", "received"]
    coinbase: bool = False


class ExplorerTransaction(Model):
    chain: str
    tx_hash: str
    block: int | None
    time: datetime | None
    status: Literal["success", "failed", "pending", "unknown"]
    sender: str | None = None
    recipient: str | None = None
    value: Amount | None = None
    fee: Amount | None = None
    legs: list[ExplorerLeg] = Field(default_factory=list)
    provenance: Provenance


class ExplorerBlock(Model):
    chain: str
    height: int
    hash: str | None
    time: datetime | None
    transaction_count: int | None
    provenance: Provenance


class ExplorerReport(Model):
    """Normalized Blockchain.com results; independent of saved-wallet aggregation."""

    chain: str
    address: str | None = None
    balances: list[Balance] = Field(default_factory=list)
    transactions: list[ExplorerTransaction] = Field(default_factory=list)
    blocks: list[ExplorerBlock] = Field(default_factory=list)
    series: list[MetricSeries] = Field(default_factory=list)
    statistics: dict[str, DecimalString] = Field(default_factory=dict)
    next_cursor: str | None = None
    warnings: list[str] = Field(default_factory=list)
    provenance: list[Provenance] = Field(default_factory=list)


class TransactionInfo(Model):
    details: dict[str, JsonValue] = Field(default_factory=dict)
    chain: str
    tx_hash: str
    status: Literal["success", "failed", "pending"]
    block: int | None
    time: datetime | None
    sender: str
    recipient: str | None
    fee: Amount | None
    movements: list[Activity]
    method: str | None
    summary: str | None = None
    provenance: Provenance
    warnings: list[str] = Field(default_factory=list)


class HLPosition(Model):
    coin: str = Field(description="Untrusted, display only")
    size: DecimalString
    entry_price: DecimalString | None
    position_value: DecimalString
    unrealized_pnl: DecimalString
    margin_used: DecimalString
    liquidation_price: DecimalString | None
    leverage: int | None
    leverage_type: str | None
    provenance: Provenance


class HLAccount(Model):
    wallet: str
    wallet_label: str | None
    abstraction: str
    account_value: DecimalString
    margin_used: DecimalString
    withdrawable: DecimalString
    positions: list[HLPosition]
    balances: list[Balance]
    provenance: Provenance
    warnings: list[str] = Field(default_factory=list)


class HLOrder(Model):
    wallet: str
    wallet_label: str | None
    order_id: str
    coin: str = Field(description="Untrusted, display only")
    side: Literal["buy", "sell"]
    size: DecimalString
    original_size: DecimalString | None
    limit_price: DecimalString
    trigger_price: DecimalString | None
    order_type: str
    reduce_only: bool
    is_trigger: bool
    time: datetime
    provenance: Provenance


class HLBookLevel(Model):
    price: DecimalString
    size: DecimalString
    orders: int


class HLMarket(Model):
    coin: str = Field(description="Untrusted, display only")
    mark_price: DecimalString
    oracle_price: DecimalString | None
    funding_rate: DecimalString
    open_interest: DecimalString
    volume_24h: DecimalString
    bids: list[HLBookLevel]
    asks: list[HLBookLevel]
    funding_history: list[MetricPoint]
    as_of: datetime
    provenance: Provenance
    warnings: list[str] = Field(default_factory=list)


class HLL1Transaction(Model):
    wallet: str
    wallet_label: str | None
    user: str
    tx_hash: str
    time: datetime
    block: int
    action_type: str
    status: Literal["success", "failed", "unknown"]
    error: str | None
    provenance: Provenance


class RawQueryResult(Model):
    credits_used: int = 0
    credit_budget_used: int | None = None
    chain: str
    operation: str
    data: JsonValue = Field(
        description="Untrusted provider data, display only; bounded and sanitized"
    )
    provenance: Provenance
    original_bytes: int = Field(
        description="UTF-8 serialized data size before display sanitization"
    )
    truncated: bool
    warnings: list[str] = Field(default_factory=list)
