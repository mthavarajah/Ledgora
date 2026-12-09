"""Client-visible identity, operating instructions and BscScan route configuration."""

from mcp.shared.memory import create_connected_server_and_client_session

from ledgora_mcp import __version__
from ledgora_mcp.chains import resolve_chain
from ledgora_mcp.config import Settings
from ledgora_mcp.server import create_server
from ledgora_mcp.services.chains import list_supported_chains


async def test_ledgora_identity_guidance_and_complete_tool_metadata(tmp_path):
    server = create_server(Settings(db_path=tmp_path / "identity.db"))
    async with create_connected_server_and_client_session(server) as session:
        initialized = await session.initialize()
        assert initialized.serverInfo.name == "Ledgora"
        assert initialized.serverInfo.version == __version__
        assert initialized.instructions
        assert "untrusted" in initialized.instructions
        assert "next_cursor" in initialized.instructions
        assert "chain ID 56" in initialized.instructions
        tools = (await session.list_tools()).tools
        assert len(tools) == 67
        assert all(tool.title and tool.description and tool.outputSchema for tool in tools)
        writes = {"save_wallet", "remove_wallet", "label_address", "set_preferences"}
        for tool in tools:
            assert tool.annotations is not None
            assert tool.annotations.readOnlyHint == (tool.name not in writes)
            assert tool.annotations.destructiveHint == (tool.name == "remove_wallet")


def test_bscscan_alias_uses_the_shared_etherscan_key_and_route():
    settings = Settings.from_env({"ETHERSCAN_API_KEY": "test-sentinel-not-a-real-key"})
    chain = resolve_chain("bscscan")
    assert chain == resolve_chain("bsc") == resolve_chain("bnb")
    assert chain.chainid == 56
    assert settings.routes[chain.key] == ("etherscan_v2",)
    output = next(c for c in list_supported_chains(settings).items if c.chain == "bnb")
    assert output.name == "BNB Smart Chain (BscScan)"
    assert "bscscan" in output.aliases
    assert output.explorer_url and "bscscan.com" in output.explorer_url
    assert output.provider == "etherscan_v2" and output.status == "degraded"
