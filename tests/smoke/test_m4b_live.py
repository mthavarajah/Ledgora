"""Actual DeFi and pricing requests; CMC/Pro verification requires configured keys."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from ledgora_mcp.config import Settings
from ledgora_mcp.models import Balance, DataReport, Page
from ledgora_mcp.server import create_server

pytestmark = [pytest.mark.live, pytest.mark.m4b]


async def call(session, name, arguments):
    result = await session.call_tool(name, arguments)
    assert not result.isError, (name, result.content)
    data = json.loads(result.content[0].text)
    assert "error" not in data, (name, data)
    return data


async def test_public_defi_tools_and_raw_real_api(tmp_path):
    app = create_server(replace(Settings.from_env(), db_path=tmp_path / "defi-live.db"))
    async with create_connected_server_and_client_session(app) as session:
        assert len((await session.list_tools()).tools) == 67
        first = DataReport.model_validate(
            await call(session, "defi_protocols", {"chain": "base", "limit": 2})
        )
        assert first.rows and first.next_cursor
        again = DataReport.model_validate(
            await call(
                session,
                "defi_protocols",
                {"chain": "base", "limit": 2, "cursor": first.next_cursor},
            )
        )
        assert again.rows and again.rows[0].rank == 3
        cases = [
            ("defi_protocol", {"protocol": "aave"}),
            ("defi_chains", {"limit": 5}),
            ("defi_chain_tvl", {"chain": "base", "start": "7d"}),
            ("defi_volumes", {"kind": "dexs", "chain": "base"}),
            ("defi_volumes", {"kind": "options"}),
            ("defi_volumes", {"kind": "open-interest"}),
            ("defi_fees", {"protocol": "aave", "start": "7d", "data_type": "dailyRevenue"}),
            ("stablecoins", {"chain": "ethereum", "stablecoin": "1", "start": "7d"}),
            (
                "token_price",
                {
                    "tokens": [
                        {"chain": "ethereum", "address": "native"},
                        {"chain": "avalanche", "address": "native"},
                    ]
                },
            ),
            ("token_price", {"tokens": ["coingecko:ethereum"], "at": "7d"}),
            ("token_price_chart", {"token": "coingecko:ethereum", "start": "7d"}),
            ("block_at_time", {"chain": "ethereum", "time": "7d"}),
            ("raw_query", {"chain": "defillama", "operation": "/tvl/aave", "params": {}}),
        ]
        for name, args in cases:
            data = await call(session, name, args)
            if name not in {"block_at_time", "raw_query"}:
                output = DataReport.model_validate(data)
                assert output.provenance
                assert (
                    output.rows
                    or output.quotes
                    or any(s.points for s in output.series)
                    or output.statistics
                ), (name, output)


async def test_live_balance_and_historical_activity_valuation(tmp_path):
    app = create_server(replace(Settings.from_env(), db_path=tmp_path / "value-live.db"))
    capture = json.loads(
        (
            __import__("pathlib").Path(__file__).parents[1] / "fixtures/routescan/tokentx.json"
        ).read_text()
    )
    address = capture["data"][0]["to"]
    async with create_connected_server_and_client_session(app) as session:
        output = Page[Balance].model_validate(
            await call(
                session,
                "get_balances",
                {"wallet": address, "chains": ["avalanche"], "limit": 2, "value": True},
            )
        )
        assert output.items and output.items[0].value
        assert output.totals and output.totals.priced_items
        # Exercise a one-ETH valuation vector against the actual historical pricing API.
    from ledgora_mcp.models import Activity, Amount, Asset, Provenance
    from ledgora_mcp.providers.coinmarketcap import CoinMarketCap
    from ledgora_mcp.providers.defillama import DefiLlama
    from ledgora_mcp.services.market import MarketService
    from ledgora_mcp.services.pricing import PricingService
    from ledgora_mcp.store import Store

    when = datetime.now(UTC) - timedelta(days=7)
    async with Store(":memory:") as store:
        settings = Settings.from_env()
        defi, cmc = DefiLlama(settings, store), CoinMarketCap(settings, store)
        try:
            pricing = PricingService(settings, defi, MarketService(cmc, store))
            row = Activity(
                id="pricing-live",
                chain="ethereum",
                time=when,
                block=None,
                tx_hash=None,
                type="transfer_in",
                wallet=address,
                wallet_label=None,
                counterparty=None,
                counterparty_label=None,
                asset=Asset(
                    chain="ethereum",
                    kind="native",
                    id="native",
                    symbol="ETH",
                    name=None,
                    decimals=18,
                ),
                amount=Amount.from_raw("1000000000000000000", 18),
                fee=None,
                status="success",
                is_internal=False,
                details={},
                provenance=Provenance.model_validate(capture["provenance"]),
            )
            warnings = await pricing.apply([row], historical=True)
            assert row.value, warnings
            assert abs((row.value.price_time - when).total_seconds()) <= 3600
            assert row.value.confidence is not None
        finally:
            await defi.close()
            await cmc.close()


async def test_cmc_keyed_access_when_configured(tmp_path):
    settings = Settings.from_env()
    if not settings.cmc_api_key:
        pytest.skip("CMC_API_KEY will be supplied at the end; no simulated API responses")
    app = create_server(replace(settings, db_path=tmp_path / "cmc-live.db"))
    async with create_connected_server_and_client_session(app) as session:
        usage = await call(session, "get_provider_status", {})
        assert not usage["warnings"], usage
        quote = await call(session, "market_quote", {"assets": ["1027"]})
        assert quote["quotes"][0]["price_usd"]
        assert quote["credit_budget_used"] is not None


async def test_live_chain_names_fetch_once():
    from ledgora_mcp.chains import CHAINS
    from ledgora_mcp.providers.defillama import DefiLlama
    from ledgora_mcp.store import Store

    async with Store(":memory:") as store:
        client = DefiLlama(Settings.from_env(), store)
        try:
            result = await client.query("/v2/chains")
            names = {row["name"] for row in result.data}
            assert {chain.defillama_name for chain in CHAINS} <= names
        finally:
            await client.close()


async def test_defillama_pro_tools_when_configured(tmp_path):
    settings = Settings.from_env()
    if not settings.defillama_api_key:
        pytest.skip("DEFILLAMA_API_KEY will be supplied at the end; no simulated Pro responses")
    app = create_server(replace(settings, db_path=tmp_path / "pro-live.db"))
    async with create_connected_server_and_client_session(app) as session:
        for name, args in [
            ("defi_yields", {}),
            ("defi_borrow_rates", {}),
            ("lst_rates", {}),
            ("perp_funding_rates", {}),
            ("token_unlocks", {}),
            ("protocol_treasury", {"protocol": "aave"}),
            ("defi_hacks", {}),
            ("defi_raises", {}),
            ("etf_flows", {}),
            ("rwa_overview", {}),
            ("defi_metric", {"metric": "fees"}),
        ]:
            output = await call(session, name, {**args, "limit": 5})
            assert output["provenance"]
