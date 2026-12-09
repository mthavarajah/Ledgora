# M6 — remote transport, authentication and optional display/streaming

M6 adds Streamable HTTP while keeping stdio as the default. The code is ready for deployment;
no public host, domain, OAuth issuer or ChatGPT/Claude account connection has been configured.
Provider keys are still to be supplied at the end. Paid checks remain pending, not simulated.

## Files and behavior

- `cli.py`: `ledgora-mcp --http`; stdio unchanged without the flag; secret-redacted logging.
- `transport_config.py`: environment-only HTTP/OAuth settings, no anonymous mode, exact origins,
  loopback defaults, HTTPS public URL required for remote binding/OAuth, bounded users/concurrency.
- `auth.py`: constant-time comparison of per-user SHA-256 bearer-key digests; optional external
  RFC 7662 OAuth introspection; strict active/expiry/subject/audience/scope checks. OAuth secrets
  remain in environment and access tokens are not cached or persisted.
- `transport.py`: authenticated `/mcp`, public `/healthz`, optional RFC 9728 protected-resource
  metadata, 1 MiB MCP request bound, Host/Origin/query-credential rejection and concurrency limits.
  Uses the locked MCP Python SDK 1.30.0, still constrained to `mcp[cli]>=1.9,<2`.
- `store.py`: separate HTTP tenant wallet/label tables, namespaced caches/cursors and per-user
  preferences. Existing stdio tables are unchanged. Provider credit ledgers remain global per
  provider key/month across users. Shared database stream leases limit the optional WSS reader.
- `models.py`, `services/currency.py`, `services/pricing.py`, `services/cross_chain.py`: per-user
  fiat preferences and secondary `display_value` fields alongside canonical USD values/totals.
  CMC fiat IDs are discovered from `/v1/fiat/map`, not guessed. Historical display FX uses a daily
  quote with its actual rate time/provenance. Missing support/key/plan leaves USD and warns.
- `providers/cmc_websocket.py`: one fixed market quote channel, 1–20 numeric IDs, 1–20 seconds,
  max 200 received updates/frames, header auth, exact JSON numbers, bounded frame size/queue.
  Disabled unless a key and `LEDGORA_CMC_WEBSOCKET=1` are set. Requires Startup+ per official docs.
- `server.py`: thin resource/tool registration; 62 tools. New tools: `get_preferences`,
  `set_preferences`, `market_stream_quote`.
- `.env.example`, README, frozen CMC contracts, capture/freeze helper, explicit dependencies and
  `uv.lock` updated. `scripts/create_client_key.py` writes a new private token file with exclusive
  creation and mode 0600, printing only the digest configuration. It never prints the token.
- `tests/test_http_transport.py`, `tests/smoke/test_m6_live.py`: real ASGI/MCP requests, local data
  isolation and credit controls, real TCP process/client tests, conditional paid checks.

## Authentication and ChatGPT

[OpenAI authentication documentation](https://developers.openai.com/plugins/build/auth)
currently states that ChatGPT cannot present custom API keys. Therefore bearer API-key mode
is appropriate for Claude Code and other header-capable clients; authenticated ChatGPT uses
OAuth mode instead. The server exposes protected-resource discovery and verifies tokens
against a configured external authorization server. It does not invent an OAuth login UI,
implement a password store, or claim that API keys alone are sufficient for ChatGPT.

The external issuer must support ChatGPT's authorization-code/PKCE flow and compatible client
registration (or configured client credentials), issue a token for the exact resource URL
`https://HOST/mcp`, grant the configured `ledgora` scope, and support authenticated introspection
returning `active`, `sub`, `exp`, `aud`, `scope`. If `iss` is returned, it must match the configured
issuer exactly, including any trailing slash. Configure client registration/callback URLs in
that issuer according to the client documentation. No machine-to-machine login is substituted.

Private HTTP state is keyed by stable configured user ID or issuer+OAuth subject, not a client
parameter or forwarded header. Key rotation under the same ID preserves that user's state;
OAuth subjects and API-key user IDs intentionally have separate namespaces. HTTP users do not
inherit the operator's existing local stdio wallets. The operator controls the shared database
and upstream provider credentials. This is application-level tenant isolation, not separate
host administration/security boundaries.

Run behind HTTPS, preserving the public Host header. Keep the listener private/loopback when
using a local reverse proxy. The deployment defaults to one worker. Runtimes and provider
clients remain open across stateless requests and shut down with the owning background task;
AnyIO task-group cancel scopes never cross request/lifespan tasks. Active HTTP users are capped
(default 64) for the process lifetime; capacity refusal is explicit and no unbounded pool is
created. Increase the limit deliberately for a larger deployment.

## CMC WebSocket budget qualification

Official sources:

- [WebSocket overview](https://coinmarketcap.com/api/documentation/pro-api-websocket/overview)
- [Quote channel schema](https://coinmarketcap.com/api/documentation/pro-api-websocket/cryptocurrency)

CMC documents Startup+ and 0.025 credits per received message. A bounded stream first syncs
account usage, obtains a shared 35-second lease and reserves a conservative 10-credit envelope.
The reservation is retained even after an error/disconnect; the result marks
`credits_estimated=true`. This is deliberately conservative local budget accounting, not a
provider-reported actual charge. No persistent background stream, automatic reconnect,
trading, order endpoint, gap filling or inferred missing quote is added. Actual billing and
payload behavior need the paid-key live test. Do not treat this unverified estimate as a
provider guarantee about maximum billing or update frequency.

## Verification

The actual process test launches `python -m ledgora_mcp.server --http` on an ephemeral loopback
port, uses the real MCP Streamable HTTP client over TCP, discovers all 62 tools, rejects missing
credentials, saves/reloads Alice's wallet and CAD preference through reconnects, verifies Bob
sees neither, and checks captured process logs contain neither generated client credential.
The test terminates the process afterward; no server is left listening by the test.

Offline tests exercise the real ASGI application and MCP protocol in process, missing/wrong
keys, unsafe Host/Origin, query credentials, oversized requests, strict HTTP settings,
key-to-user mapping, adversarial OAuth claims, wallet/label/cursor/preference isolation,
shared atomic budget/stream leases and no-key paid-feature refusal. They make no external
network calls and use no HTTP/WebSocket mocks. OAuth claim examples are explicit local
validation inputs, not simulated successful authorization-server responses.

Current checks: **240 offline tests passed, 58 deselected**. Real M6 transport: **1 passed,
2 skipped** (CMC FX and CMC WebSocket await keys). Ruff, format check, strict mypy (62 source files), locked offline uv sync and
wheel/source-distribution builds pass. Earlier stdio and M0–M5 tests remain in the default suite.

Run:

```sh
uv run ruff check .
uv run ruff format --check .
uv run mypy --strict src/
uv run pytest
RUN_LIVE_M6=1 uv run --env-file .env pytest -m m6 tests/smoke/test_m6_live.py
```

Still pending: actual external OAuth introspection/login and token renewal, deployed HTTPS
reverse proxy, ChatGPT/Claude remote account connection, CMC FX/paid WebSocket verification,
and all previously documented keyed-provider checks. No public deployment or marketplace
submission is claimed. These require the user's hosting/identity configuration and keys.
