# M4 — TRON, XRP Ledger and NEAR

> Historical milestone evidence: XRPL support was removed on 2026-12-08. See README for current capabilities.

M4 implements Tronscan, XRPScan and NearBlocks v3 providers, normalization and core-tool
routing. Credential-dependent verification remains pending, as requested: keys will be
added at the end. M3's outstanding holder check stays pending separately. M4b has not begun.

## Implemented surface

The existing tools now accept `tron`, `xrpl` and `near`: balances, activity, transaction
inspection/explanation, token metadata, supported holder lists and chain status. The
server still registers 20 tools. `wallet="all"` merges saved wallets across implemented
families; address case and chain-specific token identities are preserved. Private labels
and saved-wallet counterparty matching are applied after normalization.

- TRON: account/native balance, paginated TRC20 holdings, native/internal transfers, TRC20
  events, execution-backed transaction movements, resource-burn fees, token metadata/supply,
  holders and block status. Native/internal and token/fee history have independent cursors.
  Account, token-balance and sender fee-history requests require `TRONSCAN_API_KEY`; missing keys fail before HTTP.
- XRPL: XRP balance plus positive trustlines, payment activity, source-debit metadata lookups
  for issued/path payments, transaction details, issued-token metadata/supply and ledger/fee
  status. Holder lists return a structured unsupported result; no undocumented endpoint is
  invented. Negative trustlines are liabilities and are excluded from unsigned holdings.
- NEAR: liquid NEAR and paginated fungible balances, independent receipt/token/fee histories,
  transaction receipt trees and FT events, token metadata, holders and block status. Only v3
  is used. No v1/v2 compatibility or silently guessed FastNEAR fallback is added.

## Semantics and completeness

Amounts use raw integer strings and exact decimal strings. The REST layer parses fractional
JSON number lexemes as strings before binary floating-point conversion can occur. Captures
store those real parsed responses; they are never replayed as a fake HTTP transport.
Names and methods are bounded display text. Near receipt summaries exclude raw arguments,
embedded signed intent payloads and logs; there is no signing or broadcast capability.

XRPScan transforms native payment amounts to `{currency: "XRP", value: <drops>}`. The
normalizer handles this shape as well as rippled's drop strings. Issued amounts retain
`CODE.ISSUER` identity and variable decimal precision. Received payments use
`meta.delivered_amount`; missing/unavailable delivery never falls back to the requested
`Amount`. Source paths and issuer charges require executed account/trustline changes;
`SendMax` is never treated as actual spend. Unsupported or unprovable effects produce
coverage warnings. Non-Payment changes are not claimed as fully decoded asset flows.

Fees are separate activities and never duplicated into `Activity.fee`. A transaction's
singular `fee` is a summary of that charge. Failed executions never create settled transfers
from intended call data. Pending transactions are not proof of settled movement. Tronscan's
fee uses transaction-detail `cost.fee + cost.net_fee + cost.energy_fee`; sub-breakdowns are
not added twice. Historical reconstructed receipts remain explicitly marked as potentially
partial. Transaction movement lists can contain both account perspectives of the same
transfer; they must not be summed as independent economic events.

Near receipt deposits and refunds are gross executed flows, not inferred changes from
submitted transaction arguments alone. FT event deltas preserve sign as direction and
receipt/event identity. Fees use signer-filtered transaction history, so receiver-only
contract calls do not require scanning all incoming calls to locate payer fees. Nanosecond
conversion uses integer arithmetic; Python datetimes retain microseconds. Receipt IDs and
indexes retain distinct events within a transaction.

Balances are ledger/provider totals, not guaranteed spendable amounts. XRP reserve and
NEAR storage reserve remain included; NEAR staking/TRON frozen resources are not liquid
balances. Each record carries fetch provenance; provider snapshots can differ in time.
No valuation is added before M4b.

History is newest first, bounded per call and retained behind private query-bound cursors.
Cross-chain output waits for every unfinished source's head before choosing the next row.
Empty pages with a cursor mean scanning is still in progress. Provider failures and omitted
metadata produce warnings. Tronscan's 10,000-result window is enforced; hitting it explicitly
marks incomplete history and asks for a narrower time range. Its offset-based pagination
is not promised to be stable across provider index updates/reorgs. Identical list events
without provider log indexes use a traversal occurrence discriminator, not an invented
on-chain log index. XRPScan's history returned fixed batches of 25 despite a smaller probe
limit; output is paged locally and issued/path source lookups can add up to 25 detail reads.
Near list calls use at most 25 upstream rows to avoid per-25-row credit multipliers.

