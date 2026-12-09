"""Local rejection and snapshot checks; no HTTP mock or fabricated provider response."""

import json
from decimal import Decimal
from pathlib import Path

import pytest

from ledgora_mcp.normalize.hyperliquid import amount
from ledgora_mcp.providers.hyperliquid import HyperliquidClient
from ledgora_mcp.services.hyperliquid import HLListState, HyperliquidService
from ledgora_mcp.store import Store

ROOT = Path(__file__).parent / "fixtures/hyperliquid"
ACCOUNT = json.loads((ROOT / "clearinghouseState.json").read_text())["request"]["user"]


@pytest.mark.parametrize(
    "operation,params,explorer",
    [
        ("order", {"user": ACCOUNT}, False),
        ("spotSend", {"user": ACCOUNT}, False),
        ("clearinghouseState", {"user": ACCOUNT, "type": "order"}, False),
        ("clearinghouseState", {"user": "invalid"}, False),
        ("txDetails", {"hash": "invalid"}, True),
        ("blockDetails", {"height": -1}, True),
        ("blockDetails", {}, True),
        ("userFunding", {"user": ACCOUNT}, False),
        ("userFunding", {"user": ACCOUNT, "startTime": 1.5}, False),
        ("l2Book", {}, False),
    ],
)
async def test_write_and_invalid_read_inputs_stop_before_network(operation, params, explorer):
    async with Store(":memory:") as store:
        client = HyperliquidClient(store)
        try:
            with pytest.raises(ValueError):
                await client.query(operation, params, explorer=explorer)
        finally:
            await client.close()


async def test_real_order_snapshot_is_shared_across_pages():
    rows = json.loads((ROOT / "frontendOpenOrders.json").read_text())["data"]
    assert len(rows) >= 6
    async with Store(":memory:") as store:
        client = HyperliquidClient(store)
        try:
            service = HyperliquidService(client, store)
            state = HLListState(targets=[], ready=rows)
            first = await service._list_page("snapshot-check", "same-query", state, 3)
            assert first.items == rows[:3]
            loaded = await service._list_state(
                "snapshot-check", "same-query", ACCOUNT, first.next_cursor
            )
            second = await service._list_page("snapshot-check", "same-query", loaded, 3)
            assert second.items == rows[3:6]
            async with store.connection.execute(
                "SELECT COUNT(*) FROM http_cache WHERE cache_key LIKE 'hl-list:%'"
            ) as cursor:
                assert (await cursor.fetchone())[0] == 1
            with pytest.raises(ValueError):
                await service._list_state(
                    "snapshot-check", "changed-query", ACCOUNT, first.next_cursor
                )
        finally:
            await client.close()


def test_signed_zero_and_redundant_precision_are_exact():
    assert amount(Decimal("-0.0"), 6).raw == "0"
    assert amount(Decimal("1.230000000"), 8).value == "1.23000000"
