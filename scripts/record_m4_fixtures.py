"""Record live read-only M4 endpoints; unavailable keyed paths are never fabricated."""

import argparse
import asyncio
import json
from pathlib import Path

from ledgora_mcp.config import Settings
from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import obj, records, text
from ledgora_mcp.providers.nearblocks import NearBlocks
from ledgora_mcp.providers.tronscan import Tronscan
from ledgora_mcp.store import Store


async def record(chain: str, account: str, token: str | None, output: Path) -> None:
    output = output / chain
    output.mkdir(parents=True, exist_ok=True)
    async with Store(":memory:") as store:
        settings = Settings.from_env()
        client = {
            "near": lambda: NearBlocks(settings, store),
            "tron": lambda: Tronscan(settings, store),
        }[chain]()

        async def capture(name, operation, address=None, **kwargs):
            try:
                result = await client.read(operation, address, **kwargs)
            except ProviderError as e:
                print(name, "pending/failed:", e.code, flush=True)
                return None
            (output / (name + ".json")).write_text(
                json.dumps(
                    {
                        "request": {"operation": operation, "address": address, **kwargs},
                        "provenance": result.provenance.model_dump(mode="json"),
                        "data": result.data,
                    },
                    indent=2,
                )
                + "\n"
            )
            print("Recorded", chain, name, flush=True)
            return result.data

        try:
            await capture("account", "balance" if chain == "near" else "account", account)
            if chain == "near":
                await capture("holdings", "holdings", account, limit=3)
                await capture("fts", "fts", account, limit=3)
                data = await capture("receipts", "receipts", account, limit=3)
                if data and records(obj(data).get("data")):
                    hashed = text(records(obj(data).get("data"))[0].get("transaction_hash"))
                    for name, operation in [
                        ("transaction", "transaction"),
                        ("tree", "tree"),
                        ("txfts", "txfts"),
                    ]:
                        await capture(name, operation, tx_hash=hashed)
                if token:
                    await capture("token", "token", token)
                    await capture("holders", "holders", token, limit=3)
                await capture("block", "block")
            else:
                if settings.tronscan_api_key:
                    await capture("holdings", "holdings", account, limit=3)
                data = await capture("trx", "trx", account, limit=3)
                await capture("trc20", "trc20", account, limit=3)
                if data and records(obj(data).get("data")):
                    await capture(
                        "transaction",
                        "transaction",
                        tx_hash=text(records(obj(data).get("data"))[0].get("hash")),
                    )
                if token:
                    await capture("token", "token", token)
                    await capture("holders", "holders", token, limit=3)
                await capture("block", "block", limit=1)
        finally:
            await client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("chain", choices=["tron", "near"])
    parser.add_argument("--account", required=True)
    parser.add_argument("--token")
    parser.add_argument("--output", type=Path, default=Path("tests/fixtures"))
    args = parser.parse_args()
    asyncio.run(record(args.chain, args.account, args.token, args.output))
