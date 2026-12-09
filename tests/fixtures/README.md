# EVM fixture provenance

- `routescan/{balance,txlist,tokentx}.json`: actual keyless Avalanche responses recorded
  on 2026-12-06 with `scripts/record_evm_fixtures.py`. The queried address is the public
  zero/burn address, not a personal wallet. Each recording includes fetch provenance.
  Requests are not part of pytest and no API credentials are stored.
- `etherscan/*.json`: example response payloads extracted from official Etherscan
  documentation during M1 endpoint verification. These are documentation examples,
  not responses fetched with an Etherscan API key. Source pages are
  `https://docs.etherscan.io/api-reference/endpoint/{tokentx,tokennfttx,token1155tx,txlistinternal-txhash}.md`.
- `evm/scenarios.json`: synthetic adversarial/edge cases built from documented shapes
  for failed, self, internal, swap, approval, NFT and L2 fee tests. All scenario wallet
  addresses and transaction hashes are synthetic.

Refresh real fixtures explicitly with:

```sh
uv run scripts/record_evm_fixtures.py
```

This makes three live read requests. If `ROUTESCAN_API_KEY` is configured it is read only
from the environment and scrubbed from the recorded output.


## Hyperliquid M2

`hyperliquid/*.json` contains actual responses captured on 2026-12-06 from the keyless
Info/Explorer APIs by `scripts/record_hyperliquid_fixtures.py`. The accounts are the
public HLP protocol vault and its strategy vault discovered in the parent's live
`vaultDetails.relationship.data.childAddresses` response. No personal wallet is
hard-coded into live tests. Long event lists retain up to 100 unmodified rows; each
file records its original count, request parameters and provenance. Metadata remains
complete. These files support direct normalizer checks, not HTTP replay or mocks.

To capture your selected account explicitly:

```sh
uv run scripts/record_hyperliquid_fixtures.py --account 0xYOUR_ACCOUNT --ledger-account 0xYOUR_LEDGER_ACCOUNT
```

This makes actual read requests and respects the shared weighted limiter. It needs no key.


M3: `solana/` contains unchanged real public-mainnet RPC responses, with request parameters
and provenance but no endpoint URL or API key. Captures cover SPL/Token-2022, failed
transactions, legacy/v0/v1, supply, slot and block time. Offline normalizers consume these
files directly, without replaying HTTP. Refresh with `scripts/record_solana_fixtures.py
--account PUBLIC_ACCOUNT` (see README). Holder success is not recorded: the public RPC
returned HTTP 429 and validation waits for a suitable provider URL. No synthetic response
substitutes for this missing live result.


M4: `tron/` and `near/` contain real provider reads captured by
`scripts/record_m4_fixtures.py`. Fractional JSON numeric lexemes are decoded to strings
before float conversion; raw on-chain integer amounts remain exact. No keys are stored.
Files are used directly by offline normalizers, never as fake HTTP responses. Safety tests
also make explicitly labelled adversarial mutations of copies; original captures stay
untouched. Tronscan account/token-balance fixtures await a real key. The captures do not
claim complete provider/plan coverage or a captured historical partial-payment exploit.


M5: `routescan/source_verification_*.json` records actual public Avalanche source lookups
from `scripts/record_m5_fixtures.py`; both captured addresses returned verified source.
No live unverified/paid-plan example is implied. Pure adversarial tests exercise zero values,
lookalikes, unknown/negative verification, oversized data and fake secret markers without
HTTP simulation. Live raw-query checks separately call each implemented chain family.
