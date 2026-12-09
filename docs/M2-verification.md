# M2 verification — 2026-12-06

M2 implements the seven `hl_*` tools, HyperCore balances/activity in the cross-chain
tools, and Explorer-backed HyperCore transaction inspection/explanations. There are no
signatures, trading actions, private keys, SDK signing dependencies or `/exchange` calls.

## Live verification

Both endpoints were called directly and through real MCP sessions:

- `POST https://api.hyperliquid.xyz/info` for account state, abstraction mode, spot
  metadata, fills, funding, non-funding ledger, frontend orders, market context,
  funding history and the order book.
- `POST https://rpc.hyperliquid.xyz/explorer` with `userDetails` and `txDetails`.

The test accounts are the publicly exposed Hyperliquidity Provider (HLP) protocol vault
and one of its strategy vaults. The public parent was verified with the live `vaultDetails`
response; its `relationship.data.childAddresses` supplied the strategy account. The live
strategy account returned 177 positions during initial verification, nonempty fills,
funding and open orders. The parent returned actual vault deposits/withdrawals. Counts
and values are observations, not constants expected of future API responses.

The real MCP integration test checks all seven tools, typed output, cursor paging without
duplicate IDs, descending timestamps, exact account identity, automatic wallet registration,
Hyperliquid balance/activity routing, and the combined keyless Avalanche/Hyperliquid path.
Transaction inspection is checked against a hash returned by live Explorer history.
Tests use `SMOKE_ADDRESSES` rather than hard-coded personal wallet addresses.

No M2 transport or response mock is used. Captured response files support offline
normalization tests; they are not replayed as HTTP responses. Long event lists retain an
unmodified sample, with `original_count` and `sampled` metadata. Existing M1 HTTP simulation
tests remain available as `mocked` tests but are excluded from the default suite and are
not evidence of live keyed provider access. Etherscan/Blockscout keyed validation still
waits for keys.

## Official documentation checks

- Info requests are keyless and use a fixed JSON `type`. Fills-by-time expose at most
  2,000 records per response and only the 10,000 most recent fills. The general time
  pagination guidance describes 500 elements or distinct time blocks. All query times
  are milliseconds and inclusive.
  [Info endpoint](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint).
- Info and Explorer share 1,200 request weight per minute per IP. Cheap account/book
  reads cost 2; other implemented Info types cost 20; Explorer costs 40. Documented
  history types add per-20-returned-item weight. M2 conservatively charges that surcharge
  for non-funding ledger updates too, since the rate-limit page uses a different ledger
  type name. This is a conservative budget choice, not a claim of a renamed endpoint.
  [Rate limits](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/rate-limits-and-user-limits).
- Unified and portfolio-margin accounts use spot state as their balance source; individual
  perp DEX balances are not separately added. Manual/default accounts can have separate
  spot and perp balances. An unknown mode excludes separate perp equity with a warning.
  [Account modes](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/account-abstraction-modes),
  [spot state](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint/spot).
- Perpetual state covers the default DEX. Builder DEX summaries are not automatically
  aggregated. Namespaced market contexts resolve their collateral token from metadata;
  spot pair indexes resolve their quote token from `spotMeta` rather than symbols.
  [Perpetuals](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint/perpetuals).

Explorer's full HTTP schema was not found in the official API reference. Its URL and
`userDetails`/`txDetails` envelopes were verified live; examples also appear in the
[official node repository's explorer discussion](https://github.com/hyperliquid-dex/node/issues/32).
`blockDetails` is allowlisted according to that published example, but has no public M2
tool and was not exercised by the final live integration test. The current `userDetails`
response contained 300 recent records. No undocumented history cursor or complete
account-history guarantee is inferred from that observation.

## Normalization and completeness

- Decimal strings are parsed exactly. Multiplication uses a sufficient Decimal context;
  normalized amounts retain every significant decimal. Negative sizes/PnL remain signed
  strings in position records. Fees/rebates have unsigned magnitudes and explicit direction.
- Fill activity amounts are quote notionals, not base-token quantities. The base quantity,
  price, market and verified quote identity remain in details. Spot fills use `swap`;
  perpetual fills use `perp_fill`. Builder fees are already included in the API's `fee`
  and are not added a second time.
- Perp account equity is a derived account amount, not another USDC token holding or a
  position notional. It is never added for unified/portfolio-margin accounts. Spot holdings
  use immutable token IDs and `weiDecimals` from live metadata. Negative debt is not
  converted to a positive holding; it is reported as a coverage warning instead.
- Funding signs become `details.direction`. Vault deposits/withdrawals are relative to
  the queried account: a vault receiving a deposit differs from an investor funding that
  vault. Transfers between spot/perp compartments are flagged as within-account moves.
  Unknown ledger amounts remain `other` with `amount_unavailable` and a warning, not
  an invented token amount. Token names and other display strings are bounded data.
- History scans start with an inclusive time range. Potentially capped responses split
  into nonoverlapping millisecond intervals, newest first. A single-millisecond cap is
  explicitly incomplete. Empty pages can carry a cursor while bounded lookahead runs.
  The 10,000-fill retention warning is always visible; empty old ranges do not establish
  absence of older trading activity.
- The API does not accept a requested record count for these history reads. A response
  can therefore exceed the tool's requested page size. Normalized output is bounded by
  `limit`; the rest is stored once in a private snapshot and paged locally. No unsupported
  `limit` parameter is sent upstream. Snapshot cursors expire after 24 hours and bind
  their original query. This is an upstream API constraint, not unbounded auto-fetching.
- Cross-chain merging obtains a head from every unfinished source before emitting a row.
  One fixed absolute time range is shared across sources. Each merge call makes bounded
  progress, including when an underlying EVM or HyperCore page is still doing lookahead.
- Info and Explorer use one process-wide weighted token bucket plus a rolling-minute
  guard. History surcharge is reserved before dispatch and settled from the actual
  response length before further calls. Cached data costs no API request weight.
- Explorer transactions expose execution metadata. Matching retained Info fills/ledger
  events are included when available; their absence is not evidence of no asset movement.
  EVM-style gas fees are never inferred from HyperCore signed-action payloads.

## Limits deliberately retained

USD valuation is still M4b. HyperEVM chain 999 and non-Hyperliquid provider work are outside
M2. Default-DEX account coverage is explicit, agent-wallet addresses may have empty state,
and open-order/explorer lists are snapshots rather than claims of exhaustive history.
The observed strategy account used the API's `default` account mode. Unified-mode balance
exclusion is implemented from the official contract, but the final live test did not use
an account in that mode. Rare ledger variants absent from the captured protocol responses
are preserved with coverage warnings; they are not claimed to have live test coverage.
