"""Actual in-process ASGI/MCP requests; no provider HTTP simulation."""

import hashlib
import json
import secrets
import time
from dataclasses import replace

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from ledgora_mcp.auth import Authenticator, oauth_principal
from ledgora_mcp.config import Settings
from ledgora_mcp.transport import create_http_app
from ledgora_mcp.transport_config import HTTPSettings


def config():
    keys = {user: secrets.token_urlsafe(32) for user in ["alice", "bob"]}
    settings = HTTPSettings.from_env(
        {
            "LEDGORA_HTTP_API_KEYS": json.dumps(
                {u: [hashlib.sha256(k.encode()).hexdigest()] for u, k in keys.items()}
            )
        }
    )
    return settings, keys


def payload(result):
    assert not result.isError, result.content
    return json.loads(result.content[0].text)


async def test_http_mcp_two_users_are_isolated_and_resources_stay_open(tmp_path):
    cfg, keys = config()
    saved = set()
    app = create_http_app(Settings(db_path=tmp_path / "http.db", pricing="off"), cfg)
    async with app.router.lifespan_context(app):
        for user in ["alice", "bob", "alice"]:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                headers={"Authorization": "Bearer " + keys[user]},
            ) as client:
                async with streamable_http_client(cfg.resource, http_client=client) as (
                    read,
                    write,
                    _,
                ):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        assert len((await session.list_tools()).tools) >= 59
                        wallets = payload(await session.call_tool("list_wallets", {}))
                        assert len(wallets["items"]) == (
                            1 if user == "alice" and user in saved else 0
                        )
                        if user == "alice":
                            payload(
                                await session.call_tool(
                                    "save_wallet", {"label": "private", "address": "0x" + "ab" * 20}
                                )
                            )
                            saved.add(user)


async def test_auth_host_origin_and_credential_rejection(tmp_path):
    cfg, keys = config()
    app = create_http_app(Settings(db_path=tmp_path / "http.db"), cfg)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=cfg.public_url
        ) as client:
            assert (await client.get("/healthz")).status_code == 200
            wrong_path = await client.post("/mcp/")
            assert wrong_path.status_code == 404 and "location" not in wrong_path.headers
            response = await client.post("/mcp")
            assert response.status_code == 401 and "Bearer" in response.headers["WWW-Authenticate"]
            for headers in [
                {"Authorization": "Bearer " + secrets.token_urlsafe(32)},
                {"Authorization": "Basic " + keys["alice"]},
            ]:
                assert (await client.post("/mcp", headers=headers)).status_code == 401
            headers = {"Authorization": "Bearer " + keys["alice"]}
            assert (
                await client.post("/mcp", headers={**headers, "Host": "evil.invalid"})
            ).status_code == 403
            assert (
                await client.post("/mcp", headers={**headers, "Origin": "https://evil.invalid"})
            ).status_code == 403
            assert (await client.post("/mcp?token=anything", headers=headers)).status_code == 400
            assert (
                await client.post("/mcp", headers={**headers, "Content-Length": "1048577"})
            ).status_code == 413


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"LEDGORA_HTTP_API_KEYS": "bad"},
        {"LEDGORA_HTTP_HOST": "0.0.0.0"},
        {"LEDGORA_HTTP_PUBLIC_URL": "http://example.com"},
        {"LEDGORA_HTTP_PUBLIC_URL": "https://example.com/mcp"},
        {"LEDGORA_OAUTH_ISSUER": "https://auth.example.com"},
    ],
)
def test_http_fails_closed_on_bad_configuration(env):
    with pytest.raises(ValueError):
        HTTPSettings.from_env(env)


async def test_key_rotation_and_oauth_resource_subject_scope_expiry():
    cfg, keys = config()
    auth = Authenticator(cfg)
    try:
        assert (await auth.authenticate(keys["alice"])).tenant == "key:alice"
        assert await auth.authenticate("short") is None
    finally:
        await auth.close()
    oauth = replace(cfg, public_url="https://ledgora.example", oauth_issuer="https://auth.example")
    data = {
        "active": True,
        "sub": "subject-a",
        "exp": int(time.time()) + 100,
        "aud": oauth.resource,
        "scope": "ledgora",
        "iss": oauth.oauth_issuer,
    }
    principal = oauth_principal(data, oauth, int(time.time()))
    assert principal and principal.tenant.startswith("oauth:")
    for field, value in [
        ("active", False),
        ("aud", "https://other.example/mcp"),
        ("scope", "unrelated"),
        ("exp", 0),
        ("iss", "https://evil.example"),
        ("sub", ""),
    ]:
        assert oauth_principal({**data, field: value}, oauth, int(time.time())) is None
    assert (
        oauth_principal({**data, "sub": "subject-b"}, oauth, int(time.time())).tenant
        != principal.tenant
    )


