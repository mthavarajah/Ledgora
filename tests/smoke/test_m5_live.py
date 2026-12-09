"""Live raw-query reads across implemented families, plus real verification/cache checks."""

import json
import os
from dataclasses import replace

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from ledgora_mcp.chains import resolve_chain
from ledgora_mcp.config import Settings
from ledgora_mcp.models import RawQueryResult
from ledgora_mcp.normalize.evm import SourceRow, normalize_activity
from ledgora_mcp.providers.etherscan_compat import EvmRouter
from ledgora_mcp.server import create_server
from ledgora_mcp.services.activity_safety import ActivitySafety
from ledgora_mcp.services.raw import MAX_RAW_BYTES
from ledgora_mcp.store import Store

pytestmark = [pytest.mark.live, pytest.mark.m5]


async def test_raw_reads_through_mcp_real_apis(tmp_path):
    addresses = json.loads(os.getenv("SMOKE_ADDRESSES", "{}"))
    tokens = json.loads(os.getenv("M4_SMOKE_TOKENS", "{}"))
    app = create_server(
        replace(Settings.from_env(), db_path=tmp_path / "raw-live.db", log_level="WARNING")
    )
    calls = [
        ("solana", "getSlot", {}),
        ("hyperliquid", "info/l2Book", {"coin": "BTC"}),
        ("near", "block", {}),
    ]
    if addresses.get("avalanche"):
        calls.append(("avalanche", "account/balance", {"address": addresses["avalanche"]}))
    if tokens.get("tron"):
        calls.append(("tron", "token", {"address": tokens["tron"]}))
    async with create_connected_server_and_client_session(app) as session:
        tools = {t.name: t for t in (await session.list_tools()).tools}
        assert len(tools) == 67 and tools["raw_query"].annotations.readOnlyHint
        for chain, operation, params in calls:
            result = await session.call_tool(
                "raw_query", {"chain": chain, "operation": operation, "params": params}
            )
            assert not result.isError, result.content
            output = RawQueryResult.model_validate_json(result.content[0].text)
            assert output.chain == chain and output.operation == operation
            assert len(output.model_dump_json().encode()) <= MAX_RAW_BYTES
            assert output.data is not None and output.provenance.provider
            assert output.warnings


async def test_actual_source_verification_is_reused_from_private_cache(tmp_path):
    from pathlib import Path

    from ledgora_mcp.models import Provenance

    capture = json.loads(
        (Path(__file__).parents[1] / "fixtures/routescan/tokentx.json").read_text()
    )
    source = capture["data"][0]
    # Verification sends only the public token contract, never a saved-wallet list.
    address = source["to"].lower()
    async with Store(tmp_path / "verify.db") as store:
        router = EvmRouter(Settings.from_env(), store)
        try:
            rows = normalize_activity(
                resolve_chain("avalanche"),
                address,
                None,
                [SourceRow("tokentx", source, Provenance.model_validate(capture["provenance"]))],
                {},
                set(),
            )
            assert rows
            warnings = await ActivitySafety(store, router).apply(rows)
            assert not any("verification unavailable" in w for w in warnings), warnings
            assert all(
                r.details.get("contract_verification") in {"verified", "unverified"} for r in rows
            )
            # Reuse real captured verification without a second provider request.
            again = ActivitySafety(store, None)
            await again.apply(rows)
            assert all(
                r.details.get("contract_verification") in {"verified", "unverified"} for r in rows
            )
        finally:
            await router.close()
