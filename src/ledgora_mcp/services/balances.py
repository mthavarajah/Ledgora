"""Paged EVM native balances and fungible portfolios, with explicit coverage warnings."""

import time

from pydantic import Field

from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import JSON, integer, obj, records, text
from ledgora_mcp.models import Asset, Balance, Model, Page
from ledgora_mcp.normalize.evm import native_asset, normalize_balance
from ledgora_mcp.providers.etherscan_compat import EvmRouter, evm_chain
from ledgora_mcp.safety import validate_address
from ledgora_mcp.services.evm_common import Cursors, Target, binding, check_limit, resolve_targets
from ledgora_mcp.services.tokens import TokenService
from ledgora_mcp.store import Store


class BalanceTask(Model):
    target: Target
    native_done: bool = False
    portfolio_done: bool = False
    portfolio_cursor: dict[str, str] = Field(default_factory=dict)
    known: list[Asset] = Field(default_factory=list)
    known_index: int = 0
    seen_assets: set[str] = Field(default_factory=set)


class BalanceState(Model):
    tasks: list[BalanceTask]
    index: int = 0
    ready: list[Balance] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class BalanceService:
    def __init__(self, router: EvmRouter, store: Store, tokens: TokenService) -> None:
        self.router, self.store, self.tokens = router, store, tokens
        self.cursors = Cursors(store)

    async def get(
        self,
        wallet: str,
        chains: list[str] | None = None,
        limit: int = 25,
        cursor: str | None = None,
        tokens: list[str] | None = None,
        value: bool = False,
    ) -> Page[Balance]:
        check_limit(limit)
        if tokens is not None:
            if len(tokens) > 200:
                raise ValueError("At most 200 explicit token contracts are supported per request")
            tokens = list(dict.fromkeys(validate_address("ethereum", token) for token in tokens))
        request = binding(
            "balances",
            {"wallet": wallet, "chains": chains, "tokens": tokens, "value": value, "limit": limit},
        )
        if cursor:
            state = BalanceState.model_validate(
                await self.cursors.load(cursor, "balances", request)
            )
        else:
            targets, warnings = await resolve_targets(self.store, wallet, chains)
            tasks = []
            for target in targets:
                if not self.router.usable(evm_chain(target.chain), "blockscout"):
                    warnings.append(
                        f"{target.chain}: fungible portfolio is partial; only explicit "
                        "or previously observed contracts can be queried"
                    )
                cached = await self.store.cache_get(
                    f"known:{target.chain}:{target.address}", int(time.time())
                )
                known = obj(JSON.validate_json(cached)) if cached else {}
                tasks.append(
                    BalanceTask(
                        target=target,
                        known=[Asset.model_validate(a) for a in known.values()]
                        if tokens is None
                        else [
                            Asset(
                                chain=target.chain,
                                kind="fungible",
                                id=t,
                                symbol=None,
                                name=None,
                                decimals=None,
                            )
                            for t in tokens
                        ],
                    )
                )
            state = BalanceState(tasks=tasks, warnings=warnings)
            if value:
                state.warnings.append(
                    "USD pricing is applied by the public cross-chain service; use its value flag"
                )
        steps = 0
        remaining = limit
        while (
            len(state.ready) < limit
            and state.index < len(state.tasks)
            and steps < 4
            and remaining > 0
        ):
            steps += 1
            task = state.tasks[state.index]
            target = task.target
            chain = evm_chain(target.chain)
            if not task.native_done:
                task.native_done = True
                remaining -= 1
                try:
                    response = await self.router.fetch(
                        chain, "account", "balance", {"address": target.address, "tag": "latest"}
                    )
                    state.warnings.extend(response.warnings)
                    state.ready.append(
                        normalize_balance(
                            chain,
                            target.address,
                            target.label,
                            response.data,
                            native_asset(chain),
                            response.provenance,
                        )
                    )
                except ProviderError as error:
                    state.warnings.append(f"{chain.key}: native balance {error.code}; {error.hint}")
            elif not task.portfolio_done and self.router.usable(chain, "blockscout"):
                try:
                    client = await self.router.blockscout(chain)
                    response = await client.portfolio(
                        chain, target.address, task.portfolio_cursor, remaining
                    )
                    data = obj(response.data)
                    portfolio_rows = records(data.get("items"))
                    if len(portfolio_rows) > remaining:
                        state.warnings.append(
                            f"{chain.key}: fixed portfolio page exceeded budget; "
                            "remainder buffered locally"
                        )
                    remaining -= len(portfolio_rows)
                    for row in portfolio_rows:
                        token = obj(row.get("token"))
                        if token.get("type") != "ERC-20":
                            continue
                        decimals = integer(token.get("decimals"))
                        if not 0 <= decimals <= 255:
                            raise ProviderError("invalid_response", "Invalid token decimals")
                        asset = Asset(
                            chain=chain.key,
                            kind="fungible",
                            id=validate_address(
                                chain.key, text(token.get("address_hash", token.get("address")))
                            ),
                            symbol=text(token.get("symbol")) or None,
                            name=text(token.get("name")) or None,
                            decimals=decimals,
                        )
                        if asset.id in task.seen_assets:
                            continue
                        task.seen_assets.add(asset.id)
                        state.ready.append(
                            normalize_balance(
                                chain,
                                target.address,
                                target.label,
                                row.get("value"),
                                asset,
                                response.provenance,
                            )
                        )
                    next_params = data.get("next_page_params")
                    if next_params is None:
                        task.portfolio_done = True
                        # Explicit tokens absent from the portfolio can still be queried directly.
                        task.known = (
                            [a for a in task.known if a.id not in task.seen_assets]
                            if tokens
                            else []
                        )
                    else:
                        new_cursor = {
                            k: "null" if v is None else str(v) for k, v in obj(next_params).items()
                        }
                        if new_cursor == task.portfolio_cursor:
                            raise ProviderError(
                                "invalid_response", "Portfolio pagination did not advance"
                            )
                        task.portfolio_cursor = new_cursor
                except ProviderError as error:
                    task.portfolio_done = True
                    state.warnings.append(
                        f"{chain.key}: portfolio incomplete ({error.code}); known tokens only"
                    )
            elif task.known_index < len(task.known):
                if not task.portfolio_done:
                    task.portfolio_done = True
                    state.warnings.append(
                        f"{chain.key}: full fungible portfolio unavailable; "
                        "only explicit or previously observed token contracts are queried"
                    )
                asset = task.known[task.known_index]
                task.known_index += 1
                if asset.id in task.seen_assets:
                    continue
                remaining -= 1
                try:
                    if asset.decimals is None:
                        metadata = await self.tokens.metadata(chain.key, asset.id)
                        asset = metadata.asset
                        state.warnings.extend(metadata.warnings)
                    if asset.decimals is None:
                        raise ProviderError("metadata_unavailable", "Token decimals are unknown")
                    response = await self.router.fetch(
                        chain,
                        "account",
                        "tokenbalance",
                        {"address": target.address, "contractaddress": asset.id, "tag": "latest"},
                    )
                    state.warnings.extend(response.warnings)
                    state.ready.append(
                        normalize_balance(
                            chain,
                            target.address,
                            target.label,
                            response.data,
                            asset,
                            response.provenance,
                        )
                    )
                except ProviderError as error:
                    state.warnings.append(
                        f"{chain.key}: {asset.id} balance unavailable ({error.code})"
                    )
            else:
                if not self.router.usable(chain, "blockscout"):
                    state.warnings.append(
                        f"{chain.key}: fungible portfolio is partial; "
                        "set BLOCKSCOUT_API_KEY where supported or pass tokens explicitly"
                    )
                state.index += 1
        items, state.ready = state.ready[:limit], state.ready[limit:]
        more = state.index < len(state.tasks) or bool(state.ready)
        state.warnings = list(dict.fromkeys(state.warnings))
        next_cursor = (
            await self.cursors.save(
                "balances", request, obj(JSON.validate_python(state.model_dump(mode="json")))
            )
            if more
            else None
        )
        return Page(items=items, next_cursor=next_cursor, warnings=state.warnings)
