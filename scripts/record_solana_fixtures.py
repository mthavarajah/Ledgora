"""Capture actual Solana RPC reads, never replayed as a fake HTTP backend."""

import argparse
import asyncio
import json
from pathlib import Path

from ledgora_mcp.config import Settings
from ledgora_mcp.json_types import obj, records, text
from ledgora_mcp.providers.solana_rpc import TOKEN_2022_PROGRAM, TOKEN_PROGRAM, SolanaRPC
from ledgora_mcp.store import Store


async def record(account: str | None, mint: str, output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    async with Store(":memory:") as store:
        rpc = SolanaRPC(Settings.from_env(), store)

        async def capture(name: str, method: str, address: str | None = None, **kwargs):
            result = await rpc.read(method, address, **kwargs)
            (output / f"{name}.json").write_text(
                json.dumps(
                    {
                        "request": {"method": method, "address": address, **kwargs},
                        "provenance": result.provenance.model_dump(mode="json"),
                        "data": result.data,
                    },
                    indent=2,
                )
                + "\n"
            )
            print(f"Recorded {name}", flush=True)
            return result.data

        try:
            if account is None:
                holders = await capture("holders", "getTokenLargestAccounts", mint)
                token_account = text(records(obj(holders)["value"])[0]["address"])
                info = await capture("holder_account", "getAccountInfo", token_account)
                account = text(
                    obj(obj(obj(obj(info)["value"])["data"])["parsed"])["info"].get("owner")
                )
            print(f"Public account: {account}", flush=True)
            await capture("balance", "getBalance", account)
            for name, program in (("tokens", TOKEN_PROGRAM), ("tokens2022", TOKEN_2022_PROGRAM)):
                await capture(name, "getTokenAccountsByOwner", account, program=program)
            await capture("supply", "getTokenSupply", mint)
            await capture("mint", "getAccountInfo", mint)
            slot = await capture("slot", "getSlot")
            await capture("block_time", "getBlockTime", slot=slot)
            signatures = await capture("signatures", "getSignaturesForAddress", account, limit=4)
            for i, row in enumerate(records(signatures)):
                await capture(f"transaction_{i}", "getTransaction", text(row["signature"]))
            signatures = await capture(
                "signatures2022", "getSignaturesForAddress", TOKEN_2022_PROGRAM, limit=4
            )
            for i, row in enumerate(records(signatures)):
                await capture(f"transaction2022_{i}", "getTransaction", text(row["signature"]))
        finally:
            await rpc.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--account", help="Public account; otherwise discover a top token account owner"
    )
    parser.add_argument("--mint", default="So11111111111111111111111111111111111111112")
    parser.add_argument("--output", type=Path, default=Path("tests/fixtures/solana"))
    args = parser.parse_args()
    asyncio.run(record(args.account, args.mint, args.output))