async def test_scoped_wallets_labels_cache_and_credits_share_only_budget(tmp_path):
    from ledgora_mcp.models import AddressLabel, Wallet
    from ledgora_mcp.services.evm_common import Cursors
    from ledgora_mcp.store import Store

    path = tmp_path / "scoped.db"
    async with (
        Store(path) as local,
        Store(path, "key:alice") as alice,
        Store(path, "key:bob") as bob,
    ):
        record = Wallet(
            label="only-alice", address="public", display_address="public", chains=["ethereum"]
        )
        await alice.save_wallet(record)
        await alice.label_address(AddressLabel(chain="ethereum", address="public", label="private"))
        await alice.set_currency("CAD")
        assert await bob.list_wallets() == [] and await local.list_wallets() == []
        assert await bob.get_label("ethereum", "public") is None
        assert await alice.get_label("ethereum", "public")
        assert await alice.get_currency() == "CAD" and await bob.get_currency() == "USD"
        token = await Cursors(alice).save("private", "query", {"only": "alice"})
        assert await Cursors(alice).load(token, "private", "query") == {"only": "alice"}
        with pytest.raises(ValueError):
            await Cursors(bob).load(token, "private", "query")
        await alice.reserve_credits("shared-provider", "2026-12", 10, 15)
        with pytest.raises(Exception) as error:
            await bob.reserve_credits("shared-provider", "2026-12", 10, 15)
        assert error.value.code == "credit_budget_exhausted"
        assert await bob.credit_used("shared-provider", "2026-12") == 10
        assert await alice.stream_lease("shared-provider", 100)
        assert not await bob.stream_lease("shared-provider", 101)
        lease = await bob.stream_lease("shared-provider", 136)
        assert lease
        await bob.release_stream("shared-provider", lease)
        assert await alice.stream_lease("shared-provider", 137)
        assert not (await bob.remove_wallet("only-alice")).removed
        assert (await alice.remove_wallet("only-alice")).removed


async def test_paid_m6_features_refuse_without_keys_no_network():
    from ledgora_mcp.errors import ProviderError
    from ledgora_mcp.providers.cmc_websocket import CMCStream
    from ledgora_mcp.providers.coinmarketcap import CoinMarketCap
    from ledgora_mcp.services.currency import CurrencyService
    from ledgora_mcp.store import Store

    async with Store(":memory:") as store:
        cmc = CoinMarketCap(Settings(), store)
        try:
            preferences = CurrencyService(cmc)
            assert (await preferences.set("cad")).currency == "CAD"
            with pytest.raises(ProviderError) as error:
                await preferences.convert("10", "CAD")
            assert error.value.code == "unsupported_on_current_plan"
            with pytest.raises(ProviderError) as error:
                await CMCStream(cmc).sample([1027], 1, 1)
            assert error.value.code == "unsupported_on_current_plan"
            with pytest.raises(ValueError):
                await CMCStream(cmc).sample([1027], 100, 1)
        finally:
            await cmc.close()


async def test_oauth_discovery_and_missing_token_challenge_do_not_call_issuer(tmp_path):
    cfg, _ = config()
    cfg = replace(
        cfg,
        public_url="https://ledgora.example",
        oauth_issuer="https://auth.example/",
        introspection_url="https://auth.example/introspect",
        oauth_client_id="test-client",
        oauth_client_secret="test-only-not-a-provider-key",
    )
    app = create_http_app(Settings(db_path=tmp_path / "oauth.db"), cfg)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=cfg.public_url
        ) as client:
            response = await client.get("/.well-known/oauth-protected-resource/mcp")
            assert response.status_code == 200
            assert response.json()["resource"] == cfg.resource
            assert response.json()["authorization_servers"] == ["https://auth.example/"]
            missing = await client.post("/mcp")
            assert missing.status_code == 401
            assert (
                'resource_metadata="https://ledgora.example/.well-known/oauth-protected-resource/mcp"'
                in missing.headers["www-authenticate"]
            )


async def test_concurrent_http_clients_do_not_share_saved_addresses(tmp_path):
    import asyncio

    cfg, keys = config()
    app = create_http_app(Settings(db_path=tmp_path / "concurrent.db", pricing="off"), cfg)

    async def use(user, address):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            headers={"Authorization": "Bearer " + keys[user]},
        ) as client:
            async with streamable_http_client(cfg.resource, http_client=client) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    await session.call_tool(
                        "save_wallet", {"label": "same-label", "address": address}
                    )
                    response = payload(await session.call_tool("list_wallets", {}))
                    assert [w["address"] for w in response["items"]] == [address]

    async with app.router.lifespan_context(app):
        await asyncio.gather(use("alice", "0x" + "ab" * 20), use("bob", "0x" + "cd" * 20))


def test_http_rejects_isolated_in_memory_credit_ledgers():
    from pathlib import Path

    cfg, _ = config()
    with pytest.raises(ValueError, match="persistent SQLite"):
        create_http_app(Settings(db_path=Path(":memory:")), cfg)
