import asyncio
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from ledgora_mcp.config import Settings
from ledgora_mcp.providers.defillama import DefiLlama
from ledgora_mcp.store import Store


async def main():
    output = Path("tests/fixtures/defillama")
    output.mkdir(parents=True, exist_ok=True)
    ts = int((datetime.now(UTC) - timedelta(days=7)).timestamp())
    cases = [
        ("chains", "/v2/chains", {}),
        ("protocols", "/protocols", {}),
        ("protocol", "/protocol/aave", {}),
        ("tvl", "/tvl/aave", {}),
        ("chain_history", "/v2/historicalChainTvl/Base", {}),
        ("global_history", "/v2/historicalChainTvl", {}),
        ("prices", "/prices/current/coingecko:ethereum,coingecko:usd-coin", {}),
        ("historical", "/prices/historical/" + str(ts) + "/coingecko:ethereum", {}),
        (
            "batch",
            "/batchHistorical",
            {"coins": json.dumps({"coingecko:ethereum": [ts, ts + 86400]})},
        ),
        ("chart", "/chart/coingecko:ethereum", {"start": ts, "span": 4, "period": "1d"}),
        ("percentage", "/percentage/coingecko:ethereum", {}),
        ("first", "/prices/first/coingecko:ethereum", {}),
        ("block", "/block/ethereum/" + str(ts), {}),
        ("stablecoins", "/stablecoins", {"includePrices": True}),
        ("stable_charts", "/stablecoincharts/all", {}),
        ("stable_chain", "/stablecoincharts/Ethereum", {}),
        ("stablecoin", "/stablecoin/1", {}),
        ("stable_chains", "/stablecoinchains", {}),
        ("stable_prices", "/stablecoinprices", {}),
        ("dexs", "/overview/dexs/Base", {}),
        ("dex_summary", "/summary/dexs/uniswap", {}),
        ("options", "/overview/options", {}),
        ("options_summary", "/summary/options/derive", {}),
        ("oi", "/overview/open-interest", {}),
        (
            "fees",
            "/overview/fees/Ethereum",
            {"dataType": "dailyFees", "excludeTotalDataChart": False},
        ),
        ("fees_summary", "/summary/fees/aave", {}),
    ]
    async with Store(":memory:") as store:
        client = DefiLlama(Settings(), store)
        try:
            for name, path, params in cases:
                try:
                    result = await client.query(path, params)
                    (output / (name + ".json")).write_text(
                        json.dumps(
                            {
                                "data": result.data,
                                "provenance": result.provenance.model_dump(mode="json"),
                                "request": {"path": path, "params": params},
                            },
                            separators=(",", ":"),
                        )
                        + "\n"
                    )
                    print(name, "OK", flush=True)
                except Exception as e:
                    print(name, type(e).__name__, str(e), flush=True)
        finally:
            await client.close()


asyncio.run(main())
