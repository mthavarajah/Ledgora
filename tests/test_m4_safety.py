"""Read allowlists reject writes and invalid addresses before network access."""

import pytest

from ledgora_mcp.config import Settings
from ledgora_mcp.errors import ProviderError
from ledgora_mcp.providers.nearblocks import NearBlocks
from ledgora_mcp.providers.tronscan import Tronscan
from ledgora_mcp.services.asset_ids import supports_asset
from ledgora_mcp.store import Store


@pytest.mark.parametrize("family", ["tron", "near"])
@pytest.mark.parametrize(
    "operation", ["sendTransaction", "broadcast", "verifyContract", "exchange"]
)
async def test_write_operations_are_not_reachable(family, operation):
    async with Store(":memory:") as store:
        client = {
            "tron": lambda: Tronscan(Settings.from_env({}), store),
            "near": lambda: NearBlocks(Settings.from_env({}), store),
        }[family]()
        try:
            with pytest.raises(ValueError):
                await client.read(operation, "invalid")
        finally:
            await client.close()


@pytest.mark.parametrize("family", ["tron", "near"])
async def test_invalid_address_before_http(family):
    async with Store(":memory:") as store:
        client = {
            "tron": lambda: Tronscan(Settings.from_env({}), store),
            "near": lambda: NearBlocks(Settings.from_env({}), store),
        }[family]()
        try:
            with pytest.raises(ValueError):
                await client.read("account", "../not-an-address")
        finally:
            await client.close()


@pytest.mark.parametrize("operation", ["account", "holdings", "transactions"])
async def test_tron_authenticated_reads_wait_for_key_offline(operation):
    async with Store(":memory:") as store:
        client = Tronscan(Settings.from_env({}), store)
        try:
            with pytest.raises(ProviderError, match="TRONSCAN_API_KEY"):
                await client.read(operation, "TU3kjFuhtEo42tsCBtfYUAZxoqQ4yuSLQ5")
        finally:
            await client.close()


def test_mixed_family_asset_identity_is_case_sensitive():
    assert supports_asset("near", "wrap.near")
    assert not supports_asset("tron", "wrap.near")
    assert not supports_asset("ethereum", "wrap.near")
