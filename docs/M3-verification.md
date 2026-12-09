# M3 Solana implementation and verification — 2026-12-06

The RPC path is implemented. Final holder verification is **pending a suitable RPC URL**;
optional paid Solscan work is **pending a key**. M3 is not claimed fully verified.
No M4 work has started. No mock transport or fabricated response is used for M3.

## What works

Core tools route Solana requests to the allowlisted JSON-RPC client: balances, activity,
transaction inspection/explanation, token supply, top token accounts and finalized slot
status. Wallet labels, raw addresses and `all` preserve base58 case. The server still
exposes 20 tools; M3 extends existing core tools rather than adding new names.

Balances query both SPL Token and Token-2022 programs and aggregate integer amounts by
mint. Native SOL uses lamports. UI floats, token symbols and names never identify assets
or enter money arithmetic. Zero-decimal mints are not automatically classified as NFTs.
Token-2022 confidential balances and withheld fees are not spendable balance estimates.
Multiple RPC snapshots can span slots; each balance retains its actual context slot.

Activity scans signatures for the wallet and its current token accounts. Each source has
an independent `before` signature; bounded lookahead obtains source heads before emitting
newest-first rows. Signature deduplication prevents repeated transactions across token
accounts. Cursors bind a fixed time range and query, expire after 24 hours and retain
unconsumed rows. Empty pages with a cursor represent bounded scanning progress.

Token account discovery is a current snapshot. Closed/previously owned token accounts
cannot be recovered from it, and RPC retention can omit older history. Warnings expose
these limits and any failed program, signature or transaction reads. The token-account
RPC has no pagination/limit parameter: its full upstream response is required even for a
small tool output page. No unsupported upstream limit is sent.

Native changes add back the fee only for account index zero, then report that fee in one
separate row. Failed transactions produce fee activity only. Token changes group integer
pre/post amounts by mint and owner; creation/closure and missing one-sided owner metadata
are handled conservatively. Native changes can contain rent effects, not just transfers.
Counterparties require an attributable parsed transfer matching the net amount. Ambiguous
flows remain unattributed. Saved counterparties receive private labels and `is_internal`.
Swaps are explicitly marked as a net-change heuristic; parsed self-transfers retain their
own instruction identity. Transaction output contains account perspectives: debit/credit
rows must not be added as independent economic transfers. Missing execution metadata or
block time is never replaced by invented amounts/timestamps.

Top holders means the top **20 token accounts**, not aggregated wallet owners. Tool limits
page that snapshot locally. Supply has no guessed symbol, name or holder count. Current
slot status uses finalized commitment and does not fabricate a transaction fee estimate.
USD valuation remains M4b.

## Real verification and recordings

The public mainnet RPC successfully served `getBalance`, both token-program forms of
`getTokenAccountsByOwner`, `getSignaturesForAddress`, `getTransaction`, `getTokenSupply`,
`getAccountInfo`, `getSlot` and `getBlockTime`.

The live MCP test passed for wallet registration/case preservation, balances, activity
and cursor continuation, transaction inspection and explanation, supply, slot status and
invalid-input rejection. The live Hyperliquid/Avalanche regression also passed after core
routing changed. Smoke wallet addresses come from `SMOKE_ADDRESSES`, not hard-coded personal
accounts. Recording accounts were discovered from public on-chain transaction responses.

Recorded unchanged RPC results in `tests/fixtures/solana/` include legacy, v0 and v1
transactions, a failed transaction, SPL and Token-2022 holdings, token changes and swaps.
Offline tests read these real responses directly; they do not replay them as HTTP.
`scripts/record_solana_fixtures.py` can refresh them with an explicitly supplied public
account. The recorded cases do not establish live coverage of every possible Solana
program, confidential token extension, ownership-change variant or self-transfer pattern.

The public endpoint returned HTTP 429 repeatedly for `getTokenLargestAccounts`. No holder
success or real holder fixture is claimed. The holder smoke test requires explicit
`RUN_SOLANA_HOLDERS=1` and a suitable `SOLANA_RPC_URL`; validation waits for that configuration.
No `SOLSCAN_API_KEY` was configured, so no paid Solscan API calls or simulated substitute
were attempted. Configuring a Solscan key alone does not activate an unverified adapter;
the current implemented path remains RPC. Optional routing must be completed and verified
with that key before paid integration is claimed.

## Official sources and spec corrections

- [Transaction versions and JSON structures](https://solana.com/developers/docs/rpc/json-structures):
  current v1 transactions require integer `maxSupportedTransactionVersion: 1`. The spec's
  value `0` caused real RPC error `-32015`. M3 uses `1`, which also supports legacy and v0.
- [Exchange integration](https://solana.com/developers/docs/defi/exchange) confirms the current
  version setting and parsed account-key coverage, including resolved lookup-table accounts.
- [Token accounts by owner](https://solana.com/developers/docs/rpc/http/gettokenaccountsbyowner)
  documents program filtering and parsed account amounts.
- [Signatures](https://solana.com/developers/docs/rpc/http/getsignaturesforaddress) documents
  newest-first results and `before` pagination; wallet-owner history alone cannot promise
  all incoming token-account activity.
- [Largest token accounts](https://solana.com/developers/docs/rpc/http/gettokenlargestaccounts)
  documents the account-level top-20 limit; it is not a unique-owner ranking.

Requests share the existing retry/cache layer. Solana throttles at 2 requests/second by
default; `SOLANA_RPC_RPS` configures the process-wide rate (the lowest configured rate wins
when several clients share a loop). RPC URLs may contain credentials and are excluded from
provenance, hashed into cache namespaces and redacted from server logs. No RPC URL or key
is stored in response fixtures. Only fixed read methods are reachable; transaction sending,
airdrops, signing libraries and trading are absent.
