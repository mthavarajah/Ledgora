"""Invalid inputs fail before any network access; no transport mocks."""

import pytest

from ledgora_mcp.config import Settings
from ledgora_mcp.providers.solana_rpc import SolanaRPC
from ledgora_mcp.services.evm_common import resolve_targets
from ledgora_mcp.store import Store


@pytest.mark.parametrize(
    "method,address,kwargs",
    [
        ("sendTransaction", None, {}),
        ("requestAirdrop", None, {}),
        ("simulateTransaction", None, {}),
        ("getBalance", "bad-address", {}),
        ("getTransaction", "bad-signature", {}),
        (
            "getTokenAccountsByOwner",
            "So11111111111111111111111111111111111111112",
            {"program": "arbitrary"},
        ),
        (
            "getSignaturesForAddress",
            "So11111111111111111111111111111111111111112",
            {"before": "bad"},
        ),
        ("getSignaturesForAddress", "So11111111111111111111111111111111111111112", {"limit": True}),
        ("getBlockTime", None, {"slot": -1}),
        ("getBlockTime", None, {"slot": 1.5}),
    ],
)
async def test_invalid_or_write_rpc_fails_offline(method, address, kwargs):
    async with Store(":memory:") as store:
        client = SolanaRPC(Settings.from_env({}), store)
        try:
            with pytest.raises(ValueError):
                await client.read(method, address, **kwargs)
        finally:
            await client.close()


async def test_raw_solana_address_keeps_case():
    address = "So11111111111111111111111111111111111111112"
    async with Store(":memory:") as store:
        targets, warnings = await resolve_targets(store, address, ["sol"], families={"solana"})
        assert targets[0].address == address
        assert not warnings


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "101", "invalid"])
def test_invalid_solana_rate_configuration(value):
    with pytest.raises(ValueError, match="SOLANA_RPC_RPS"):
        Settings.from_env({"SOLANA_RPC_RPS": value})
