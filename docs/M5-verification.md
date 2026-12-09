# M5 hardening and verification

> Historical milestone evidence: XRPL support was removed on 2026-12-08. See README for current capabilities.

M5 adds the read-only raw-query tool, non-destructive activity safety annotations, cache
policies/expiry cleanup and stronger secret handling. The server registers **21 tools**.
M4b has not been implemented; earlier credential-dependent checks remain pending until
keys are added, as requested. This milestone does not claim those providers/plans passed.

## Raw queries

`raw_query(chain, operation, params)` performs one allowlisted read operation using existing
providers, credentials, retries, throttles and cache. Normal routing can retry/fall back
for that same operation; this is not an arbitrary HTTP client or multi-operation batch.
Allowlists and per-operation parameter sets live in `safety.py`; parameter validation lives
in `services/raw.py`. Hosts, methods, API keys, request bodies and provider selection cannot
be overridden. Unsupported casing/operation aliases, write methods, airdrops, signing,
verification submissions, Hyperliquid exchange calls and extra fields fail before HTTP.
EVM `eth_call` executes a read simulation and cannot broadcast or persist state.

Operation names:

| Family | Examples | Parameter convention |
|---|---|---|
| EVM | `account/balance`, `contract/getsourcecode`, `proxy/eth_call`, `logs/getLogs` | Etherscan query names; addresses/hashes validated, max 200 rows/window <= 10,000 |
| Solana | `getSlot`, `getBalance`, `getTransaction` | `address`, `signature`, `slot`, `before`, `program`, `limit` as applicable; fixed finalized/parsed settings |
| HyperCore | `info/l2Book`, `info/userFillsByTime`, `explorer/txDetails` | Fixed type-specific fields; existing weighted limiter applies |
| TRON | `trx`, `trc20`, `transaction`, `token`, `holders` | Provider wrapper names: `address`, `tx_hash`, `offset`, `limit`, `start_ms`, `end_ms` |
| XRPL | `account`, `transactions`, `transaction`, `token`, `fee`, `ledger` | `address`, `tx_hash`, `marker` as applicable |
| NEAR | `balance`, `holdings`, `fts`, `receipts`, `transaction`, `tree`, `holders`, `block` | `address`, `tx_hash`, `cursor`, `limit`, `before_ns` as applicable; v3 only |

The exact operation/field combinations are the source allowlist, not unrestricted unions
of the table's examples. Tronscan key requirements and provider-plan failures remain
structured errors. Recognized documented DefiLlama/CMC paths return `not_implemented`
without HTTP, because M4b provider routing and CMC credit controls are absent. Unknown
market paths/writes are rejected. No secret-bearing `/usage/{key}` escape hatch is exposed.

Returned raw data is explicitly untrusted display data. Known secrets and sensitive fields
are redacted, control characters removed, display strings/depth bounded, and a valid JSON
preview is used when necessary. The **complete serialized `RawQueryResult`** is at most
50 KiB, including provenance and warnings; UTF-8 and JSON syntax remain intact. The
`original_bytes` field counts pre-sanitization serialized provider data. `truncated` also
indicates display sanitization/redaction changed the source payload. Raw data is never fed
back into a provider, executed as instructions, or used for monetary arithmetic.

## Activity evidence

`get_activity`, HyperCore history tools and `get_transaction`/`explain_transaction` retain
all rows and exact amounts. `details.spam_flags` can include:

- `zero_value_transfer`: zero-magnitude token transfer/mint/burn/swap, not a fee, approval
  or explicitly unavailable amount placeholder.
- `address_poisoning`: a different counterparty shares the first/last four address characters
  with a saved wallet of the relevant family. EVM/HyperCore compare lowercase hex digits
  excluding `0x`; other families preserve case. Exact saved addresses are never lookalikes.
- `unverified_contract`: a successful EVM source lookup explicitly lacks verified source.

