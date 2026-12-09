"""Real response normalization and local rejection cases; no HTTP simulation."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ledgora_mcp import blockchain_safety as safety
from ledgora_mcp.config import Settings
from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import JSON, obj
from ledgora_mcp.models import Provenance
from ledgora_mcp.normalize import blockchain_com as normalize
from ledgora_mcp.providers.blockchain_com import READS, BlockchainExplorer, validate_shape
from ledgora_mcp.services.blockchain_com import BlockchainService
from ledgora_mcp.store import Store

BTC_ADDRESS = "1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa"
BTC_HASH = "4a5e1e4baab89f3a32518a88c31bc87f618f76673e2cc77ab2127b7afdeda33b"
FIXTURES = Path(__file__).parent / "fixtures/blockchain_com"
PROVENANCE = Provenance(
    provider="blockchain_com",
    endpoint="recorded real read",
    fetched_at=datetime(2026, 12, 9, tzinfo=UTC),
    explorer_url=None,
)


def recorded(name):
    return obj(JSON.validate_python(json.loads((FIXTURES / (name + ".json")).read_text())))


@pytest.mark.parametrize(
    "chain,value",
    [
        ("btc", BTC_ADDRESS),
        ("bch", BTC_ADDRESS),
        ("btc", "bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4"),
        # BIP-350 published valid witness v1 (Bech32m) vector.
        ("btc", "bc1p0xlxvlhemja6c4dqv22uapctqupfhlxm9h8z3k2e72q4k9hcz7vqzk5jj0"),
        ("bch", "bitcoincash:qpm2qsznhks23z7629mms6s4cwef74vcwvy22gdx6a"),
        ("bch", "qpm2qsznhks23z7629mms6s4cwef74vcwvy22gdx6a"),
        ("eth", "0x" + "0" * 40),
        ("sol", "vines1vzrYbzLMRdu58ou5XTby4qAqVRLmqo36NKPTg"),
    ],
)
def test_mainnet_addresses(chain, value):
    assert safety.address(chain, value)


@pytest.mark.parametrize(
    "chain,value",
    [
        ("btc", BTC_ADDRESS[:-1] + "b"),
        ("btc", "bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t5"),
        ("btc", "bc1Qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4"),
        # BIP-350: v1 with the obsolete Bech32 checksum, and invalid padding.
        ("btc", "bc1p0xlxvlhemja6c4dqv22uapctqupfhlxm9h8z3k2e72q4k9hcz7vqh2y7hd"),
        ("btc", "bc1p0xlxvlhemja6c4dqv22uapctqupfhlxm9h8z3k2e72q4k9hcz7v07qwwzcrf"),
        ("btc", "mipcBbFg9gMiCh81Kj8tqqdgoZub1ZJRfn"),
        ("bch", "bchtest:qpm2qsznhks23z7629mms6s4cwef74vcwvy22gdx6a"),
        ("bch", "bitcoincash:qpm2qsznhks23z7629mms6s4cwef74vcwvy22gdx6b"),
        ("btc", "https://example.invalid"),
        ("eth", "0x123"),
        ("sol", "0" * 32),
    ],
)
def test_invalid_addresses(chain, value):
    with pytest.raises(ValueError):
        safety.address(chain, value)


def test_real_bitcoin_genesis_preserves_coinbase_unknown_input_and_exact_output():
    tx = normalize.transaction(recorded("btc_transaction"), "btc", PROVENANCE)
    assert tx.tx_hash == BTC_HASH and tx.block == 0 and tx.status == "success"
    assert tx.fee.raw == "0"
    assert tx.legs[0].coinbase and tx.legs[0].amount is None
    assert tx.legs[1].amount.raw == "5000000000"
    assert tx.legs[1].amount.value == "50.00000000"
    assert tx.sender is None


def test_recorded_native_balances_use_documented_base_units():
    for name, chain, field in [
        ("btc_address", "btc", "confirmed"),
        ("eth_address", "eth", "balance"),
    ]:
        data = recorded(name)
        result = normalize.balance(data, chain, data["address"], PROVENANCE)
        assert result.amount.raw == str(data[field])
        assert result.value is None
        assert result.amount.decimals == (8 if chain == "btc" else 18)


def test_float_amount_and_unknown_token_decimals_are_not_guessed():
    with pytest.raises(ProviderError):
        normalize.amount(1.25, 8)
    with pytest.raises(ProviderError, match="decimals"):
        normalize.balance(
            {"mint": "untrusted", "balance": "123", "decimals": None},
            "sol",
            "wallet",
            PROVENANCE,
            token=True,
        )


@pytest.mark.parametrize(
    "operation",
    ["broadcast", "exchange", "transaction/raw", "../btc/broadcast", "https://example.invalid"],
)
async def test_write_and_arbitrary_operations_fail_before_http(tmp_path, operation):
    async with Store(tmp_path / "validation.db") as store:
        reader = BlockchainExplorer(Settings(), store)
        try:
            with pytest.raises(ValueError, match="allowlisted"):
                await reader.read("btc", operation)
        finally:
            await reader.close()


async def test_bad_parameters_and_wrong_cursor_never_reach_network(tmp_path):
    async with Store(tmp_path / "validation.db") as store:
        reader = BlockchainExplorer(Settings(), store)
        service = BlockchainService(reader, store)
        try:
            for options in [{"limit": True}, {"offset": -1}, {"height": -1}]:
                with pytest.raises(ValueError):
                    await reader.read("btc", "blocks", **options)
            with pytest.raises(ValueError):
                await reader.read("tron", "address", address=BTC_ADDRESS)
            with pytest.raises(ValueError):
                await reader.read("btc", "chart", metric="../broadcast")
            with pytest.raises(ValueError):
                await service.transactions("btc", BTC_ADDRESS, cursor="foreign-cursor")
        finally:
            await reader.close()
    assert "broadcast" not in READS


def test_key_is_private_in_settings_repr_and_default_is_keyless():
    sentinel = "test-sentinel-not-a-real-explorer-key"
    settings = Settings.from_env({"BLOCKCHAIN_API_KEY": sentinel})
    assert settings.blockchain_api_key == sentinel
    assert sentinel not in repr(settings)
    assert not Settings.from_env({}).blockchain_api_key


@pytest.mark.parametrize(
    "operation",
    [
        "address",
        "address/transactions",
        "address/tokens",
        "transaction",
        "blocks",
        "block",
        "block/transactions",
        "chart",
    ],
)
def test_malformed_envelopes_are_failures_not_empty_success(operation):
    with pytest.raises(ProviderError):
        validate_shape({}, "btc", operation, "hash-rate")


def test_explorer_header_is_redacted_without_knowing_its_value():
    from ledgora_mcp.safety import display_data, redact_text

    sentinel = "test-sentinel-not-a-real-explorer-key"
    assert sentinel not in redact_text("X-Explorer-Auth-Key: " + sentinel)
    assert display_data({"X-Explorer-Auth-Key": sentinel}, redact=True) == {
        "X-Explorer-Auth-Key": "[REDACTED]"
    }
