import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from ledgora_mcp.config import Settings
from ledgora_mcp.providers.defillama import DefiLlama
from ledgora_mcp.store import Store


async def main():
    keys = [
        "coingecko:" + v
        for v in [
            "ethereum",
            "binancecoin",
            "polygon-ecosystem-token",
            "avalanche-2",
            "solana",
            "tron",
            "near",
            "usd-coin",
        ]
    ] + [
        "ethereum:0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48",
        "base:0x833589fcd6edb6e08f4c7c32d4f71b54bda02913",
        "arbitrum:0xaf88d065e77c8cc2239327c5edb3a432268e5831",
        "bsc:0x55d398326f99059ff775485246999027b3197955",
        "polygon:0x3c499c542cef5e3811e1192ce70d8cc03d5c3359",
        "avax:0xb97ef9ef8734c71904d8002f8b6bc66dd9c48a6e",
        "optimism:0x0b2c639c533813f4aa9d7837caf62653d097ff85",
        "solana:So11111111111111111111111111111111111111112",
        "tron:TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t",
        "near:wrap.near",
    ]
    async with Store(":memory:") as store:
        c = DefiLlama(Settings(), store)
        try:
            r = await c.query("/prices/current/" + ",".join(keys))
            Path("tests/fixtures/defillama/identities.json").write_text(
                json.dumps(
                    {
                        "data": r.data,
                        "provenance": r.provenance.model_dump(mode="json"),
                        "requested_keys": keys,
                    },
                    indent=2,
                )
                + "\n"
            )
            print("Missing", [k for k in keys if k not in r.data["coins"]])
            import time

            r = await c.query(
                "/chart/coingecko:ethereum",
                {"start": int(time.time()) - 7 * 86400, "span": 4, "period": "1d"},
            )
            Path("tests/fixtures/defillama/chart.json").write_text(
                json.dumps(
                    {"data": r.data, "provenance": r.provenance.model_dump(mode="json")}, indent=2
                )
                + "\n"
            )
            print("chart OK")
        finally:
            await c.close()


asyncio.run(main())
