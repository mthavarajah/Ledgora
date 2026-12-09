# Blockchain.com Explorer and Ledgora identity

Verified 2026-12-09 UTC. These are public blockchain reads, with the provided Explorer key
stored only in private `.env`. No blockchain write, broadcast, signing or payment is enabled.

## Official contracts

- [Explorer reference](https://www.blockchain.com/explorer/docs)
- [OpenAPI 1.0.0, downloaded and inspected](https://www.blockchain.com/explorer/docs/explorer-gateway.json)
- Gateway: `https://api.blockchain.info/explorer-gateway-kt`; optional authentication header
  `X-Explorer-Auth-Key`. Keyless requests use default rate limits. Do not confuse this with
  Blockchain.com's separate Exchange API or its write capabilities.
- Documented networks: BTC, BCH, ETH and SOL. No documented BSC, TRON, NEAR or Hyperliquid
  replacement. Ethereum verified contract source/ABI, logs and holders are not provided by
  these documented routes, so existing core providers and routing are retained.
- [BscScan's API migration guidance](https://bscscan.com/api) uses the shared Etherscan key
  and `chainid=56`. The configured key returned `unsupported_on_current_plan` for a BNB
  native balance read. Adding the `bscscan` alias does not unlock a provider subscription.

## Implemented scope

Five MCP tools: `blockchain_address`, `blockchain_transactions`, `blockchain_transaction`,
`blockchain_blocks`, `blockchain_chart`. There are now 67 tools. BTC/BCH use these dedicated
tools, outside the eleven-chain saved-wallet aggregation. Existing generic tool names and
routes remain stable.

The provider allows POST reads only: `address`, BTC/BCH `address/transactions`, ETH/SOL
`address/tokens`, `transaction`, `blocks`, `block`, `block/transactions`, and the fifteen
documented Bitcoin chart/pool metrics. No arbitrary host, URL, HTTP method, body or broadcast
operation is exposed. Raw transaction bytes, instruction decoding and internal-only Ethereum
history endpoints are not exposed by this addition. ETH transaction output is a native
summary; core tools remain the source for normalized token/internal activity.

Service code handles pagination and bounded output; provider code makes fixed requests;
normalizers produce typed records with provenance, exact amounts and UTC times. No raw
provider objects are returned by these tools. Unknown status stays unknown. UTXO coinbase
inputs have no fabricated amount or sender; inputs/outputs do not prove wallet ownership,
change-address assignment or a fee share. Deleted transactions are not reported as settled.
BTC/BCH balances use confirmed satoshis; pending signed deltas are separate statistics.
Token amounts without decimals are omitted with a warning, or kept raw for SOL movements.

BTC/BCH validation checks Base58Check mainnet versions; Bitcoin also checks witness version,
Bech32/Bech32m checksum, padding and program length; BCH checks CashAddr prefix/checksum,
version and payload size. Witness v1 tests include published
[BIP-350 vectors](https://github.com/bitcoin/bips/blob/master/bip-0350.mediawiki).

Address histories use provider offset/page or SOL signature cursors bound to query arguments
and user state. They are moving histories, not frozen exports. A full page may require an
empty lookahead; no final total is inferred. Block transactions page by documented totals.
Transaction legs are capped at 200 per collection with explicit truncation warnings, holdings
at 200 and chart points at 2000. Blocks omit full transaction payloads unless a paged request
is explicitly made. Local shared throttling is 1 request/s; it is not a provider quota claim.

## Actual API observations

| Request | Result |
|---|---|
| POST `/btc/address`, Bitcoin genesis address | HTTP 200; recorded real response |
| POST `/btc/transaction`, genesis transaction | HTTP 200; recorded real response |
| POST `/eth/address`, public zero address | HTTP 200; recorded real response |
| POST `/btc/blocks`, one latest block | HTTP 403 |
| POST `/bch/address`, genesis-format address | HTTP 403 |
| POST `/sol/address`, address from official example | HTTP 403 |
| POST `/charts/hash-rate`, seven days | HTTP 403 |

These observations do not prove the reason for each 403: key entitlement, edge filtering
and provider policy are not distinguishable from status alone. Errors are structured access
failures, never successful empty datasets. No successful response was fabricated for a
refused route. Successful token holdings, address-history continuation, SOL/BCH normalization,
block pagination and charts still need live endpoint access. Offline tests for refusals and
malformed input are local rejection cases, not HTTP simulations.

## Verification and identity

The real stdio MCP test initializes Ledgora 0.2.0, discovers 67 tools, performs actual BTC
balance/transaction and ETH address reads, and checks a latest-block response as either a
valid result or explicit access failure. Run it explicitly:

```sh
RUN_LIVE_BLOCKCHAIN=1 uv run pytest -q -m blockchain tests/smoke/test_blockchain_live.py
```

The authenticated local HTTP test also passed after the rename and tool additions, checking
authentication, two-user state isolation and reconnects. Default tests forbid network access;
real response fixtures support normalization and adverse inputs exercise validation locally.

Project folder: `Ledgora`; package `ledgora_mcp`; command `ledgora-mcp`; environment prefix
`LEDGORA_`; retained user state moved to `~/.ledgora`. Provider credential values and wallet
records were preserved. Claude Desktop's `ledgora` entry uses the new folder and command;
that exact registered launch command was verified through a real stdio MCP client. Desktop
GUI connection state is not claimed verified. Reopen the client to load the updated tools.

MCP initialization carries versioned operating guidance; tools carry display titles and
accurate read/write annotations. This does not certify unverified provider plans or constitute
a public deployment, OAuth issuer setup or marketplace listing.
