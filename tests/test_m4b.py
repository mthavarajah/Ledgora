"""Real-capture normalization and adversarial local controls; no HTTP simulation."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from ledgora_mcp.chains import CHAINS, resolve_chain
from ledgora_mcp.config import Settings
from ledgora_mcp.errors import ProviderError
from ledgora_mcp.models import Amount, Asset, Balance, DataReport, Provenance, RankedRow
from ledgora_mcp.normalize.defillama import quote, ranked, series, stablecoin_rows
from ledgora_mcp.providers.coinmarketcap import CoinMarketCap, estimate_credits
from ledgora_mcp.providers.defillama import DefiLlama
from ledgora_mcp.providers.market_contracts import contracts, endpoint, parameters
from ledgora_mcp.server import create_server
from ledgora_mcp.services.analytics import Reports, numeric
from ledgora_mcp.services.pricing import price_key, totals, value_at
from ledgora_mcp.store import Store

FIXTURES = Path(__file__).parent / "fixtures/defillama"


def capture(name):
    root = json.loads((FIXTURES / (name + ".json")).read_text())
    return root["data"], Provenance.model_validate(root["provenance"])


def test_actual_chain_names_and_native_ids_are_separate_namespaces():
    chains, _ = capture("chains")
    names = {c["name"]: c for c in chains}
    for chain in CHAINS:
        assert chain.defillama_name in names
        if chain.family != "hyperliquid":
            assert (
                chain.native_price_id
                == "coingecko:" + names[chain.defillama_name]["gasTokenGeckoId"]
            )
    identities, _ = capture("identities")
    for chain in CHAINS:
        assert chain.native_price_id in identities["coins"]
        if chain.defillama_key:
            assert any(k.startswith(chain.defillama_key + ":") for k in identities["coins"])
    assert resolve_chain("avalanche").defillama_key == "avax"
    assert resolve_chain("optimism").defillama_name == "OP Mainnet"
    assert (
        price_key(
            Asset(
                chain="hyperliquid",
                kind="other",
                id="perp-equity",
                symbol="USDC",
                name=None,
                decimals=6,
            )
        )
        is None
    )


def test_actual_prices_and_exact_usd_products():
    data, provenance = capture("prices")
    item = data["coins"]["coingecko:ethereum"]
    quoted = quote("coingecko:ethereum", item, provenance)
    assert quoted.price_usd == item["price"]
    valued = value_at("1.000000000000000001", item, "defillama")
    assert Decimal(valued.value) == Decimal(item["price"]) * Decimal("1.000000000000000001")
    assert valued.price_time == quoted.as_of
    assert valued.confidence is not None
    with pytest.raises(ProviderError):
        value_at("1", {"price": 1.0, "timestamp": 123}, "defillama")


def test_actual_tvl_and_stablecoin_metrics():
    data, provenance = capture("chain_history")
    end = provenance.fetched_at
    chart = series("tvl", "base", data, provenance, start=end - timedelta(days=7), end=end)
    assert chart.points and len(chart.points) <= 8
    assert all(isinstance(p.value, str) for p in chart.points)
    stable, _ = capture("stablecoins")
    rows, warnings = stablecoin_rows(stable["peggedAssets"])
    assert rows and any(r.get("market_cap_usd") for r in rows)
    missing, warnings = stablecoin_rows(
        [{"id": "adversarial", "pegType": "peggedUSD", "circulating": {"peggedUSD": "5"}}]
    )
    assert warnings and "market_cap_usd" not in missing[0]
    protocols, prov = capture("protocols")
    ordered = ranked(protocols, prov, sort_by="tvl")
    assert Decimal(ordered[0].metrics["tvl"]) >= Decimal(ordered[-1].metrics["tvl"])


async def test_credit_budget_atomic_across_connections_and_monthly_reset(tmp_path):
    path = tmp_path / "credits.db"
    async with Store(path) as left, Store(path) as right:
        await left.credit_floor("account", "2026-12", 80)
        calls = [
            left.reserve_credits("account", "2026-12", 5, 90),
            right.reserve_credits("account", "2026-12", 5, 90),
            left.reserve_credits("account", "2026-12", 5, 90),
        ]
        result = await asyncio.gather(*calls, return_exceptions=True)
        assert sum(isinstance(v, ProviderError) for v in result) == 1
        assert await left.credit_used("account", "2026-12") == 90
        await left.reconcile_credits("account", "2026-12", 5, 1)
        assert await right.credit_used("account", "2026-12") == 86
        # A stale remote response cannot lower concurrent/local reservations.
        await right.credit_floor("account", "2026-12", 20)
        assert await left.credit_used("account", "2026-12") == 86
        assert await right.reserve_credits("account", "2027-01", 1, 90) == 1
        assert await right.reserve_credits("account", "2026-12", 0, 1) == 86


async def test_snapshot_pagination_replays_without_provider_calls():
    _, prov = capture("prices")
    rows = [
        RankedRow(rank=i + 1, id=str(i), name=str(i), metrics={}, provenance=prov) for i in range(5)
    ]
    async with Store(":memory:") as store:
        pages = Reports(store)
        first = await pages.page(
            DataReport(entity="test", rows=rows, credits_used=1), "case", {}, 2
        )
        assert first.next_cursor and len(first.rows) == 2
        second = await pages.resume("case", {}, first.next_cursor, 2)
        replay = await pages.resume("case", {}, first.next_cursor, 2)
        assert second.rows == replay.rows and second.credits_used == 0
        assert [r.rank for r in second.rows] == [3, 4]
        with pytest.raises(ValueError):
            await pages.resume("case", {"filter": "different"}, first.next_cursor, 2)


def test_finite_market_reads_reject_urls_and_unknown_fields():
    for source, path in [
        ("defillama", "https://example.invalid/protocols"),
        ("defillama", "/api/../usage/secret"),
        ("coinmarketcap", "/v1/exchange/order"),
        ("coinmarketcap", "/v1/key/info?secret=x"),
    ]:
        with pytest.raises(ValueError):
            endpoint(source, path)
    _, spec = endpoint("coinmarketcap", "/v3/cryptocurrency/quotes/latest")
    with pytest.raises(ValueError):
        parameters(spec, {"X-CMC_PRO_API_KEY": "sentinel"})
    _, spec = endpoint("coinmarketcap", "/v1/altcoin-season-index/historical")
    with pytest.raises(ValueError):
        parameters(spec, {"timeframe": "all"})
    assert estimate_credits("/v1/key/info", {}) == 0
    assert estimate_credits("/v1/cryptocurrency/map", {}) == 0
    assert (
        estimate_credits("/v3/cryptocurrency/quotes/historical", {"id": "1,2", "count": 200}) == 4
    )


async def test_all_pro_routes_fail_locally_without_key():
    async with Store(":memory:") as store:
        client = DefiLlama(Settings(), store)
        try:
            tested = 0
            for path, spec in contracts("defillama").items():
                if isinstance(spec, dict) and spec.get("pro_only"):
                    concrete = path
                    import re

                    concrete = re.sub(r"\{metric\}", "fees", concrete)
                    concrete = re.sub(r"\{[^{}]+\}", "test", concrete)
                    with pytest.raises(ProviderError, match="Pro-only"):
                        await client.query(concrete)
                    tested += 1
            assert tested > 50
        finally:
            await client.close()


async def test_mcp_pro_tools_and_provider_status_need_no_keys_or_network(tmp_path):
    app = create_server(Settings.from_env({"LEDGORA_DB": str(tmp_path / "m4b.db")}))
    tools = [
        "defi_yields",
        "defi_borrow_rates",
        "lst_rates",
        "perp_funding_rates",
        "token_unlocks",
        "protocol_treasury",
        "defi_hacks",
        "defi_raises",
        "etf_flows",
        "rwa_overview",
        "defi_metric",
    ]
    async with create_connected_server_and_client_session(app) as session:
        for name in tools:
            params = (
                {"protocol": "aave"}
                if name == "protocol_treasury"
                else {"metric": "fees"}
                if name == "defi_metric"
                else {}
            )
            result = await session.call_tool(name, params)
            assert not result.isError, (name, result.content)
            assert json.loads(result.content[0].text)["error"] == "unsupported_on_current_plan"
        result = await session.call_tool("get_provider_status", {})
        output = DataReport.model_validate_json(result.content[0].text)
        assert output.credits_used == 0 and output.credit_budget_used == 0


async def test_cmc_budget_rejects_before_network_and_rejects_bad_requests():
    async with Store(":memory:") as store:
        client = CoinMarketCap(Settings(cmc_monthly_credit_cap=1), store)
        try:
            with pytest.raises(ProviderError) as error:
                await client.query("/v3/cryptocurrency/quotes/latest", {"id": "1027"})
            assert error.value.code == "credit_budget_exhausted"
            for params in [
                {"id": "1", "convert": "USD,EUR"},
                {"id": "1", "limit": 201},
                {"id": "1", "url": "https://example.invalid"},
            ]:
                with pytest.raises(ValueError):
                    await client.query("/v3/cryptocurrency/quotes/latest", params)
        finally:
            await client.close()


def test_numeric_normalization_rejects_float_money_and_labels_page_totals():
    assert numeric({"usd": 1.5, "quoted": "1.5000000000001", "nested": {"amount": "3"}}) == {
        "quoted": "1.5000000000001",
        "nested.amount": "3",
    }
    _, prov = capture("prices")
    balance = Balance(
        chain="ethereum",
        wallet="public",
        wallet_label=None,
        asset=Asset(
            chain="ethereum", kind="native", id="native", symbol="ETH", name=None, decimals=18
        ),
        amount=Amount.from_raw("1", 18),
        as_of=datetime.now(UTC),
        block=None,
        value=None,
        provenance=prov,
    )
    result = totals([balance], more=True, warnings=[])
    assert result.total == "0" and result.unpriced_items == 1
    assert not result.complete and result.scope == "page"


def test_balance_totals_accumulate_without_recounting_previous_pages():
    data, prov = capture("prices")
    asset = Asset(
        chain="ethereum", kind="native", id="native", symbol="ETH", name=None, decimals=18
    )
    item = Balance(
        chain="ethereum",
        wallet="public",
        wallet_label=None,
        asset=asset,
        amount=Amount.from_raw("1000000000000000000", 18),
        as_of=datetime.now(UTC),
        block=None,
        value=value_at("1", data["coins"]["coingecko:ethereum"], "defillama"),
        provenance=prov,
    )
    first = totals([item], more=True, warnings=[], cumulative=True)
    second = totals([item], more=False, warnings=[], previous=first, cumulative=True)
    assert first.total == item.value.value
    assert Decimal(second.total) == Decimal(item.value.value) * 2
    assert second.complete and second.priced_items == 2 and second.scope == "query_so_far"
    assert first.priced_items == 1


async def test_keyless_disallowed_cmc_reads_do_not_use_network():
    async with Store(":memory:") as store:
        client = CoinMarketCap(Settings(), store)
        try:
            with pytest.raises(ProviderError) as error:
                await client.query("/v1/key/info")
            assert error.value.code == "unsupported_on_current_plan"
        finally:
            await client.close()


def test_hypercore_usdc_uses_verified_identity_not_display_symbol():
    from ledgora_mcp.normalize.hyperliquid import spot_assets
    from ledgora_mcp.services.pricing import HL_USDC

    captured = json.loads(
        (Path(__file__).parent / "fixtures/hyperliquid/spotMeta.json").read_text()
    )
    catalog = spot_assets(captured["data"])
    assert catalog[0].id == HL_USDC
    assert price_key(catalog[0]) == "coingecko:usd-coin"
    impostor = catalog[0].model_copy(update={"id": "0x" + "11" * 16})
    assert impostor.symbol == "USDC" and price_key(impostor) is None
