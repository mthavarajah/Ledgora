"""Fixed-host REST reads with exact JSON numbers and safe provenance."""

from collections.abc import Callable

from pydantic import JsonValue

from ledgora_mcp.http import ProviderHTTP
from ledgora_mcp.models import Provenance
from ledgora_mcp.providers.etherscan_compat import RawResult
from ledgora_mcp.store import Store


class RESTReader:
    def __init__(
        self,
        provider: str,
        chain: str,
        base: str,
        store: Store,
        headers: dict[str, str] | None = None,
        *,
        rate: float | None = None,
    ) -> None:
        self.provider, self.chain, self.base = provider, chain, base
        self.http = ProviderHTTP(provider, store, rate=rate)
        self.headers = headers or {}

    async def close(self) -> None:
        await self.http.close()

    async def _get(
        self,
        path: str,
        params: dict[str, str],
        *,
        ttl: int = 30,
        validate: Callable[[JsonValue], None] | None = None,
        explorer: str | None = None,
        cache_ttl: Callable[[JsonValue], int] | None = None,
    ) -> RawResult:
        result = await self.http.request(
            self.chain,
            path,
            self.base + path,
            params,
            headers=self.headers,
            mode="rest",
            ttl=ttl,
            exact_numbers=True,
            validate_response=validate,
            cache_ttl=cache_ttl,
        )
        return RawResult(
            result.data,
            Provenance(
                provider=self.provider,
                endpoint="GET " + path,
                fetched_at=result.fetched_at,
                explorer_url=explorer,
            ),
            [],
        )
