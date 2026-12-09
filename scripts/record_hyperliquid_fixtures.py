"""Record actual read API responses; never fabricate or replay an HTTP response."""

import argparse
import asyncio
import json
from pathlib import Path

from ledgora_mcp.providers.hyperliquid import HyperliquidClient
from ledgora_mcp.services.hyperliquid import time_range
from ledgora_mcp.store import Store


async def record(account: str, ledger_account: str, output: Path, start: str) -> None:
    output.mkdir(parents=True, exist_ok=True)
    since, until = time_range(start, None)
    async with Store(":memory:") as store:
        client = HyperliquidClient(store)
        try:
            calls = [
                (operation, {"user": account})
                for operation in (
                    "clearinghouseState",
                    "spotClearinghouseState",
                    "userAbstraction",
                    "frontendOpenOrders",
                )
            ]
            calls += [
                (
                    operation,
                    {
                        "user": ledger_account
                        if operation == "userNonFundingLedgerUpdates"
                        else account,
                        "startTime": since,
                        "endTime": until,
                    },
                )
                for operation in ("userFillsByTime", "userFunding", "userNonFundingLedgerUpdates")
            ]
            calls += [
                ("spotMeta", {}),
                ("metaAndAssetCtxs", {}),
                ("l2Book", {"coin": "BTC"}),
                (
                    "fundingHistory",
                    {"coin": "BTC", "startTime": until - 86400000, "endTime": until},
                ),
            ]
            for operation, params in calls:
                response = await client.query(operation, params)
                data = response.data
                count = len(data) if isinstance(data, list) else None
                # Retain a small, unmodified subset of long event lists; metadata stays whole.
                if isinstance(data, list) and operation not in {"metaAndAssetCtxs"}:
                    data = data[:100]
                envelope = {
                    "data": data,
                    "provenance": response.provenance.model_dump(mode="json"),
                    "request": params,
                    "original_count": count,
                    "sampled": count is not None and count > 100,
                }
                (output / f"{operation}.json").write_text(json.dumps(envelope, indent=2) + "\n")
                print(
                    f"Recorded {operation}: {count if count is not None else 'object'}", flush=True
                )
            response = await client.query("userDetails", {"user": account}, explorer=True)
            (output / "userDetails.json").write_text(
                json.dumps(
                    {
                        "data": response.data,
                        "request": {"user": account},
                        "provenance": response.provenance.model_dump(mode="json"),
                    },
                    indent=2,
                )
                + "\n"
            )
            print("Recorded userDetails", flush=True)
        finally:
            await client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", required=True)
    parser.add_argument("--ledger-account")
    parser.add_argument("--output", type=Path, default=Path("tests/fixtures/hyperliquid"))
    parser.add_argument("--start", default="1d")
    args = parser.parse_args()
    asyncio.run(record(args.account, args.ledger_account or args.account, args.output, args.start))
