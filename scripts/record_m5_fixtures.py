"""Capture real source-verification reads on Avalanche; never simulate HTTP."""

import argparse
import asyncio
import json
from pathlib import Path

from ledgora_mcp.chains import resolve_chain
from ledgora_mcp.config import Settings
from ledgora_mcp.providers.etherscan_compat import EvmRouter
from ledgora_mcp.services.activity_safety import verified_source
from ledgora_mcp.store import Store


async def record(tokens: list[str], output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    async with Store(":memory:") as store:
        router = EvmRouter(Settings.from_env(), store)
        try:
            for i, token in enumerate(tokens):
                result = await router.fetch(
                    resolve_chain("avalanche"), "contract", "getsourcecode", {"address": token}
                )
                (output / f"source_verification_{i}.json").write_text(
                    json.dumps(
                        {
                            "data": result.data,
                            "provenance": result.provenance.model_dump(mode="json"),
                            "request": {"address": token},
                        },
                        indent=2,
                    )
                    + "\n"
                )
                print("Recorded verification status:", verified_source(result.data), flush=True)
        finally:
            await router.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--token", action="append", required=True)
    parser.add_argument("--output", type=Path, default=Path("tests/fixtures/routescan"))
    args = parser.parse_args()
    asyncio.run(record(args.token, args.output))
