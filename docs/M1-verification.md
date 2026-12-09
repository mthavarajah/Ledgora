# M1 verification — 2026-12-06

This document records official-source checks and implementation choices. Later milestones
remain out of scope. No private or signing keys are used.

## Provider corrections

1. **Blockscout routing.** The multichain query parameter is `chain_id`, not Etherscan's
   `chainid`. Standard JSON-RPC methods use authenticated POST requests to
   `https://api.blockscout.com/{chain_id}/json-rpc`, with `Authorization: Bearer ...`.
   POST is a transport here; only fixed read methods are allowlisted. The provider also
   offers write methods, but Ledgora cannot call them.
   [Migration guide](https://docs.blockscout.com/devs/migrate-from-etherscan),
   [official RPC OpenAPI](https://docs.blockscout.com/openapi-specs/pro-rpc-api-universal.json).
2. **Portfolios.** The migration guide mentions legacy `tokenlist`, but the current RPC
   OpenAPI omits it. Ledgora uses the documented paginated REST replacement:
   `/{chain_id}/api/v2/addresses/{address}/tokens?type=ERC-20`. It passes `items_count`
   and follows `next_page_params`, buffering returned rows locally. Fields/units are
   taken from the current REST schema, including `token.address_hash`, `token.decimals`,
   and integer-string `value` in smallest units.
   [Portfolio endpoint](https://docs.blockscout.com/api-reference/addresses/list-token-balances-for-an-address-with-pagination-and-type-filtering),
   [holder counters](https://docs.blockscout.com/api-reference/tokens/get-holder-and-transfer-count-statistics-for-a-specific-token).
3. **BNB fallback.** Routescan lists BNB (56) as Archive RPC only, with no indexed Data
   API. It cannot be an Etherscan-compatible history fallback. BNB routing therefore
   requires an Etherscan key whose plan permits BNB. Routescan is retained for Avalanche.
   [Supported chains](https://routescan.io/chains).
4. **Etherscan free chains.** The supported-chains page lists Ethereum, Polygon and
   Arbitrum as free; Base, BNB, OP and Avalanche require a paid plan. The keyless live
   `/v2/chainlist` was fetched and confirms all seven IDs, but does not establish the
   configured key's subscription. Shared community-pool exhaustion is handled as a
   non-retryable restriction that can trigger fallback.
   [Supported chains](https://docs.etherscan.io/supported-chains),
   [error semantics](https://docs.etherscan.io/common-error-messages).
5. **Limits.** Etherscan free is 3 requests/s and 100,000/day; Blockscout free is 5/s;
   Routescan keyless is 2/s and 10,000/day. Ledgora keeps these conservative limits
   even when a key might allow higher throughput. Daily budgets are process-local and
   reset at UTC midnight. Etherscan/Blockscout source and ABI restrictions are not
   assumed to be identical to account-history restrictions.
   [Etherscan limits](https://docs.etherscan.io/rate-limits),
   [Blockscout migration](https://docs.blockscout.com/devs/migrate-from-etherscan),
   [Routescan limits](https://docs.routescan.io/plans-and-limits/rate-limits).

## Pagination and completeness

The legacy official Etherscan account documentation and current Blockscout account index
specify 10,000-record windows for normal/internal/ERC-20 history. Current Etherscan V2
endpoint schemas do not consistently restate every cap. Ledgora avoids deep page windows
by moving `endblock` to the unfinished boundary block and using page 1 for each new range.
Only a single dense block needs sequential pages, conservatively guarded at 10,000 rows.
By-transaction-hash internal traces are **unpaged on Etherscan/Routescan**: do not add
`page`, `offset` or `sort` there. A live Routescan request with those extra parameters
returned an ambiguous `NOTOK` with an empty result; the documented txhash-only request
returned the explicit empty-history envelope. Ledgora follows the documented shape,
consumes an unpaged response once, and warns if it reaches the provider cap. Blockscout's
OpenAPI explicitly supports by-hash pagination, so it remains paged on that provider.
[Routescan account endpoints](https://docs.routescan.io/api/etherscan/accounts).
If the provider imposes a lower cap, the explicit provider refusal becomes an incomplete
stream warning. ERC-721/1155 share the conservative boundary guard, not a claim that their
undocumented plan limits are identical.

[Official legacy account examples](https://api.etherscan.io/apis),
[current V2 transaction schema](https://docs.etherscan.io/api-reference/endpoint/txlist),
[Blockscout account index](https://docs.blockscout.com/_llms/blockscout-api.txt).

A merged history query maintains one stream per wallet/chain/source. It withholds a
boundary block until all its events can be grouped, and merges by UTC time across chains.
Provider history pages are at most the requested limit; the aggregate history-row fetch
budget is also bounded by that limit per tool call. Additional block lookups and empty
stream reads are control/metadata calls. Each call performs at most 16 stream advances
(and at most four lookahead rounds). An empty page with a `next_cursor` means bounded
lookahead is still in progress. Follow the cursor until it is null.

Cursors refer to immutable private SQLite snapshots, expire after 24 hours and bind the
original query arguments, including `limit`. Reusing a cursor with different arguments
fails locally. Saved labels and wallet lists are never transmitted; only each queried
address and its explicit token contracts are sent.

## Normalization decisions

- Fees are represented once as separate `type="fee"` activities. `Activity.fee` stays
  null. `TransactionInfo.fee` is a summary reference to that same fee, not an additional
  movement. Effective receipt gas prices and `l1Fee` are used when present. Missing L1
  data fees produce an explicit partial-fee flag/warning.
- Failed transactions expose zero-value failed call records and paid fee rows, excluding
  reverted transfer effects. Pending transactions have no confirmed movements or fee.
- Receipt logs decode standard ERC-20, ERC-721 and ERC-1155 transfers, including batch
  events. ERC-20 transfers without known decimals are omitted with an explicit warning;
  no 18-decimal default is guessed. Nonstandard/custom events and token rebases need
  later decoders and are not presented as fully decoded flows.
- Transaction movements are sender-oriented, with mints viewed from the recipient. A
  transfer is not duplicated as both a sender and receiver record. Wallet activity
  remains relative to each watched wallet and can show both sides for two saved wallets.
- Swap labels are a transfer-based heuristic, not proof of a particular DEX trade.
- Fungible portfolios use Blockscout when available. Other routes query explicit token
  contracts or contracts previously observed in that wallet's activity and warn that
  coverage is partial. No full-portfolio paid Etherscan endpoint is used.
- Balances are current reads with individual fetch times, not an atomic same-block
  snapshot. USD valuation and pricing-provider verification remain M4b work.

## Verification scope

Default tests block live connections and cover all seven routes using HTTP mocks, plus
in-memory MCP calls and stdio discovery. Real keyless Avalanche responses are recorded
with `scripts/record_evm_fixtures.py`; the default recorder queries the public zero/burn
address. See `tests/fixtures/README.md` for source distinctions.

The opt-in Avalanche balance/activity smoke test and a direct live head/transaction decode
were exercised. Keyed Etherscan and Blockscout access were verified against official
schemas and HTTP mocks; live plan access on those providers is not claimed. The Blockscout
migration page contains inconsistent table rows for some chains; M1 follows its explicit
common-network routing examples and supported-chain declarations, retaining runtime
errors/fallback and unverified health reporting.
