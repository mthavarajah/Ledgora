import pytest

from ledgora_mcp.chains import CHAINS, resolve_chain
from ledgora_mcp.config import Settings
from ledgora_mcp.services.chains import list_supported_chains


@pytest.mark.parametrize("chain", CHAINS, ids=lambda c: c.key)
def test_aliases(chain):
    for alias in (chain.key, *chain.aliases):
        assert resolve_chain(alias.upper()) == chain
    assert chain.pricing_verified


def test_unknown_chain():
    with pytest.raises(ValueError):
        resolve_chain("unknown")


def statuses(env):
    return {c.chain: c for c in list_supported_chains(Settings.from_env(env)).items}


def test_without_keys():
    chains = statuses({})
    assert len(chains) == 11
    for key in ("ethereum", "polygon", "arbitrum", "base", "bnb", "optimism"):
        assert chains[key].status == "unavailable"
    for key in ("avalanche", "solana", "hyperliquid", "near"):
        assert chains[key].status == "available"
    assert chains["tron"].status == "degraded"
    assert all(not c.verified for c in chains.values())
    assert chains["ethereum"].data_tools_implemented
    assert chains["solana"].data_tools_implemented


def test_with_keys():
    chains = statuses(
        {
            "ETHERSCAN_API_KEY": "test-placeholder",
            "BLOCKSCOUT_API_KEY": "test-placeholder",
            "SOLSCAN_API_KEY": "test-placeholder",
            "TRONSCAN_API_KEY": "test-placeholder",
        }
    )
    assert all(c.status == "available" for key, c in chains.items() if key != "bnb")
    assert chains["bnb"].status == "degraded"
    assert chains["solana"].provider == "solana_rpc"
    assert any("Solscan" in c for c in chains["solana"].caveats)


def test_fallback_and_plan_unknown():
    chains = statuses({"BLOCKSCOUT_API_KEY": "test-placeholder"})
    assert chains["ethereum"].status == "degraded"
    assert chains["ethereum"].provider == "blockscout"
    chains = statuses({"ETHERSCAN_API_KEY": "test-placeholder"})
    assert chains["base"].status == "degraded"
    assert any("paid plan" in c for c in chains["base"].caveats)


def test_configuration_and_redaction(tmp_path):
    settings = Settings.from_env(
        {
            "LEDGORA_ROUTING": '{"1":"blockscout"}',
            "ETHERSCAN_API_KEY": "test-secret-value",
            "LEDGORA_DB": str(tmp_path / "state.db"),
            "LEDGORA_PRICING": "off",
        }
    )
    assert settings.routes["ethereum"][0] == "blockscout"
    assert settings.pricing == "off"
    assert "test-secret-value" not in repr(settings)
    assert settings.cmc_monthly_credit_cap == 15000


@pytest.mark.parametrize(
    "env",
    [
        {"LEDGORA_ROUTING": "[]"},
        {"LEDGORA_ROUTING": '{"56":"blockscout"}'},
        {"LEDGORA_ROUTING": '{"eth":"write"}'},
        {"LEDGORA_PRICING": "guess"},
        {"CMC_MONTHLY_CREDIT_CAP": "0"},
        {"LEDGORA_LOG_LEVEL": "secret"},
    ],
)
def test_bad_configuration(env):
    with pytest.raises(ValueError):
        Settings.from_env(env)
