# M4b implementation and verification

> Historical milestone evidence: XRPL support was removed on 2026-12-08. See README for current capabilities.

Implemented after M5 at the user's “keep going” instruction. M6 has not started.
Public checks ran on 2026-12-06 local time / 2026-12-07 UTC. Keys will be added at the end,
as requested. No new HTTP mocks, simulated successful provider responses, real keys or
private keys were introduced.

## What was built

- `providers/defillama.py`: free/pro fixed-host routing, exact JSON numbers, cache policies,
  402/429 handling, bounded historical batches/charts and header authentication.
- `providers/coinmarketcap.py`: keyed/documented-keyless routes, persistent atomic monthly
  credit reservations, response credit reconciliation, unknown-charge retention and
  zero-credit usage synchronization before charged keyed calls.
- `providers/market_contracts.py`, `defillama_specs.json`, `cmc_specs.json`: frozen official
  contracts (111 DefiLlama templates, 60 CMC read routes). Most-specific templates win.
  Unknown paths, query/body fields, generic metrics, credentials and arbitrary verbs fail
  before HTTP. Only documented read POSTs are allowed. No runtime schema download.
- `normalize/defillama.py`, `normalize/coinmarketcap.py`: numeric strings, TVL/price series,
  rankings, metadata and explicit contract references. No raw JSON in the main tools.
- `services/analytics.py`, `defi.py`, `market.py`, `pricing.py`: normalized reports, local
  immutable pagination, all 21 DeFi/price tools and 16 CMC tools, plus provider usage status.
- Existing `models.py`, `chains.py`, `store.py`, `http.py`, `safety.py`, `services/raw.py`,
  `services/cross_chain.py` and thin `server.py` updated. The server registers 59 tools.
- README, environment example, real public response excerpts, capture/schema-freeze scripts,
  local adversarial/control tests and opt-in live MCP tests added.

## Actual evidence

`tests/fixtures/defillama` contains actual response captures with UTC provenance. Large
lists/histories are explicitly marked excerpts. They are used for offline normalization,
never as HTTP transport simulations. Capture and trim scripts live in `scripts/`.

Real public provider requests succeeded for:

- protocol lists, Aave protocol details and current TVL;
- chain list, global and Base historical TVL;
- current and historical prices, historical batch, chart, percentage change and first price;
- closest Ethereum block;
- stablecoin list, all/Ethereum charts, USDT details, chain distribution and price history;
- Base DEX overview and Uniswap summary;
- options overview and Derive summary;
- global open interest;
- Ethereum fee overview, Aave fees and Aave revenue history.

A separate actual price request verified all configured native IDs and contract-price
namespaces using public token contracts: Ethereum, Base, Arbitrum, BSC, Polygon, Avalanche,
OP, Solana, TRON and NEAR. Native XRP and USDC IDs were verified too. XRPL issued tokens
and HyperCore tokens have no inferred contract namespace. Hyperliquid's TVL name describes
Hyperliquid L1/HyperEVM analytics, not HyperCore margin equity.

Live MCP checks covered all ten public DeFi/price tools, saved cursor continuation, raw
DefiLlama access, actual Avalanche balance valuation, and a historical ETH valuation vector
using the actual batch API. The chain-name test fetches `/v2/chains` once and asserts all
12 configured analytics names exist. It deliberately compares analytics names, not token
price namespaces.

## Spec corrections followed

Official sources:

