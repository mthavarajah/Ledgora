"""Removed chains fail locally; legacy saved records never trigger provider calls."""

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from ledgora_mcp.chains import CHAINS, resolve_chain
from ledgora_mcp.config import Settings
from ledgora_mcp.models import Wallet
from ledgora_mcp.server import create_server
from ledgora_mcp.services.asset_ids import validate_asset
from ledgora_mcp.services.evm_common import label_maps, resolve_targets
from ledgora_mcp.store import Store


@pytest.mark.parametrize("name", ["xrpl", "xrp", "ripple", "XRPL"])
def test_retired_chain_aliases_are_rejected(name):
    assert len(CHAINS) == 11
    with pytest.raises(ValueError, match="Unknown chain"):
        resolve_chain(name)
    with pytest.raises(ValueError, match="Unknown chain"):
        validate_asset(name, "native")


async def test_legacy_records_are_retained_and_skipped_without_network(tmp_path):
    settings = Settings(db_path=tmp_path / "legacy.db")
    async with Store(settings.db_path) as store:
        await store.save_wallet(
            Wallet(
                label="retired",
                address="rHb9CJAWyB4rj91VRWn96DkukG4bwdtyTh",
                display_address="legacy",
                chains=["xrpl"],
            )
        )
        targets, warnings = await resolve_targets(store, "all", None)
        assert targets == [] and any("unsupported saved chain" in w for w in warnings)
        assert (await store.list_wallets())[0].label == "retired"
        assert await label_maps(store, resolve_chain("ethereum")) == ({}, set())
    async with create_connected_server_and_client_session(create_server(settings)) as session:
        for name, arguments in [
            (
                "save_wallet",
                {
                    "label": "blocked",
                    "address": "rHb9CJAWyB4rj91VRWn96DkukG4bwdtyTh",
                    "chains": ["xrpl"],
                },
            ),
            ("get_balances", {"wallet": "retired", "chains": ["xrpl"]}),
            ("get_chain_status", {"chain": "xrpl"}),
            ("get_token_info", {"chain": "xrp", "token": "native"}),
            ("raw_query", {"chain": "xrpl", "operation": "fee", "params": {}}),
        ]:
            assert (await session.call_tool(name, arguments)).isError
        response = await session.call_tool("get_balances", {"wallet": "all"})
        assert not response.isError
        import json

        output = json.loads(response.content[0].text)
        assert output["items"] == [] and output["warnings"]
