"""Allowlisted, finalized Solana reads. No signing SDK or transaction submission."""

import hashlib
from urllib.parse import urlsplit

from pydantic import JsonValue

from ledgora_mcp.cache_policy import transaction_ttl
from ledgora_mcp.config import Settings
from ledgora_mcp.http import ProviderHTTP
from ledgora_mcp.models import Provenance
from ledgora_mcp.providers.etherscan_compat import RawResult
from ledgora_mcp.safety import validate_address, validate_tx_hash
from ledgora_mcp.store import Store

TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
READS = frozenset(
    {
        "getBalance",
        "getTokenAccountsByOwner",
        "getSignaturesForAddress",
        "getTransaction",
        "getTokenLargestAccounts",
        "getTokenSupply",
        "getAccountInfo",
        "getSlot",
        "getBlockTime",
    }
)


class SolanaRPC:
    def __init__(self, settings: Settings, store: Store) -> None:
        parsed = urlsplit(settings.solana_rpc_url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("SOLANA_RPC_URL must be an HTTPS URL without user information")
        self.url = settings.solana_rpc_url
        # Distinct configured endpoints must not reuse another RPC's cached responses.
        self.namespace = "solana:" + hashlib.sha256(self.url.encode()).hexdigest()
        self.http = ProviderHTTP("solana_rpc", store, rate=settings.solana_rpc_rps)

    async def close(self) -> None:
        await self.http.close()

    async def read(
        self,
        method: str,
        address: str | None = None,
        *,
        before: str | None = None,
        limit: int = 10,
        program: str | None = None,
        slot: int | None = None,
    ) -> RawResult:
        if method not in READS:
            raise ValueError("Only allowlisted Solana RPC reads are supported")
        options: dict[str, JsonValue] = {"commitment": "finalized"}
        params: list[JsonValue] = []
        if method == "getBlockTime":
            if type(slot) is not int or slot < 0:
                raise ValueError("A nonnegative slot is required")
            params = [slot]
        elif method == "getSlot":
            params = [options]
        else:
            if address is None:
                raise ValueError("Address or signature is required")
            address = (
                validate_tx_hash("solana", address)
                if method == "getTransaction"
                else validate_address("solana", address)
            )
            if method in {"getAccountInfo", "getTokenAccountsByOwner", "getTransaction"}:
                options["encoding"] = "jsonParsed"
            if method == "getTransaction":
                options["maxSupportedTransactionVersion"] = 1
            if method == "getSignaturesForAddress":
                if type(limit) is not int or not 1 <= limit <= 200:
                    raise ValueError("Signature limit must be between 1 and 200")
                options["limit"] = limit
                if before is not None:
                    options["before"] = validate_tx_hash("solana", before)
            if method == "getTokenAccountsByOwner":
                if program not in {TOKEN_PROGRAM, TOKEN_2022_PROGRAM}:
                    raise ValueError("A supported SPL token program is required")
                params = [address, {"programId": program}, options]
            else:
                params = [address, options]
        result = await self.http.request(
            self.namespace,
            method,
            self.url,
            {},
            body={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
            ttl=30,
            cache_ttl=(lambda data: transaction_ttl("solana_rpc", data))
            if method == "getTransaction"
            else None,
        )
        return RawResult(
            data=result.data,
            provenance=Provenance(
                provider="solana_rpc",
                endpoint=method,
                fetched_at=result.fetched_at,
                explorer_url=f"https://solscan.io/tx/{address}"
                if method == "getTransaction"
                else None,
            ),
            warnings=[],
        )