- [DefiLlama free index](https://api-docs.defillama.com/llms-free.txt)
- [DefiLlama Pro index](https://api-docs.defillama.com/llms-pro.txt)
- [CMC official OpenAPI schema](https://coinmarketcap.com/api/documentation/pro-api-reference/3.0.3/schema.json)
- [CMC API reference](https://coinmarketcap.com/api/documentation/pro-api-reference)

1. TVL chain names and price namespaces are different. Keep `defillama_name` separate from
   `defillama_key`: e.g. Avalanche/avax, BSC/bsc, OP Mainnet/optimism, Near/near and XRPL.
   `/v2/chains` uses `gasTokenGeckoId` for the gas asset; its CMC ID may describe ARB/OP
   rather than the L2's ETH gas token. CMC IDs are not copied from those fields.
2. Parent protocols such as Aave may be absent as standalone `/protocols` rows. Exact
   `parent#...` identities in real child rows resolve the parent slug without choosing a child.
3. Price chart docs list `start` and `end`, but real requests with both return HTTP 400:
   “use either start or end parameter, not both”. Use start + span + period and trim locally.
4. Overview exclusion flags are mandatory where documented; some summary endpoints accept
   only `dataType`, so overview-only flags are not sent to summaries.
5. Allowed fee types are dailyFees, dailyRevenue, dailySupplySideRevenue,
   dailyHoldersRevenue and dailyProtocolRevenue. Free yields are deprecated and unused.
6. Current CMC paths include `/v2/simple/price`, `/v5/cryptocurrency/ohlcv/historical` and
   `/v1/altcoin-season-index/{latest|historical}`. Both CMC100 and CMC20 appear in the schema.
7. Some CMC reads are POST, including single-wallet holder detail and batch token prices.
   Allow only their frozen documented body schemas. This does not authorize write endpoints.
8. CMC v1 platform IDs and v4 network IDs are distinct discovery flows. They are never
   assumed equal or filled with guessed numbers. v4 network discovery is marked deprecated
   in the current schema; its actual plan/access verification remains pending.
9. CMC holder detail is a single-wallet endpoint, not a top-holder list. The tool returns
   count and optional wallet details. `dex_pairs` requires `is_pair=true` for a pair address.
10. CMC history uses one time boundary plus count (at most 200). Main tools trim the range
    locally and warn about plan/depth/count limits. Both time boundaries are rejected by the
    low-level client because upstream count semantics differ by endpoint.
11. `convert_price` uses `from_asset` because `from` is a Python keyword.

## Valuation and credit limits

DefiLlama is primary. Unknown identities/prices remain null with warnings. Canonical HyperCore USDC is mapped by its real spotMeta token ID (and explicit
normalized USDC ledger/funding denomination), never by its display symbol. No automatic
symbol guess, $1 stablecoin assumption, HYPE-to-USDC substitution or derived-equity price.
Current balance quotes older than an hour are rejected. Historical activity uses one
DefiLlama batch per page and rejects quotes farther than an hour from the event. Amount ×
price and totals use Decimal; confidence is the optional non-monetary numeric field.

Balance totals accumulate emitted pages as `query_so_far`. They are explicitly incomplete
while cursors remain, an asset is unpriced, or source warnings remain. A priced-subset zero
is not a claim that the whole portfolio is worthless. Queries are not atomic chain snapshots.

CMC reserves before HTTP, reconciles observed credit counts and keeps indeterminate charges
reserved. Cache hits and replayed continuation pages do not incur credits. Reservations
are atomic across SQLite connections and scoped to a one-way API-key fingerprint/month.
The stop threshold is floor(90% × configured monthly cap). Keyed charged reads establish
remote current-month usage first, refreshing at least once per minute. Calls made elsewhere
between refreshes cannot be predicted; a dedicated key is recommended. No monthly budget
claim substitutes for actual keyed verification.

## Validation and remaining work

Commands:

```sh
uv run ruff check .
uv run ruff format --check .
uv run mypy --strict src/
uv run pytest
RUN_LIVE_M4B=1 uv run pytest -m m4b tests/smoke/test_m4b_live.py
```

Public M4b live run: **3 passed, 2 skipped**. The skips are keyed CMC and DefiLlama Pro,
not silently skipped public failures. Default tests block network and exclude live tests
and legacy M1 HTTP mock tests. Final offline run: **226 passed, 55 deselected**. `ruff check .`, `ruff format --check .`,
`mypy --strict src/` (56 source files), locked offline uv sync and offline wheel/sdist build pass.
Both frozen endpoint contract JSON files are present in the wheel.

Pending keys/access:

- CMC keyed success, Basic endpoint matrix, real credit counts/account usage, cache billing,
  ambiguous-symbol candidate behavior against real data, DEX network IDs, historical depth,
  and successful keyed normalization remain unverified. Both official keyless prefixes
  returned HTTP 429; no success was fabricated. Successful CMC payload fixtures wait for keys.
- DefiLlama Pro responses and current keyed schemas/access remain unverified. Missing-key
  refusal for every frozen Pro route and all eleven Pro tools is tested offline.
- Earlier pending Etherscan/Blockscout, optional Solscan, Solana holders/custom RPC and
  authenticated Tronscan checks remain pending. This milestone does not erase them.
- CMC Basic commercial-versus-personal licence wording remains unresolved. No commercial
  use or sale was requested, and no permission is inferred. XRPScan/NearBlocks attribution
  requirements remain documented in README.

M4b code and public verification are complete; full provider verification remains pending
those credentials. M6 has not started.