## Real verification

- Live MCP: XRPL and NEAR core reads passed, including wallet registration, balances,
  activity/cursors, transaction inspection/explanation, status and invalid-input rejection.
- Live MCP: Near token metadata/holder cursor paging and XRP issued-token metadata passed.
- Real Tronscan captures: TRX/internal/self transfers, 6- and 18-decimal token events,
  transaction details, metadata and legacy address-filtered transaction lists.
- Live mixed-wallet XRPL/NEAR balances/activity passed with ordered, duplicate-free paging.
- Live public TRON activity/transaction inspection passed, explicitly asserting that missing
  keys leave the fee source incomplete. This is not a claim of full keyed TRON coverage.
- Earlier Hyperliquid/Avalanche and Solana core live regressions passed after routing changes.
- Offline tests consume captured real responses and explicitly marked adversarial mutations
  for delivered-amount safety and failed-execution invariants. These are parser tests, not
  fabricated API successes. A real partial-payment exploit is not claimed as captured.

Public Tronscan account requests returned HTTP 401; current docs require a key for account
and token balances. Later public holder/block requests also encountered temporary failures.
Sender-filtered `/transaction` returned a 301 to the fixed same-host `/new/transaction`,
which returned 401 without a key. The client uses that canonical path and fails before HTTP
when its key is missing. Public transfer pages expose that fee-source gap as a warning.
Authenticated TRON balances/fee history and full keyed smoke verification wait for the key. No placeholder
key or mock result substitutes for these checks. Test accounts are public protocol/exchange
accounts; live addresses/tokens are supplied via `SMOKE_ADDRESSES` and `M4_SMOKE_TOKENS`.

NearBlocks token `total_supply` conflicts with its OpenAPI raw-unit example and with an
independent read-only `ft_total_supply` contract query. M4 returns token metadata with
`supply=None` and a warning, instead of guessing units or freshness. This does not affect
raw holder amounts or balances. Optional XRP rippled and FastNEAR fallbacks remain unverified
and are not activated by this milestone's primary-provider implementation.

## Official sources and spec corrections

- [Tronscan account tokens](https://docs.tronscan.org/en/api/account/account-tokens):
  the current account-token endpoint explicitly requires a key.
- [General TRC20 transfers](https://docs.tronscan.org/en/api/transactions-and-transfers/token-trc20-transfers):
  use `relatedAddress` for all account token transfers. The wallet-specific route requires a
  specific `trc20Id` and cannot substitute for a complete fungible history.
- [Transaction execution and costs](https://docs.tronscan.org/en/api/transactions-and-transfers/transaction-info):
  failed calls can expose intended transfer data. Execution status must gate settled rows;
  resource-fee components and historical reconstruction caveats are documented.
- [Holders](https://docs.tronscan.org/en/api/tokens/token-trc20-holders):
  verified GET `/api/token_trc20/holders`, address parameters and 10,000-result window.
- [NearBlocks OpenAPI](https://api.nearblocks.io/openapi.json):
  v3 sends `meta.next_page` back as query `next`; history filters use exclusive `before_ts`;
  `signer` filters payer transactions. The client uses conservative pages of at most 25.
- [XRPScan reference](https://docs.xrpscan.com/llms-full.txt):
  history has ISO timestamps and transformed XRP amount objects. Current-ledger lists use
  `/ledgers`, with a `ledgers` envelope; observed numeric `close_time` is Unix time, while
  transaction ripple-epoch fallback remains distinct. Status uses `close_time_human`.

XRPScan is licensed CC BY-NC-SA 4.0; commercial use requires its permission. NearBlocks
attribution is included in capabilities/README. These requirements are exposed without
changing the read-only scope. All reads share retries, secret redaction and SQLite caching;
Tronscan defaults to 5 rps, XRPScan to 1 rps/10,000 per day, NearBlocks to 6 requests/minute.
