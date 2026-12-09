# Ledgora

**On-chain intelligence across wallets, DeFi, and markets.**

Ledgora is a read-only MCP server for on-chain, DeFi and market data.
**M1 and M2 implement wallet memory, eight EVM tools across seven chains, and seven
keyless Hyperliquid tools.** M3 adds Solana RPC support; final holder verification waits
for a suitable RPC URL. M4 adds TRON and NEAR; authenticated TRON verification waits for keys.
M5 adds raw-query and safety/cache hardening. M4b adds DeFi/market tools and optional USD pricing.
M6 adds authenticated remote HTTP, isolated user state, fiat preferences and optional bounded
CMC WebSocket quotes. CMC and DefiLlama Pro live verification awaits keys; optional Solscan remains pending. There are no signing, trading, broadcasting, private-key
or seed-phrase features. Provider access is restricted to fixed read operations.

The MCP initialization handshake supplies operating guidance for evidence, precision,
provider selection, pagination and partial coverage. Tools have human-readable titles,
explicit mutation annotations and the Ledgora application version. These instructions guide
clients; they do not override the client's own permissions or safety controls.

BscScan is supported through **BNB Smart Chain**, canonical key `bnb`, with aliases `bsc`
and `bscscan`. It uses the same `ETHERSCAN_API_KEY` via Etherscan V2 `chainid=56`; no separate
legacy BscScan key is required. BNB access still depends on the Etherscan plan.
[Official BscScan API](https://bscscan.com/api)

## Blockchain.com Explorer

Five dedicated tools use the [official Explorer API](https://www.blockchain.com/explorer/docs):

- `blockchain_address(chain, address, include_tokens=false)` — native balances, optional ETH/SOL tokens.
- `blockchain_transactions(chain, address, limit=10, cursor=null)` — paginated address history.
- `blockchain_transaction(chain, tx_hash)` — transaction summary and BTC/BCH UTXOs or SOL net changes.
- `blockchain_blocks(chain, height=null, include_transactions=false, limit=10, cursor=null)` — latest blocks, a block, or paginated block transactions.
- `blockchain_chart(metric, timespan="30d")` — Bitcoin network metrics and mining pools.

Networks are `btc`, `bch`, `eth`, `sol` (also their full names). BTC/BCH are available through
these dedicated tools; they are **not included in saved-wallet or all-chain aggregation**.
Existing Etherscan/Blockscout, Tronscan, Solana RPC and other providers remain: Blockchain.com
has no documented replacement for BSC, TRON, NEAR or Hyperliquid, or Ethereum source/ABI/log/holder
features. Core tool routing is unchanged. Dedicated explorer snapshots do not perform USD valuation.

Set `BLOCKCHAIN_API_KEY` in private `.env`; it is sent as `X-Explorer-Auth-Key`. The configured
`BLOCKCHAIN_API_URL` is restricted to the official gateway. Keyless access is also documented;
actual endpoint access depends on provider policy. Local throttling is a conservative 1 request/s,
not a claim about the provider's quota. All broadcast routes are excluded, and no x402 payments run.

Live verification succeeded for BTC balances, BTC transaction details and ETH addresses.
Sampled BCH/SOL addresses, latest BTC blocks and charts returned HTTP 403; these return structured
access errors rather than empty data. Do not assume all endpoints are enabled by this key.
BTC/BCH confirmed balances and pending net deltas are separate; UTXO legs do not establish
ownership, change addresses or sender fee shares. History uses provider pagination; moving pages
can overlap as new transactions arrive. Detailed validation scope: [Explorer verification](docs/Blockchain-verification.md).

## Setup

Install Python 3.11+ and `uv`, then run from this folder:

```sh
uv sync --locked
cp .env.example .env
uv run --env-file .env ledgora-mcp
```

The command starts an MCP stdio server and waits for a client; logs go to stderr.
Wallet memory needs no keys. Avalanche has keyless data access; other EVM routes need keys. Put them only in environment variables or your ignored
`.env` file. The CLI automatically loads `.env` from its working directory for both stdio
and HTTP; existing process environment values take precedence. Use
`ledgora-mcp --env-file /ABS/PATH/Ledgora/.env` to select another file. The existing
`uv --env-file` form is also supported, including for live-test/capture scripts.
Never add private keys or seed phrases. State defaults to
`~/.ledgora/state.db`; override it with `LEDGORA_DB`.

All provider credentials and API endpoint settings are listed in `.env.example`; keep real
credentials only in the ignored private `.env`, never in the example. The private file should
have mode 0600. Configured API URLs must match documented allowlisted endpoints; the existing
Solana RPC URL remains configurable for your RPC provider. Solscan's URL/key entries do not
imply that its pending integration is implemented. DefiLlama's free APIs require no key;
`DEFILLAMA_API_KEY` is only for Pro. Public explorer links and trusted endpoint defaults remain
in the code; API credentials are never hardcoded.

The package is `ledgora_mcp`; the executable is `ledgora-mcp`. A locked Python 3.11
environment was used for verification. Dependency installation needs internet access;
the default tests are offline. Data tools make live read requests only when invoked.

## Claude Desktop

Merge this entry into your Claude Desktop MCP configuration, replacing the absolute path:

```json
{
  "mcpServers": {
    "ledgora": {
      "command": "uv",
      "args": [
        "--directory", "/ABS/PATH/Ledgora", "run", "--locked",
        "--env-file", "/ABS/PATH/Ledgora/.env", "ledgora-mcp"
      ]
    }
  }
}
```

On macOS the configuration file is
`~/Library/Application Support/Claude/claude_desktop_config.json`. Restart Claude Desktop
and check that Ledgora exposes 67 tools. If Desktop cannot locate `uv`, use its absolute
executable path. After `uv sync`, a configuration that needs no `uv` at runtime is:

```json
{
  "mcpServers": {
    "ledgora": {
      "command": "/ABS/PATH/Ledgora/.venv/bin/ledgora-mcp",
      "args": []
    }
  }
}
```

For the direct executable, set desired variables in the entry's `env` object; `.env` is
not loaded automatically. This project does not edit client configuration for you.

## Claude Code

After creating `.env`:

```sh
claude mcp add ledgora -- uv --directory /ABS/PATH/Ledgora run --locked --env-file /ABS/PATH/Ledgora/.env ledgora-mcp
```

Alternatively, use the installed executable without `uv`:

```sh
claude mcp add ledgora -- /ABS/PATH/Ledgora/.venv/bin/ledgora-mcp
```

## Wallet tools

| Tool | Behavior |
|---|---|
| `save_wallet(label, address, chains="auto")` | Upsert a private local wallet by label |
| `list_wallets(limit=25, cursor=null)` | Page through saved wallets |
| `remove_wallet(label)` | Delete a local wallet record; retain independent counterparty labels |
| `label_address(chain, address, label, category=null)` | Upsert a private chain-specific counterparty label |
| `list_supported_chains(limit=25, cursor=null)` | Page through 12 chains and configuration caveats |

`auto` saves EVM-style addresses across all seven EVM chains plus Hyperliquid; other
addresses use their detected family. Explicit chain lists accept the aliases in AGENTS.md,
case-insensitively. Labels are case-sensitive, trimmed, and limited to 128 printable
characters; `all` and `auto` are reserved. Saving an existing label replaces that record.
EVM addresses are stored lowercase and have a checksummed display address. Local wallet
mutations correctly advertise `readOnlyHint=false`; reads advertise `true`. No tool writes
to a blockchain. List limits are 1–200. Local pagination uses offsets; changing the list
between page requests may shift results.

## M1 EVM tools

| Tool | Behavior |
|---|---|
| `get_balances(wallet, chains?, limit=25, cursor?, tokens?, value=false)` | Native assets and fungible portfolio, or known/explicit token balances |
| `get_activity(wallet, chains?, start?, end?, types?, asset?, limit=25, cursor?, value=false)` | Merge native, internal and ERC-20 history; include NFTs when transfer/mint/burn types are explicitly requested |
| `get_transaction(chain, tx_hash)` | Receipt status, fee, ABI method and decoded standard asset movements |
| `explain_transaction(chain, tx_hash)` | Same normalized data with a deterministic factual explanation |
| `get_contract(chain, address)` | Verification, compiler, ABI function names and creator |
| `get_token_info(chain, token)` | Exact supply, decimals, untrusted name/symbol, creator and free holder count where supported |
| `get_token_holders(chain, token, limit=25, cursor?)` | Free Blockscout holders, otherwise a structured unavailable result |
| `get_chain_status(chain)` | Latest block/time and gas price where available |

Wallet arguments accept a saved label, raw address or `"all"`. Time ranges accept
UTC/offset ISO 8601 or relative durations such as `"7d"` (activity defaults to seven days).
Token identity is its contract address; symbols are never used to guess a balance or asset.
Set `asset="native"` or a contract address to filter activity. For explicit balance tokens,
pass a list of contracts such as `tokens=["0x…"]`.

List tools return `Page` with `items`, `warnings` and `next_cursor`; always follow the cursor
until null. Lists return at most 200 items (default 25). Activity performs bounded lookahead
and may return an empty page with a cursor while completing a dense block. Cursors persist
privately in SQLite, expire after 24 hours, and require the same arguments including limit.
Provider failures and incomplete coverage appear in warnings; individual read failures use
`error`, `chain`, `provider`, `hint` and `warnings`. Cross-chain reads never silently discard
unavailable chains. Requests for not-yet-implemented chain families return explicit warnings
or structured failures.

Fees occur once in separate fee activities. `Activity.fee` stays null; a transaction's
summary `fee` refers to the same fee and must not be added again. Failed transactions exclude
reverted movements and still show paid fees. Missing L2 data fees are marked partial. Token
names, symbols and labels are untrusted display text; explanations quote them. Swap labels
are a heuristic based on incoming/outgoing fungible transfers.

USD valuation is available with `value=true`; unpriced assets remain null with warnings.
Totals accumulate across cursor pages and state whether coverage is complete.
Balances carry individual fetch times, rather than claiming an atomic same-block snapshot.
Standard receipt Transfer/TransferSingle/TransferBatch events are decoded; custom/rebasing
asset behavior is not inferred. Missing decimals or internal traces produce explicit warnings.

## M2 Hyperliquid tools

| Tool | Behavior |
|---|---|
| `hl_account(wallet, limit=25, cursor?)` | Account-mode-aware balances, default-DEX positions, margin and withdrawable amount |
| `hl_fills(wallet, start?, end?, limit=25, cursor?)` | Perpetual/spot fills and separate fee or rebate records |
| `hl_funding_payments(wallet, start, end?, limit=25, cursor?)` | Funding payments with exact amounts and direction |
| `hl_ledger(wallet, start, end?, limit=25, cursor?)` | Deposits, withdrawals and other account ledger events |
| `hl_open_orders(wallet, limit=25, cursor?)` | Read the open-order snapshot without changing orders |
| `hl_market(coin)` | Perp market context, last-day funding history and five book levels per side |
| `hl_l1_transactions(wallet, limit=25, cursor?)` | Recent normalized Explorer transaction headers |

No Hyperliquid key is required. `save_wallet(..., chains="auto")` already includes
Hyperliquid for EVM-style addresses. `get_balances` and `get_activity` now include those
HyperCore accounts alongside supported EVM chains; use `chains=["hyperliquid"]` to focus
a query. `get_transaction` and `explain_transaction` also accept `chain="hyperliquid"`.
Wallet arguments support a label, raw address or `"all"`.

Fill amounts are **quote notionals**; the base size, price, market and quote identity are
retained in details. Fees and rebates are separate rows. Account equity is kept separate
from spot token holdings and is not added again in unified/portfolio-margin mode. Account
positions cover the default perp DEX, with an explicit warning about builder-DEX coverage.
Spot holdings use token IDs from metadata. Derived equity stays unpriced; explicit token identities are required for valuation. No symbol-based asset guessing
is added in M2.

Only the latest 10,000 fills are accessible. Time-window paging is conservative about
provider caps and may return an empty page with `next_cursor`. Always continue until the
cursor is null. The upstream endpoints have fixed response limits, so a small tool page
can require buffering a larger real API response locally. History buffers are stored once
in the private SQLite cache; cursors reference that snapshot. Recent Explorer records do
not establish full L1 history. Info and Explorer share one weighted 1,200/minute budget.

See [M2 live verification and limits](docs/M2-verification.md). No M2 API response is mocked.

## M3 Solana RPC

Existing core tools now accept `chain="solana"` or `chains=["sol"]`: balances, activity,
transaction inspection/explanation, token info, holders and chain status. No new tool
registration is needed. Both SPL Token and Token-2022 holdings are queried; base58 case
is preserved. Amounts use exact integers/strings, and names/symbols are not guessed.

Set `SOLANA_RPC_URL` to your mainnet provider URL, and optionally `SOLANA_RPC_RPS` (default
2 requests/second). The default public endpoint works for the tested core reads but
repeatedly throttled `getTokenLargestAccounts`; holder success remains unverified until a
suitable URL is supplied. Keep RPC URLs containing keys in your local environment or
`.env`. Optional Solscan work waits for `SOLSCAN_API_KEY`; the implemented path is RPC.

Activity reports net balance changes and separate fee rows, including failed transaction
fees. SOL changes can include rent. Scanning includes current token accounts, with explicit
warnings for closed historical accounts and provider retention. Continue empty pages when
`next_cursor` is present. Holders are the largest 20 token accounts, not aggregated owners.
USD valuation uses M4b pricing when an exact token identity is supported. See [M3 verification and pending work](docs/M3-verification.md).

Run real core checks with a public account you choose:

```sh
RUN_LIVE_SOLANA=1 SMOKE_ADDRESSES='{"solana":"PUBLIC_ACCOUNT"}' uv run --env-file .env pytest -m 'live and solana' tests/smoke/test_solana_live.py, smoke/test_m4_live.py, smoke/test_m5_live.py
```

After configuring an RPC that permits holder reads, also set `RUN_SOLANA_HOLDERS=1`.
Record actual responses with:

```sh
uv run --env-file .env python scripts/record_solana_fixtures.py --account PUBLIC_ACCOUNT
```

No M3 HTTP response is mocked.

## M4 TRON and NEAR

Core tools now support `tron` and `near`: balances, activity, transaction inspection,
token metadata, supported holder lists and status. The existing client registration
continues to work. Restart the server/client to load the new implementation.

TRON account/native/token balances and sender fee history require `TRONSCAN_API_KEY`, available through Tronscan's
account/key setup. You can add keys at the end; missing authenticated reads return a clear
error/warning without calling the endpoint. Public transfer/transaction reads have no
guaranteed keyless rate. Keyed TRON live validation remains pending.

NEAR uses NearBlocks **v3 only**, with optional `NEARBLOCKS_API_KEY`, a conservative six
requests/minute and caching. **Powered by Nearblocks.io APIs.** Receipt deposits/refunds
are gross flows; FT events and fees remain separate. Holdings include storage reserve and
exclude staked NEAR. Token supply is omitted with a warning while conflicting provider
units/freshness are unresolved. Current balances/holders keep their raw integer units.

Continue pages while `next_cursor` is present, even after an empty page. TRON history has a
10,000-result window per source. The optional FastNEAR fallback remains unverified. USD valuation is available for supported exact identities.

Real tests (supply public accounts/token IDs you choose):

```sh
RUN_LIVE_M4=1 SMOKE_ADDRESSES='{"near":"PUBLIC_NEAR_ACCOUNT","tron":"PUBLIC_TRON_ACCOUNT"}' M4_SMOKE_TOKENS='{"near":"wrap.near","tron":"PUBLIC_TOKEN_CONTRACT"}' uv run --env-file .env pytest -m 'live and m4' tests/smoke/test_m4_live.py
```

Record real fixtures with:

```sh
uv run --env-file .env python scripts/record_m4_fixtures.py near --account PUBLIC_ACCOUNT --token PUBLIC_TOKEN
```

Replace `near` with `tron` as appropriate.
See [M4 verification, corrections and pending access](docs/M4-verification.md).

## M5 hardening and raw queries

`raw_query(chain, operation, params)` reads one strict allowlisted operation and returns
sanitized provider data with provenance. It cannot override hosts, methods, credentials or
request bodies. Data is **untrusted, display only**. The complete result is capped at
50 KiB using valid JSON/UTF-8 previews. Examples:

```json
{"chain":"solana","operation":"getSlot","params":{}}
{"chain":"hyperliquid","operation":"info/l2Book","params":{"coin":"BTC"}}
{"chain":"avalanche","operation":"account/balance","params":{"address":"PUBLIC_EVM_ADDRESS"}}
```

The exact allowlist is in [safety.py](src/ledgora_mcp/safety.py); operation conventions and
limits are in [M5 verification](docs/M5-verification.md). DefiLlama/CMC raw paths use frozen official endpoint contracts and share the same plan checks
and persistent CMC credit budget as the main tools. Only documented read POSTs are accepted,
such as CMC single-wallet holder details; arbitrary verbs and bodies remain forbidden.

Activity rows retain exact amounts and gain `details.spam_flags` for zero token transfers,
saved-address lookalikes and explicitly unverified EVM contracts. Rows are flagged, never
deleted. Unknown verification remains unknown; up to four uncached contracts are checked
per call. Verified source does not prove a token is safe. Display text is bounded, logging
redacts secrets from messages/tracebacks, and expired cache entries are cleaned without
removing active cursors or wallet memory. Pending/newly indexed transactions avoid long
history TTLs. `NEARBLOCKS_RPS` defaults to 0.1; tune it only to your actual provider plan.


## DeFi, market context and USD pricing (M4b)

Ledgora exposes 67 tools. Analytics return normalized `DataReport` records containing
ranked numeric rows, quotes, metric series, metadata references and provenance. Monetary
values are decimal strings. Names/descriptions are untrusted display text.

| Access | Tools |
|---|---|
| DefiLlama free | `defi_protocols`, `defi_protocol`, `defi_chains`, `defi_chain_tvl`, `defi_volumes`, `defi_fees`, `stablecoins` |
| DefiLlama prices | `token_price`, `token_price_chart`, `block_at_time` |
| DefiLlama Pro key | `defi_yields`, `defi_borrow_rates`, `lst_rates`, `perp_funding_rates`, `token_unlocks`, `protocol_treasury`, `defi_hacks`, `defi_raises`, `etf_flows`, `rwa_overview`, `defi_metric` |
| CMC assets/market | `market_quote`, `market_asset_info`, `market_listings`, `market_new_listings`, `market_categories`, `market_trending`, `market_history`, `market_global`, `market_sentiment`, `market_index` |
| CMC venues/DEX | `exchange_info`, `derivatives_liquidations`, `dex_token`, `dex_pairs`, `dex_token_holders`, `convert_price` |
| Provider usage | `get_provider_status` |

Examples:

```json
{"chain":"base","limit":10}
```

Pass this to `defi_protocols` for Base TVL rankings. `defi_protocol(protocol="aave", start="30d")`
includes trimmed history and chain/top-token breakdowns. `defi_fees(protocol="aave",
start="7d", data_type="dailyRevenue")` selects revenue explicitly.

`token_price(tokens=[{"chain":"ethereum","address":"native"}])` reads the native ETH
quote; use a token contract/mint instead of `native` for fungibles. An explicit
`coingecko:ethereum` is also accepted. Symbols require CMC identity resolution and may
return candidates or require an explicit chain/contract. `token_price_chart` defaults to
30 daily points and caps a series at 2,000 points. `block_at_time` supports EVM chains.
TVL chain names differ from contract-price namespaces: Avalanche/`avax`, BSC/`bsc`,
OP Mainnet/`optimism`. Hyperliquid L1 TVL analytics include HyperEVM; they do not describe
HyperCore margin balances.

`get_balances(..., value=true)` returns per-item prices and USD totals by chain plus a
combined total. `totals.scope="query_so_far"` accumulates the emitted pages of that query;
follow every cursor. `complete=false` identifies pagination, missing prices or source
warnings. A total of zero with unpriced items is a priced-subset total, not a zero-value
portfolio. Balances use current prices (quotes older than one hour are rejected).
`get_activity(..., value=true)` batches historical DefiLlama price requests per output
page, using row timestamps and at most a one-hour quote distance. Valuations include
source, quote time and confidence when returned. Canonical HyperCore USDC and explicitly identified USDC flows use the actual USDC quote.
Derived HyperCore equity, unsupported
assets and unavailable prices remain null; symbols and stablecoin pegs never invent prices.

`LEDGORA_PRICING=defillama` is the default; `cmc` selects CMC and `off` disables enrichment.
CMC fallback requires exact chain/contract metadata or a resolved native identity.
`get_token_info` adds DefiLlama quotes and, when a CMC key exists, CMC market context and
holder counts where the plan supports them. CMC is used for market context rather than
cross-checking every successful DefiLlama valuation.

Set `DEFILLAMA_API_KEY` for Pro. All DefiLlama traffic then uses Pro routing with header
authentication. Without it Pro tools return `unsupported_on_current_plan` before making
requests. Deprecated free yield APIs are not used. Free traffic uses a conservative
one request per second; this is a local limit, not a published provider guarantee.

CMC uses `CMC_API_KEY` when present. Without one, only endpoints marked keyless in the
official schema are eligible. Both `/public-api` and `/trial-pro-api` returned HTTP 429
in this environment; `CMC_KEYLESS_BASE` selects the official prefix. Keyless success and
Basic/paid plan coverage remain unverified. No successful CMC responses were simulated.

CMC requests permit one conversion currency, at most 20 asset IDs and 200 upstream
rows/points. SQLite atomically reserves a conservative credit estimate before each HTTP
attempt and reconciles `status.credit_count`; cache hits cost zero. Unknown charges retain
the reservation. Charged keyed reads first establish the current monthly usage using
zero-credit `/v1/key/info`, refreshing at least once per minute. The server stops before
local usage/reservations exceed 90% of `CMC_MONTHLY_CREDIT_CAP`. Usage outside this server
between refreshes cannot be predicted; use a dedicated key. `get_provider_status` reports
local usage/reservations, the threshold and keyed account usage without exposing keys.
Snapshots retain exact provenance and continuation pages do not repeat paid requests.
Upstream list snapshots are capped at 200 and are explicitly labelled incomplete when appropriate.

`convert_price` uses `from_asset` for the source identifier. `dex_pairs(..., is_pair=true)`
reads a specific pair contract; otherwise the address is a token. CMC v1 platform IDs and
v4 network IDs are discovered separately. `dex_token_holders` returns a count and optional
single-wallet details; CMC's documented detail endpoint is not a top-holder list.

Validation, endpoint corrections, real response evidence and pending keys:
[M4b verification](docs/M4b-verification.md). M6 transport and optional display/stream features are implemented; see the remote setup below.

## Remote MCP setup (M6)

The default command still uses stdio for Claude Desktop/Code. Add `--http` to serve
Streamable HTTP at `/mcp`. There is no anonymous mode; missing credentials return 401.
`/healthz` is a public liveness endpoint and does not probe providers.

### Per-user bearer keys (Claude Code and header-capable clients)

Create a separate **Ledgora client token**, not an explorer/CMC API key:

```sh
uv run python scripts/create_client_key.py alice --output ~/.ledgora/clients/alice.token
```

This creates a private 0600 token file and prints only a JSON map of the user ID to its
SHA-256 digest. Set `LEDGORA_HTTP_API_KEYS` in the server's private `.env` to that map.
The server stores only digests in its configuration. Merge additional users into the map;
each user may have up to four distinct digests for rotation. Retain the same user ID to
preserve their data. Removing a digest and restarting revokes that token.

For a local check, keep these settings:

```dotenv
LEDGORA_HTTP_HOST=127.0.0.1
LEDGORA_HTTP_PORT=8000
LEDGORA_HTTP_PUBLIC_URL=http://127.0.0.1:8000
LEDGORA_HTTP_ALLOWED_ORIGINS=http://127.0.0.1:8000
```

Then run:

```sh
uv run --env-file .env ledgora-mcp --http
```

Register a local HTTP server with Claude Code, using its environment expansion so the
client credential is kept outside `.mcp.json`:

```json
{
  "mcpServers": {
    "ledgora": {
      "type": "http",
      "url": "http://127.0.0.1:8000/mcp",
      "headers": {"Authorization": "Bearer ${LEDGORA_CLIENT_TOKEN}"}
    }
  }
}
```

Load `LEDGORA_CLIENT_TOKEN` privately from the generated file into the client's environment.
This is separate from provider keys, which stay on the server. Continue using the existing
stdio configuration for Claude Desktop if no remote connector is required.

### Hosted HTTPS and ChatGPT

Host the process behind an HTTPS reverse proxy that preserves the public Host header.
Set `LEDGORA_HTTP_PUBLIC_URL=https://YOUR_DOMAIN` and the exact allowed origins; keep the
upstream listener on loopback/private networking. A minimal Caddy routing example is:

```caddyfile
YOUR_DOMAIN {
    reverse_proxy 127.0.0.1:8000
}
```

The MCP URL is exactly `https://YOUR_DOMAIN/mcp`. Forward `/mcp`, `/healthz` and
`/.well-known/oauth-protected-resource[/mcp]` to the server. Do not strip authentication
headers or rewrite the public Host. The server does not trust forwarded user identities
and does not put tokens in query strings. Proxy TLS/domain configuration is deployment
work; no public endpoint has been deployed by this project.

**ChatGPT currently requires OAuth for authenticated custom MCP connections; it cannot
send an arbitrary custom API key.** [OpenAI authentication docs](https://developers.openai.com/plugins/build/auth)
Use a compatible external OAuth authorization server and configure:

```dotenv
LEDGORA_HTTP_PUBLIC_URL=https://YOUR_DOMAIN
LEDGORA_HTTP_ALLOWED_ORIGINS=https://YOUR_DOMAIN
LEDGORA_OAUTH_ISSUER=https://YOUR_AUTH_ISSUER/
LEDGORA_OAUTH_INTROSPECTION_URL=https://YOUR_AUTH_ISSUER/introspect
LEDGORA_OAUTH_CLIENT_ID=
LEDGORA_OAUTH_CLIENT_SECRET=
LEDGORA_OAUTH_SCOPE=ledgora
```

Fill the client credentials privately. The issuer must support ChatGPT's authorization-code
flow with PKCE and appropriate client registration, and issue tokens for audience/resource
`https://YOUR_DOMAIN/mcp` with the `ledgora` scope. Its authenticated introspection endpoint
must return active status, stable subject, expiry, audience and scope. Ledgora validates
these on every request and publishes RFC 9728 discovery metadata. Preserve the issuer URL's
exact spelling/trailing slash. Configure callbacks/client registration at your OAuth provider
using the current client's documentation. This server supplies the resource side, not a
replacement identity provider or login UI.

In a ChatGPT workspace with custom MCP access, add the HTTPS `/mcp` URL using OAuth and
complete the issuer login. Claude remote connectors can use the same OAuth deployment.
Actual hosted TLS, OAuth login/token renewal and ChatGPT/Claude account connections remain
to be verified with your deployment configuration; local TCP tests alone do not prove them.

### Users, fiat preferences and optional streams

HTTP wallets, counterparty labels, cursors, cached data and preferences are isolated per
verified user. They do not inherit the operator's existing stdio wallet memory. Provider
credentials and monthly credit limits are shared by the server; a user cannot bypass the
budget by using another account. The default process caps active user runtimes at 64 and
concurrent authenticated requests at 16. Configure `LEDGORA_HTTP_MAX_USERS` and
`LEDGORA_HTTP_CONCURRENCY` deliberately; runtimes remain open until process shutdown.
Use a single worker with the shared private SQLite database for this deployment.

`get_preferences()` and `set_preferences(currency="CAD")` work over stdio and HTTP.
USD remains canonical. With valuation enabled and a supported CMC plan/key, balances,
activity and totals gain an optional `display_value` containing the fiat value, exact FX
rate, quote time and provenance. Historical activity uses a daily FX quote. Unsupported
codes/plans/keys produce warnings and retain USD; saving a syntactically valid preference
does not prove that CMC supports that currency. `LEDGORA_PRICING=off` disables valuation
enrichment, including secondary totals. Market quotes/series retain their explicit USD
units; use `convert_price` for separate market conversions.

`market_stream_quote(cmc_ids=[1027], seconds=10, max_updates=20)` collects a finite CMC
WebSocket quote sample. It requires a Startup+ key and `LEDGORA_CMC_WEBSOCKET=1`; it is off
by default. The reader permits at most 20 IDs, 20 seconds and 200 frames/updates, closes the
connection afterward, and shares a provider-key lease across users. It does not trade or
maintain background subscriptions. A conservative 10-credit budget envelope is retained and
marked `credits_estimated=true`; this is not an actual billing report. Paid message formats,
FX and billing remain unverified until keys are provided.

Validation and complete scope: [M6 verification](docs/M6-verification.md).

## Capability matrix

Availability is configuration/provider dependent; the table does not imply all keyed
routes have been live-verified. M4b public DeFi and USD pricing have been live-verified; keyed CMC/Pro checks remain pending.

| Chain/source | Default access | Balances | Activity / transactions | Holders | Main caveat |
|---|---|---|---|---|---|
| Ethereum | Etherscan key; Blockscout fallback | Native + known tokens; full portfolio via Blockscout | Implemented | Blockscout | Keyed verification pending |
| Base | Blockscout key | Native + full portfolio | Implemented | Blockscout | Etherscan fallback needs paid access |
| Arbitrum | Blockscout key | Native + full portfolio | Implemented | Blockscout | Etherscan pool/plan access unverified |
| BNB | Paid Etherscan key | Native + known tokens | Implemented | Unavailable on free tier | No Routescan indexed-history fallback |
| Polygon | Etherscan key; Blockscout fallback | Native + known tokens; full portfolio via Blockscout | Implemented | Blockscout | Keyed verification pending |
| Avalanche | Keyless Routescan | Native + known/observed tokens | Implemented | Unavailable on free tier | Full portfolio enumeration unavailable |
| OP Mainnet | Blockscout key | Native + full portfolio | Implemented | Blockscout | Paid Etherscan fallback |
| Solana | Public/custom RPC | SOL + SPL/Token-2022 | Implemented | Top 20 token accounts | Holder verification/custom RPC and optional Solscan pending |
| TRON | Tronscan; key for accounts/fees | Implemented, key required | Public transfers/transactions; keyed fee history | Indexed endpoint | Authenticated verification pending keys; 10k window |
| HyperCore | Keyless Info / Explorer | Spot + mode-aware default-DEX equity | Seven dedicated tools + core integration | Not a holder source | Fill retention / recent Explorer / HIP-3 limits |
| NEAR | Keyless/optional-key NearBlocks v3 | Liquid NEAR + fungibles | Receipt/FT/fee streams + receipt trees | Indexed endpoint | Small rate budget; supply conflict explicitly warned |
| DefiLlama | Free hosts; optional Pro key | Exact native/contract USD prices | TVL, volumes, fees, stablecoins; Pro tools gated | N/A | Pro verification pending; unknown prices remain null |
| CoinMarketCap | Keyed or documented keyless subset | Market context and exact-identity fallback | Market tools and persistent credit guard | Count / optional one-wallet details | Keyed verification pending; keyless returned 429 |

`raw_query` is available for implemented chain providers within their access limits.
Use `list_supported_chains` for configuration readiness; it makes no health probe.

## EVM capabilities and keys

| Chain | Primary | Fallback | Full fungible portfolio / holders |
|---|---|---|---|
| Ethereum | Etherscan free key | Blockscout free key | Blockscout free key |
| Polygon | Etherscan free key | Blockscout free key | Blockscout free key |
| Arbitrum | Blockscout free key | Etherscan free/community access | Blockscout free key |
| Base | Blockscout free key | Etherscan paid plan | Blockscout free key |
| Optimism | Blockscout free key | Etherscan paid plan | Blockscout free key |
| Avalanche | Routescan keyless | Etherscan paid plan | Explicit/observed tokens; holders unavailable on free routes |
| BNB | Etherscan paid plan | None: Routescan is RPC-only for BNB | Explicit/observed tokens; holders unavailable on free routes |

Get Etherscan keys at [Etherscan API dashboard](https://etherscan.io/apidashboard),
Blockscout free keys at [Blockscout Dev Portal](https://dev.blockscout.com), and optional
Routescan keys at [Routescan](https://routescan.io). Provider variables retain their names
in `.env.example`; application settings use `LEDGORA_`. Example route override:
`LEDGORA_ROUTING='{"1":"blockscout"}'`.

Etherscan/Routescan without Blockscout cannot enumerate a complete fungible portfolio.
They query explicit contracts or contracts observed by previous activity queries and warn
that coverage is partial. No paid full-portfolio or holder endpoint is used.

`list_supported_chains` reports **configuration readiness**, per-feature capability,
`verified=false`, and whether data tools are implemented. It never claims live provider
health or a paid subscription from key presence. A configured fallback or an unverified
paid Etherscan route is degraded. Implemented non-EVM tools retain explicit API/access and
coverage caveats; configuration readiness never substitutes for live verification.

All HTTP clients use a 20-second request timeout, fixed provider hosts, secret-free hashed
cache keys, conservative per-provider throttling, daily process budgets, and at most four
attempts on transient failures. Retry-After is honored. Balances/head reads are cached for
30 seconds; metadata/source for seven days; ABI for 30 days; old bounded history for one
day. Receipt/transaction reads use a conservative 30-second TTL to avoid caching recent
reorgs as final. Successful fallback responses identify their provider and report warnings.


## Verification

```sh
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy --strict src/
uv run --locked pytest
```

The default suite blocks network connections and excludes live and legacy mocked tests.
It covers address validation, exact money, wallet storage, aliases, safety, recorded-response
normalization, MCP discovery and stdio. Real M2 integration is run separately below. Legacy
M1 HTTP simulations are retained for reference and are not run as provider verification.

Opt-in live tests read addresses from the environment:

```sh
RUN_LIVE_EVM=1 SMOKE_ADDRESSES='{"avalanche":"0x0000000000000000000000000000000000000000"}' uv run --env-file .env pytest -m live tests/smoke/test_live.py
```

Run the real Hyperliquid MCP integration test with an account you choose:

```sh
RUN_LIVE_HYPERLIQUID=1 SMOKE_ADDRESSES='{"hyperliquid":"0xYOUR_ACCOUNT"}' uv run pytest -m 'live and hyperliquid' tests/smoke/test_hyperliquid_live.py, smoke/test_solana_live.py, smoke/test_m4_live.py, smoke/test_m5_live.py
```

It exercises all seven tools and the keyless Avalanche/Hyperliquid integration. No API key
is needed for this test. Provide a master/sub-account address, not an API agent wallet.
Existing M1 HTTP simulation tests are marked `mocked` and excluded by default; they are
not counted as live provider verification. Pure offline M2 checks use recorded real API
responses and numeric/validation inputs, with no fake HTTP responses.

No personal wallets are hard-coded into tests. Recorded public responses, official example
payloads and synthetic edge cases are distinguished in [fixture provenance](tests/fixtures/README.md).
Refresh live fixtures explicitly with `uv run scripts/record_evm_fixtures.py`.

## Spec corrections and limits

Official sources confirmed Blockscout's `chain_id` parameter, separate authenticated
JSON-RPC transport, the paginated portfolio replacement, and Routescan's lack of BNB
indexed-history coverage. AGENTS.md records those corrections. See
[M1 verification](docs/M1-verification.md) for source links, pagination-cap uncertainty,
fee semantics and the extent of live verification. Etherscan/Blockscout keyed plan access
has HTTP-mock coverage and was not tested with real account credentials.

NEAR format validation is stricter than the original broad regex. DefiLlama native IDs, token namespaces and distinct TVL chain names
were verified with real responses in M4b; CMC network IDs are discovered rather than guessed. The blanket read-only hint is applied to blockchain
reads; local wallet mutations truthfully advertise their SQLite effects. Actual client
registration is a setup step; this project does not change your Claude configuration.

## Provider licences and attribution

These notes retain the spec's licence requirements. EVM endpoint verification is recorded above;
NearBlocks attribution was checked in M4; CMC licence wording remains unresolved; no commercial-use permission is inferred.
Etherscan free data requires attribution. NearBlocks free data requires attribution: “Powered by Nearblocks.io APIs”.
DefiLlama free hosts are rate limited and some endpoints require Pro. CoinMarketCap Basic
licence wording differs across pages; confirm applicable terms before commercial use.
Provider-specific capabilities, current plan limits and licence terms must be verified
when the corresponding milestone is implemented.

## File list

```text
.env.example, .gitignore, pyproject.toml, uv.lock, README.md
src/ledgora_mcp/
  __init__.py, py.typed
  server.py, config.py, chains.py, models.py, safety.py, store.py, http.py, cache_policy.py
  errors.py, json_types.py, rate_limits.py, blockchain_safety.py, instructions.py
  services/
    __init__.py, wallets.py, chains.py, pagination.py, evm_common.py, chain_status.py
    hyperliquid.py, solana.py, explorers.py, asset_ids.py, cross_chain.py, activity_safety.py, raw.py
    activity.py, balances.py, transactions.py, tokens.py, pricing.py, defi.py, market.py
    blockchain_com.py
  providers/
    __init__.py, rest.py, etherscan_compat.py, solana_rpc.py, solscan.py, tronscan.py
    hyperliquid.py, nearblocks.py, defillama.py, coinmarketcap.py, blockchain_com.py
  normalize/
    __init__.py, exact.py, evm.py, evm_logs.py, solana.py, tron.py, hyperliquid.py, near.py
    defillama.py, coinmarketcap.py, blockchain_com.py
tests/
  conftest.py, test_safety.py, test_models.py, test_routing.py, test_store.py, test_tools.py
  test_normalize_evm.py, test_evm_http.py, test_evm_services.py, test_evm_logs.py, evm_backend.py
  test_normalize_hyperliquid.py, test_hyperliquid_safety.py
  test_normalize_solana.py, test_solana_safety.py, test_normalize_m4.py, test_m4_safety.py, test_m5_hardening.py, test_raw_query.py
  fixtures/README.md, fixtures/{etherscan,routescan,evm,hyperliquid,solana,tron,near}/*.json
  smoke/__init__.py, smoke/test_live.py, smoke/test_hyperliquid_live.py, smoke/test_solana_live.py, smoke/test_m4_live.py, smoke/test_m5_live.py
scripts/record_evm_fixtures.py, scripts/record_hyperliquid_fixtures.py
scripts/record_solana_fixtures.py, scripts/record_m4_fixtures.py, scripts/record_m5_fixtures.py
docs/M1-verification.md, docs/M2-verification.md, docs/M3-verification.md, docs/M4-verification.md, docs/M5-verification.md
```

`AGENTS.md` includes M1/M2 corrections and M3 verification notes. Generated `.venv` and tool caches are ignored.
