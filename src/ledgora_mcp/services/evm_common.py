"""Local target resolution, immutable cursors and validated EVM time windows."""

import base64
import hashlib
import json
import math
import re
import time
import uuid
from datetime import UTC, datetime, timedelta

from pydantic import JsonValue

from ledgora_mcp.chains import CHAINS, Chain, resolve_chain
from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import JSON, obj, text
from ledgora_mcp.models import Model
from ledgora_mcp.providers.etherscan_compat import evm_chain
from ledgora_mcp.safety import infer_chains, validate_address
from ledgora_mcp.store import Store


class Target(Model):
    chain: str
    address: str
    label: str | None


async def resolve_targets(
    store: Store,
    wallet: str,
    chains: list[str] | None,
    *,
    families: set[str] | None = None,
) -> tuple[list[Target], list[str]]:
    supported = families if families is not None else {"evm"}
    requested = (
        None if chains is None else list(dict.fromkeys(resolve_chain(c).key for c in chains))
    )
    if requested == []:
        raise ValueError("chains must not be empty")
    saved = await store.list_wallets()
    matched = [w for w in saved if w.label == wallet]
    targets: list[Target] = []
    warnings: list[str] = []
    if wallet == "all" or matched:
        for record in saved if wallet == "all" else matched:
            selected = record.chains if requested is None else requested
            for name in selected:
                # Explicit chains may query a saved address on another compatible EVM chain.
                try:
                    family = resolve_chain(name).family
                except ValueError:
                    warnings.append(f"{name}: unsupported saved chain; skipped")
                    continue
                if family not in supported:
                    warnings.append(f"{name}: unsupported_chain; implemented in a later milestone")
                    continue
                try:
                    address = validate_address(name, record.address)
                except ValueError:
                    if wallet != "all":
                        raise
                    warnings.append(
                        f"{name}: saved wallet {record.label!r} has an incompatible address family"
                    )
                    continue
                targets.append(Target(chain=name, address=address, label=record.label))
    else:
        selected = infer_chains(wallet) if requested is None else requested
        # Validate all requested addresses before initiating any remote reads.
        for name in selected:
            validate_address(name, wallet)
            if resolve_chain(name).family not in supported:
                warnings.append(f"{name}: unsupported_chain; implemented in a later milestone")
            else:
                targets.append(
                    Target(chain=name, address=validate_address(name, wallet), label=None)
                )
    unique = {(t.chain, t.address): t for t in targets}
    return list(unique.values()), list(dict.fromkeys(warnings))


async def label_maps(store: Store, chain: Chain) -> tuple[dict[str, str], set[str]]:
    wallets = await store.list_wallets()
    # is_internal uses the same family, including EVM wallets saved on another EVM network.
    labels = {
        w.address: w.label
        for w in wallets
        if any(c in {known.key for known in CHAINS if known.family == "evm"} for c in w.chains)
    }
    return labels, set(labels)


def check_limit(limit: int) -> None:
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("limit must be between 1 and 200")


def parse_time(value: str | None, default: datetime) -> datetime:
    if value is None:
        return default
    relative = re.fullmatch(r"([0-9]+)([smhdw])", value)
    if relative:
        seconds = (
            int(relative[1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[relative[2]]
        )
        try:
            return default - timedelta(seconds=seconds)
        except OverflowError:
            raise ValueError("Relative time is outside the supported range") from None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(
            "Time must be timezone-aware ISO 8601 or a relative duration such as 7d"
        ) from None
    if parsed.tzinfo is None:
        raise ValueError("Time must include a timezone")
    return parsed.astimezone(UTC)


def time_window(start: str | None, end: str | None) -> tuple[int, int]:
    now = datetime.now(UTC)
    since = parse_time(start, now - timedelta(days=7) if start is None else now)
    until = parse_time(end, now)
    if since < datetime(1970, 1, 1, tzinfo=UTC) or until < since or until > now:
        raise ValueError("Time range must be ordered, nonnegative and not in the future")
    return math.ceil(since.timestamp()), int(until.timestamp())


def binding(scope: str, arguments: dict[str, object]) -> str:
    return hashlib.sha256(json.dumps([scope, arguments], sort_keys=True).encode()).hexdigest()


class Cursors:
    """Immutable local snapshots: opaque tokens cannot inject provider parameters."""

    def __init__(self, store: Store) -> None:
        self.store = store

    async def save(self, scope: str, request: str, state: dict[str, JsonValue]) -> str:
        identifier = uuid.uuid4().hex
        await self.store.cache_put(
            "cursor:" + identifier,
            json.dumps({"scope": scope, "request": request, "state": state}),
            int(time.time()) + 86400,
        )
        return base64.urlsafe_b64encode(json.dumps({"v": 1, "id": identifier}).encode()).decode()

    async def load(self, token: str, scope: str, request: str) -> dict[str, JsonValue]:
        try:
            if len(token) > 256:
                raise ValueError
            decoded = obj(
                JSON.validate_json(base64.b64decode(token, altchars=b"-_", validate=True))
            )
            identifier = text(decoded.get("id"))
            if decoded.get("v") != 1 or not re.fullmatch(r"[0-9a-f]{32}", identifier):
                raise ValueError
            cached = await self.store.cache_get("cursor:" + identifier, int(time.time()))
            if cached is None:
                raise ValueError
            envelope = obj(JSON.validate_json(cached))
            if envelope["scope"] != scope or envelope["request"] != request:
                raise ValueError
            return obj(envelope["state"])
        except (ValueError, KeyError, TypeError, ProviderError):
            raise ValueError(
                "Cursor is invalid, expired or belongs to different arguments"
            ) from None


def chain_from_target(target: Target) -> Chain:
    return evm_chain(target.chain)
