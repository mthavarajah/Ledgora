"""Opt-in EVM smoke tests. Read addresses/keys only from process environment."""

import json
import os

import pytest

from ledgora_mcp.chains import resolve_chain
from ledgora_mcp.config import Settings
from ledgora_mcp.http import configure_logging
from ledgora_mcp.models import Page
from ledgora_mcp.providers.etherscan_compat import EvmRouter
from ledgora_mcp.services.activity import ActivityService
from ledgora_mcp.services.balances import BalanceService
from ledgora_mcp.services.tokens import TokenService
from ledgora_mcp.store import Store


@pytest.mark.live
async def test_configured_evm_balance_and_activity():
    configured = json.loads(os.environ.get("SMOKE_ADDRESSES", "{}"))
    if not configured:
        pytest.skip("Set SMOKE_ADDRESSES to a JSON chain-to-address mapping")
    settings = Settings.from_env()
    configure_logging(
        "WARNING",
        (settings.etherscan_api_key, settings.blockscout_api_key, settings.routescan_api_key),
    )
    async with Store(":memory:") as store:
        router = EvmRouter(settings, store)
        try:
            tokens = TokenService(router, store)
            balances = BalanceService(router, store, tokens)
            activity = ActivityService(router, store)
            tested = 0
            for name, address in configured.items():
                if resolve_chain(name).family != "evm":
                    continue
                tested += 1
                balance = await balances.get(address, [name], limit=1)
                assert isinstance(balance, Page) and balance.items, balance.warnings
                history = await activity.get(address, [name], start="7d", limit=1)
                assert isinstance(history, Page)
                assert not any(
                    "stream incomplete" in w or "unsupported_on_current_plan" in w
                    for w in history.warnings
                ), history.warnings
            assert tested, "No EVM chains were configured"
        finally:
            await router.close()