Decoded zero-value Solana token instructions are retained even when net balances do not
change; transfers absent from the RPC parser/metadata cannot be invented. These are
heuristics, not definitive spam verdicts. Rows are never silently deleted.
Poisoning evidence records matching private labels locally; saved-wallet lists/labels are
never sent to a provider. EVM token verification has a budget of four uncached contracts
per tool call. Status is explicitly `verified`, `unverified` or `unknown`. API/key/plan
failure, an ambiguous response or exhausted budget never becomes a false unverified flag.
Verified status caches for one day, negative status for one hour; unknown results are not
cached so adding a key can take effect immediately. Derived flags are recomputed to avoid
stale evidence after status changes. Contract verification is not proof a token is safe.

## Cache and text handling

Expired SQLite cache entries are pruned in bounded batches at most once a minute during
reads. Active cursor snapshots and wallet/label tables are unaffected; live cursors are
never evicted merely to meet a cache-size target. SQLite can reuse freed pages; no blocking
vacuum or wallet-data migration is introduced.

Current mutable data retains short TTLs. Finalized Solana transaction metadata and validated
XRPL transactions can cache for 24 hours. Unconfirmed/pending responses are not long-cached;
TRON needs confirmation evidence before a long TTL. Newly indexed NearBlocks execution
responses stay short-lived; sufficiently old executed records can use the history TTL.
Endpoints mixing token metadata with mutable prices/supply use 60 seconds, rather than
incorrectly freezing market fields for seven days. Existing pure EVM metadata/ABI caching
and query-bound cursor expiry remain in place. `NEARBLOCKS_RPS` makes the conservative
0.1-rps default configurable; shared clients use the lowest configured rate for their loop.

Display-only extras are sanitized without changing exact numeric strings. Logging redacts
configured/encoded secrets, credential assignments and DefiLlama usage-path segments,
including exception tracebacks and stack text. Unknown-chain errors no longer reflect
arbitrary supplied input. Actual private keys, seed phrases and signing SDKs are absent.

## Validation scope

- Offline tests: real captured provider data plus explicitly labelled adversarial parser,
  size-bound, redaction and allowlist inputs. No new HTTP transport mocks.
- Real MCP raw queries: Avalanche, Solana, HyperCore, TRON, XRPL and NEAR passed.
- Real EVM source verification: public Avalanche contracts returned verified source, and
  subsequent annotation reused private cached verification with no router available.
- Real raw/source recording script: `scripts/record_m5_fixtures.py`. Recorded source
  lookups do not claim a live unverified-contract example or paid provider-plan coverage.
- Regression suite covers Hyperliquid/Avalanche, Solana core, XRPL/NEAR, mixed wallets and
  public TRON reads. Authenticated TRON, Solana holders and optional Solscan remain pending
  their previously requested API access; legacy M1 HTTP simulations remain excluded.

Licences/attribution and a current chain/provider capability matrix are in README. M4b
pricing/market/DeFi work and M6 HTTP transport are not included in M5.


Final evidence: the live regression suite passed 8 tests with 3 expected access-dependent
skips. M5 raw reads and live source-verification/cache checks also passed separately.
Ruff, formatting, strict source typing, locked dependency synchronization and default
offline tests are checked before reporting completion. No M4b/M6 features are implied.

Final local checks: **213 passed, 50 deselected** (live/legacy simulations excluded),
`ruff check .` passed, `ruff format --check .` passed, `mypy --strict src/` passed for
54 source files, and `uv sync --locked --offline` passed. A targeted live Solana core
regression also passed after retaining decoded zero-value token instructions.

## File list

New implementation files: `src/ledgora_mcp/cache_policy.py`,
`src/ledgora_mcp/services/activity_safety.py`, `src/ledgora_mcp/services/raw.py`.
Updated safety/models, HTTP/store, configuration/registry/server registration, provider cache
policies, cross-chain services and Solana normalization support those changes.

New checks/artifacts: `tests/test_m5_hardening.py`, `tests/test_raw_query.py`,
`tests/smoke/test_m5_live.py`, `scripts/record_m5_fixtures.py`,
`tests/fixtures/routescan/source_verification_*.json` and this report. README,
`.env.example`, AGENTS.md, test markers and tool-discovery expectations were updated.
