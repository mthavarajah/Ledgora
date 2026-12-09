"""Private SQLite wallet memory and cache. No external services or telemetry."""

import asyncio
import json
from pathlib import Path
from types import TracebackType
from typing import Self

import aiosqlite

from ledgora_mcp.models import AddressLabel, Removal, Wallet

_SCHEMA = """
CREATE TABLE IF NOT EXISTS wallets (
    label TEXT PRIMARY KEY, address TEXT NOT NULL,
    display_address TEXT NOT NULL, chains TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS labels (
    chain TEXT NOT NULL, address TEXT NOT NULL, label TEXT NOT NULL,
    category TEXT, PRIMARY KEY (chain, address)
);
CREATE TABLE IF NOT EXISTS http_cache (
    cache_key TEXT PRIMARY KEY, payload TEXT NOT NULL, expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS http_cache_expiry ON http_cache(expires_at);
CREATE TABLE IF NOT EXISTS scoped_wallets (
 tenant TEXT NOT NULL, label TEXT NOT NULL, address TEXT NOT NULL,
 display_address TEXT NOT NULL, chains TEXT NOT NULL, PRIMARY KEY(tenant,label)
);
CREATE TABLE IF NOT EXISTS scoped_labels (
 tenant TEXT NOT NULL, chain TEXT NOT NULL, address TEXT NOT NULL,
 label TEXT NOT NULL, category TEXT, PRIMARY KEY(tenant,chain,address)
);
CREATE TABLE IF NOT EXISTS preferences (tenant TEXT PRIMARY KEY, currency TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS stream_leases (scope TEXT PRIMARY KEY, expires_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS provider_credits (
 scope TEXT NOT NULL, period TEXT NOT NULL, used INTEGER NOT NULL,
 PRIMARY KEY(scope,period)
);
"""


