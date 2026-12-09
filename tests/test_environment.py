"""Private .env loading and URL policy; inputs are explicit local test sentinels."""

import os
from pathlib import Path

import pytest

from ledgora_mcp.config import Settings
from ledgora_mcp.endpoints import API_DEFAULTS, APIEndpoints
from ledgora_mcp.environment import load_environment


def test_env_loading_preserves_process_overrides_and_literal_dollars(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text(
        "ENV_TEST_ONLY=file-value\nENV_TEST_OVERRIDE=file-value\nENV_TEST_LITERAL='value$WITH_DOLLARS'\n"
    )
    monkeypatch.delenv("ENV_TEST_ONLY", raising=False)
    monkeypatch.delenv("ENV_TEST_LITERAL", raising=False)
    monkeypatch.setenv("ENV_TEST_OVERRIDE", "process-value")
    try:
        load_environment(path)
        assert os.environ["ENV_TEST_ONLY"] == "file-value"
        assert os.environ["ENV_TEST_OVERRIDE"] == "process-value"
        assert os.environ["ENV_TEST_LITERAL"] == "value$WITH_DOLLARS"
    finally:
        os.environ.pop("ENV_TEST_ONLY", None)
        os.environ.pop("ENV_TEST_LITERAL", None)


def test_default_env_loads_only_current_directory(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("ENV_TEST_LOCAL=local\n")
    child = tmp_path / "child"
    child.mkdir()
    monkeypatch.delenv("ENV_TEST_LOCAL", raising=False)
    monkeypatch.chdir(child)
    load_environment()
    assert "ENV_TEST_LOCAL" not in os.environ
    with pytest.raises(ValueError, match="does not exist"):
        load_environment(child / ".env")


@pytest.mark.parametrize("content", ["SENTINEL='unterminated\n", "SENTINEL=one\nSENTINEL=two\n"])
def test_invalid_env_is_rejected_before_values_are_loaded(tmp_path, monkeypatch, content):
    monkeypatch.delenv("SENTINEL", raising=False)
    path = tmp_path / ".env"
    path.write_text(content)
    with pytest.raises(ValueError):
        load_environment(path)
    assert "SENTINEL" not in os.environ


def test_all_provider_urls_are_centralized_and_allowlisted():
    settings = Settings.from_env(API_DEFAULTS)
    for name, value in API_DEFAULTS.items():
        assert settings.api_endpoints.url(name) == value
        with pytest.raises(ValueError):
            APIEndpoints.from_env({name: "https://example.invalid/api"})
    # Explicit maps do not pull keys from the working-directory .env.
    assert not Settings.from_env({}).etherscan_api_key


def test_example_contains_no_credentials_and_lists_every_endpoint():
    from dotenv import dotenv_values

    values = dotenv_values(Path(__file__).parents[1] / ".env.example", interpolate=False)
    for name, value in values.items():
        if name.endswith(("_API_KEY", "_CLIENT_SECRET", "_CLIENT_ID", "_CLIENT_TOKEN")):
            assert not value, f"Credential belongs in private .env: {name}"
    assert set(API_DEFAULTS) <= set(values)


async def test_cli_reads_selected_env_file_through_real_stdio(tmp_path):
    import json

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    root = Path(__file__).parents[1]
    selected = tmp_path / "selected.env"
    selected.write_text("ETHERSCAN_API_KEY=test-sentinel-not-a-real-provider-key\n")
    parameters = StdioServerParameters(
        command=str(root / ".venv/bin/ledgora-mcp"),
        args=["--env-file", str(selected)],
        cwd=str(tmp_path),
        env={"PATH": os.environ.get("PATH", ""), "LEDGORA_DB": str(tmp_path / "selected.db")},
    )
    async with stdio_client(parameters) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool("list_supported_chains", {})
            assert not result.isError
            data = json.loads(result.content[0].text)
            assert data["items"][0]["provider"] == "etherscan_v2"
            assert data["items"][0]["status"] == "available"
