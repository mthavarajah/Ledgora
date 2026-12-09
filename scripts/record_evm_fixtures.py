"""Explicit live recording of scrubbed public EVM responses; never run by pytest."""

import argparse
import asyncio
import json
import os
from pathlib import Path

from ledgora_mcp.chains import resolve_chain
from ledgora_mcp.providers.etherscan_compat import EtherscanCompat
from ledgora_mcp.safety import validate_address
from ledgora_mcp.store import Store


async def record(destination: Path, address: str) -> None:
    chain = resolve_chain("avalanche")
    validate_address(chain.key, address)
    destination.mkdir(parents=True, exist_ok=True)
    async with Store(":memory:") as store:
        client = EtherscanCompat("routescan", os.environ.get("ROUTESCAN_API_KEY", ""), store)
        try:
            for action in ("balance", "txlist", "tokentx"):
                params = (
                    {"address": address, "tag": "latest"}
                    if action == "balance"
                    else {
                        "address": address,
                        "page": "1",
                        "offset": "2",
                        "sort": "desc",
                        "startblock": "0",
                        "endblock": "999999999",
                    }
                )
                result = await client.query(chain, "account", action, params)
                serialized = json.dumps(
                    {"data": result.data, "provenance": result.provenance.model_dump(mode="json")},
                    indent=2,
                )
                secret = os.environ.get("ROUTESCAN_API_KEY", "")
                if secret:
                    serialized = serialized.replace(secret, "[REDACTED]")
                (destination / f"{action}.json").write_text(serialized + "\n")
                print(f"Recorded {action}")
        finally:
            await client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", type=Path, default=Path("tests/fixtures/routescan"))
    parser.add_argument(
        "--address",
        default="0x" + "0" * 40,
        help="public address to record (default: zero/burn address)",
    )
    arguments = parser.parse_args()
    asyncio.run(record(arguments.destination, arguments.address))