class Store:
    def __init__(self, path: Path | str, namespace: str | None = None) -> None:
        self.path = str(path)
        self.namespace = namespace
        self._connection: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()
        self._next_prune = 0

    @property
    def connection(self) -> aiosqlite.Connection:
        if self._connection is None:
            raise RuntimeError("Store must be opened with async with")
        return self._connection

    async def __aenter__(self) -> Self:
        if self._connection is not None:
            raise RuntimeError("Store is already open")
        if self.path != ":memory:":
            path = Path(self.path).expanduser()
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            # Create a new database privately without altering existing files' permissions.
            path.touch(mode=0o600, exist_ok=True)
            self.path = str(path)
        self._connection = await aiosqlite.connect(self.path)
        await self.connection.executescript(_SCHEMA)
        await self.connection.commit()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.connection.close()
        self._connection = None

    async def save_wallet(self, wallet: Wallet) -> Wallet:
        """Atomically upsert by exact, case-sensitive label."""
        if self.namespace is not None:
            async with self._lock:
                await self.connection.execute(
                    "INSERT INTO scoped_wallets VALUES (?,?,?,?,?) ON CONFLICT(tenant,label) "
                    "DO UPDATE SET address=excluded.address, "
                    "display_address=excluded.display_address, chains=excluded.chains",
                    (
                        self.namespace,
                        wallet.label,
                        wallet.address,
                        wallet.display_address,
                        json.dumps(wallet.chains),
                    ),
                )
                await self.connection.commit()
            return wallet
        async with self._lock:
            await self.connection.execute(
                "INSERT INTO wallets VALUES (?, ?, ?, ?) ON CONFLICT(label) DO UPDATE SET "
                "address=excluded.address, display_address=excluded.display_address, "
                "chains=excluded.chains",
                (wallet.label, wallet.address, wallet.display_address, json.dumps(wallet.chains)),
            )
            await self.connection.commit()
        return wallet

    async def list_wallets(self) -> list[Wallet]:
        if self.namespace is not None:
            async with self.connection.execute(
                "SELECT label,address,display_address,chains FROM scoped_wallets "
                "WHERE tenant=? ORDER BY label",
                (self.namespace,),
            ) as cursor:
                rows = await cursor.fetchall()
            return [
                Wallet(label=r[0], address=r[1], display_address=r[2], chains=json.loads(r[3]))
                for r in rows
            ]
        async with self.connection.execute(
            "SELECT label, address, display_address, chains FROM wallets ORDER BY label"
        ) as cursor:
            rows = await cursor.fetchall()
        return [
            Wallet(label=r[0], address=r[1], display_address=r[2], chains=json.loads(r[3]))
            for r in rows
        ]

    async def remove_wallet(self, label: str) -> Removal:
        async with self._lock:
            async with self.connection.execute(
                "DELETE FROM wallets WHERE label = ?"
                if self.namespace is None
                else "DELETE FROM scoped_wallets WHERE tenant=? AND label=?",
                (label,) if self.namespace is None else (self.namespace, label),
            ) as cursor:
                removed = cursor.rowcount > 0
            await self.connection.commit()
        return Removal(label=label, removed=removed)

    async def label_address(self, record: AddressLabel) -> AddressLabel:
        if self.namespace is not None:
            async with self._lock:
                await self.connection.execute(
                    "INSERT INTO scoped_labels VALUES (?,?,?,?,?) ON "
                    "CONFLICT(tenant,chain,address) "
                    "DO UPDATE SET label=excluded.label, category=excluded.category",
                    (self.namespace, record.chain, record.address, record.label, record.category),
                )
                await self.connection.commit()
            return record
        async with self._lock:
            await self.connection.execute(
                "INSERT INTO labels VALUES (?, ?, ?, ?) ON CONFLICT(chain, address) DO UPDATE SET "
                "label=excluded.label, category=excluded.category",
                (record.chain, record.address, record.label, record.category),
            )
            await self.connection.commit()
        return record

    async def get_label(self, chain: str, address: str) -> AddressLabel | None:
        async with self.connection.execute(
            "SELECT chain, address, label, category FROM labels WHERE chain=? AND address=?"
            if self.namespace is None
            else (
                "SELECT chain,address,label,category FROM scoped_labels "
                "WHERE tenant=? AND chain=? AND address=?"
            ),
            (chain, address) if self.namespace is None else (self.namespace, chain, address),
        ) as cursor:
            row = await cursor.fetchone()
        return (
            None
            if row is None
            else AddressLabel(
                chain=row[0],
                address=row[1],
                label=row[2],
                category=row[3],
            )
        )

    async def cache_put(self, key: str, payload: str, expires_at: int) -> None:
        """Store opaque serialized data; callers must supply secret-free cache keys."""
        key = self.cache_key(key)
        async with self._lock:
            await self.connection.execute(
                "INSERT INTO http_cache VALUES (?, ?, ?) ON CONFLICT(cache_key) DO UPDATE SET "
                "payload=excluded.payload, expires_at=excluded.expires_at",
                (key, payload, expires_at),
            )
            await self.connection.commit()

    async def prune_cache(self, now: int, limit: int = 1000) -> int:
        """Remove only expired entries, in bounded batches; active cursors stay intact."""
        if type(limit) is not int or not 1 <= limit <= 10000:
            raise ValueError("Cache prune batch must be within 1–10000")
        async with self._lock:
            result = await self.connection.execute(
                "DELETE FROM http_cache WHERE cache_key IN "
                "(SELECT cache_key FROM http_cache WHERE expires_at<=? "
                "ORDER BY expires_at LIMIT ?)",
                (now, limit),
            )
            await self.connection.commit()
            return result.rowcount

    def cache_key(self, key: str) -> str:
        return key if self.namespace is None else "user:" + self.namespace + ":" + key

    async def cache_get(self, key: str, now: int) -> str | None:
        key = self.cache_key(key)
        if now >= self._next_prune:
            self._next_prune = now + 60
            await self.prune_cache(now)
        async with self.connection.execute(
            "SELECT payload FROM http_cache WHERE cache_key=? AND expires_at>?",
            (key, now),
        ) as cursor:
            row = await cursor.fetchone()
        return None if row is None else str(row[0])

    async def credit_used(self, scope: str, period: str) -> int:
        async with self.connection.execute(
            "SELECT used FROM provider_credits WHERE scope=? AND period=?", (scope, period)
        ) as result:
            row = await result.fetchone()
        return int(row[0]) if row else 0

    async def credit_floor(self, scope: str, period: str, minimum: int) -> None:
        """Persist a remote usage floor without releasing concurrent reservations."""
        if minimum < 0:
            raise ValueError("Credit usage cannot be negative")
        async with self._lock:
            await self.connection.execute(
                "INSERT INTO provider_credits(scope, period, used) VALUES (?, ?, ?) "
                "ON CONFLICT(scope, period) DO UPDATE SET used=MAX(used, excluded.used)",
                (scope, period, minimum),
            )
            await self.connection.commit()

    async def reserve_credits(self, scope: str, period: str, amount: int, ceiling: int) -> int:
        if type(amount) is not int or amount < 0:
            raise ValueError("Invalid credit reservation")
        async with self._lock:
            await self.connection.execute("BEGIN IMMEDIATE")
            try:
                used = await self.credit_used(scope, period)
                if amount and used + amount > ceiling:
                    from ledgora_mcp.errors import ProviderError

                    raise ProviderError(
                        "credit_budget_exhausted",
                        "CMC monthly budget has reached its 90% safety threshold",
                        "coinmarketcap",
                    )
                await self.connection.execute(
                    "INSERT INTO provider_credits VALUES (?,?,?) ON CONFLICT(scope,period) "
                    "DO UPDATE SET used=excluded.used",
                    (scope, period, used + amount),
                )
                await self.connection.commit()
                return used + amount
            except BaseException:
                await self.connection.rollback()
                raise

    async def reconcile_credits(self, scope: str, period: str, reserved: int, actual: int) -> int:
        if min(reserved, actual) < 0:
            raise ValueError("Credit charges must be nonnegative")
        async with self._lock:
            await self.connection.execute("BEGIN IMMEDIATE")
            try:
                used = max(0, await self.credit_used(scope, period) + actual - reserved)
                await self.connection.execute(
                    "INSERT INTO provider_credits VALUES (?,?,?) ON CONFLICT(scope,period) "
                    "DO UPDATE SET used=excluded.used",
                    (scope, period, used),
                )
                await self.connection.commit()
                return used
            except BaseException:
                await self.connection.rollback()
                raise

    async def get_currency(self) -> str:
        async with self.connection.execute(
            "SELECT currency FROM preferences WHERE tenant=?", (self.namespace or "local",)
        ) as cursor:
            row = await cursor.fetchone()
        return str(row[0]) if row else "USD"

    async def set_currency(self, currency: str) -> str:
        import re

        if not re.fullmatch(r"[A-Z]{3}", currency):
            raise ValueError("Currency must be a three-letter ISO fiat code")
        async with self._lock:
            await self.connection.execute(
                "INSERT INTO preferences VALUES (?,?) ON CONFLICT(tenant) DO UPDATE "
                "SET currency=excluded.currency",
                (self.namespace or "local", currency),
            )
            await self.connection.commit()
        return currency

    async def stream_lease(self, scope: str, now: int) -> int | None:
        async with self._lock:
            result = await self.connection.execute(
                "INSERT INTO stream_leases VALUES (?,?) ON CONFLICT(scope) DO UPDATE "
                "SET expires_at=excluded.expires_at WHERE expires_at<=?",
                (scope, now + 35, now),
            )
            await self.connection.commit()
            return now + 35 if result.rowcount == 1 else None

    async def release_stream(self, scope: str, expires_at: int) -> None:
        async with self._lock:
            await self.connection.execute(
                "DELETE FROM stream_leases WHERE scope=? AND expires_at=?", (scope, expires_at)
            )
            await self.connection.commit()
