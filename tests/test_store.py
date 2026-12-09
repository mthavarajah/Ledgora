import pytest

from ledgora_mcp.services.wallets import WalletService
from ledgora_mcp.store import Store

ADDRESS = "0x" + "ab" * 20


async def test_crud_persistence_and_labels(tmp_path):
    path = tmp_path / "state.db"
    async with Store(path) as store:
        service = WalletService(store)
        saved = await service.save_wallet("treasury", ADDRESS, ["ETH", "base", "eth"])
        assert saved.chains == ["ethereum", "base"]
        assert (await service.list_wallets()).items == [saved]
        replaced = await service.save_wallet("treasury", ADDRESS, ["arb"])
        assert replaced.chains == ["arbitrum"]
        assert len((await service.list_wallets()).items) == 1
        label = await service.label_address("ETH", ADDRESS.upper().replace("0X", "0x"), "Exchange")
        assert await store.get_label("ethereum", ADDRESS) == label
        label = await service.label_address("eth", ADDRESS, "New", "custodian")
        assert (await store.get_label("ethereum", ADDRESS)).label == "New"
        assert await store.get_label("base", ADDRESS) is None
        await store.cache_put("public-key", '{"value":"1"}', 100)
        assert await store.cache_get("public-key", 99) == '{"value":"1"}'
        assert await store.cache_get("public-key", 100) is None
        await store.cache_put("public-key", "updated", 200)
    async with Store(path) as store:
        assert len(await store.list_wallets()) == 1
        assert await store.cache_get("public-key", 101) == "updated"
        assert (await store.remove_wallet("treasury")).removed
        assert not (await store.remove_wallet("treasury")).removed
        assert await store.list_wallets() == []
        assert await store.get_label("ethereum", ADDRESS) == label


async def test_pagination_and_atomic_validation(tmp_path):
    async with Store(tmp_path / "state.db") as store:
        service = WalletService(store)
        for name in ("a", "b", "c"):
            await service.save_wallet(name, ADDRESS)
        first = await service.list_wallets(2)
        assert [w.label for w in first.items] == ["a", "b"]
        assert len(first.items[0].chains) == 8
        second = await service.list_wallets(2, first.next_cursor)
        assert [w.label for w in second.items] == ["c"]
        assert second.next_cursor is None
        for label, address, chains in [
            ("bad", "bad!", "auto"),
            ("all", ADDRESS, "auto"),
            ("empty", ADDRESS, []),
            ("mixed", ADDRESS, ["eth", "sol"]),
        ]:
            with pytest.raises(ValueError):
                await service.save_wallet(label, address, chains)
        assert len(await store.list_wallets()) == 3
        for limit, cursor in [(0, None), (201, None), (25, "invalid")]:
            with pytest.raises(ValueError):
                await service.list_wallets(limit, cursor)


async def test_parameterized_sql(tmp_path):
    async with Store(tmp_path / "state.db") as store:
        service = WalletService(store)
        label = "'; DROP TABLE wallets; --"
        await service.save_wallet(label, ADDRESS, ["eth"])
        assert (await service.remove_wallet(label)).removed
        assert await store.list_wallets() == []
