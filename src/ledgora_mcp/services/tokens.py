"""EVM contracts, token metadata and free holder lists."""

from eth_utils.crypto import keccak
from pydantic import JsonValue

from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import JSON, integer, obj, records, text
from ledgora_mcp.models import (
    Amount,
    Asset,
    ContractInfo,
    Failure,
    Page,
    Provenance,
    TokenHolder,
    TokenInfo,
)
from ledgora_mcp.providers.etherscan_compat import EvmRouter, evm_chain
from ledgora_mcp.safety import clean_text, validate_address
from ledgora_mcp.services.evm_common import Cursors, binding, check_limit
from ledgora_mcp.store import Store


def decode_abi_text(value: JsonValue) -> str | None:
    encoded = text(value)
    try:
        if not encoded.startswith("0x") or len(encoded) > 32770:
            return None
        raw = bytes.fromhex(encoded[2:])
        if len(raw) == 32:
            return raw.rstrip(b"\0").decode("utf-8", errors="replace")
        if len(raw) < 64:
            return None
        offset = int.from_bytes(raw[:32], "big")
        if offset % 32 or offset + 32 > len(raw):
            return None
        size = int.from_bytes(raw[offset : offset + 32], "big")
        if size > 4096 or offset + 32 + size > len(raw):
            return None
        return raw[offset + 32 : offset + 32 + size].decode("utf-8", errors="replace")
    except ValueError:
        return None


def abi_entries(value: JsonValue) -> list[dict[str, JsonValue]]:
    try:
        return (
            records(JSON.validate_json(text(value))) if isinstance(value, str) else records(value)
        )
    except (ValueError, ProviderError):
        return []


def abi_type(parameter: dict[str, JsonValue]) -> str:
    kind = text(parameter.get("type"))
    if kind.startswith("tuple"):
        return (
            "("
            + ",".join(abi_type(p) for p in records(parameter.get("components", [])))
            + ")"
            + kind[5:]
        )
    return kind


def method_from_abi(data: str, entries: list[dict[str, JsonValue]]) -> str | None:
    if len(data) < 10 or data == "0x":
        return None
    for entry in entries:
        if entry.get("type") != "function":
            continue
        signature = (
            text(entry.get("name"))
            + "("
            + ",".join(abi_type(p) for p in records(entry.get("inputs", [])))
            + ")"
        )
        if "0x" + keccak(text=signature).hex()[:8] == data[:10].lower():
            return clean_text(signature, 256)
    return data[:10].lower()


class TokenService:
    def __init__(self, router: EvmRouter, store: Store) -> None:
        self.router = router
        self.cursors = Cursors(store)

    async def contract(self, chain: str, address: str) -> ContractInfo | Failure:
        try:
            return await self._contract(chain, address)
        except ProviderError as error:
            return error.output(chain)

    async def _contract(self, name: str, address: str) -> ContractInfo:
        chain = evm_chain(name)
        address = validate_address(chain.key, address)
        response = await self.router.fetch(
            chain, "contract", "getsourcecode", {"address": address}, ttl=604800
        )
        rows = records(response.data)
        if not rows:
            raise ProviderError("not_found", "Contract metadata was not found")
        row = rows[0]
        abi = abi_entries(row.get("ABI"))
        verified = bool(abi) or text(row.get("ABI")).strip() == "[]"
        warnings = list(response.warnings)
        creator, creation_tx = None, None
        try:
            creation = await self.router.fetch(
                chain, "contract", "getcontractcreation", {"contractaddresses": address}, ttl=604800
            )
            warnings.extend(creation.warnings)
            creators = records(creation.data)
            if creators:
                creator = text(creators[0].get("contractCreator")) or None
                creation_tx = text(creators[0].get("txHash")) or None
        except ProviderError as error:
            warnings.append(f"{chain.key}: creation metadata unavailable ({error.code})")
        return ContractInfo(
            chain=chain.key,
            address=address,
            verified=verified,
            name=text(row.get("ContractName")) or None,
            compiler=clean_text(text(row.get("CompilerVersion")), 128) or None,
            functions=sorted(
                {clean_text(text(x.get("name")), 128) for x in abi if x.get("type") == "function"}
            ),
            creator=creator,
            creation_tx=creation_tx,
            provenance=response.provenance,
            warnings=warnings,
        )

    async def info(self, name: str, token: str) -> TokenInfo | Failure:
        try:
            result = await self.metadata(name, token)
            chain = evm_chain(name)
            try:
                creation = await self.router.fetch(
                    chain,
                    "contract",
                    "getcontractcreation",
                    {"contractaddresses": result.asset.id},
                    ttl=604800,
                )
                rows = records(creation.data)
                if rows:
                    result.creator = text(rows[0].get("contractCreator")) or None
                result.warnings.extend(creation.warnings)
            except ProviderError as error:
                result.warnings.append(f"{chain.key}: token creator unavailable ({error.code})")
            if self.router.usable(chain, "blockscout"):
                try:
                    client = await self.router.blockscout(chain)
                    counters = await client.token_counters(chain, result.asset.id)
                    result.holder_count = integer(obj(counters.data).get("token_holders_count"))
                except ProviderError as error:
                    result.warnings.append(f"{chain.key}: holder count unavailable ({error.code})")
            else:
                result.warnings.append(
                    f"{chain.key}: free holder count unavailable without Blockscout"
                )
            return result
        except ProviderError as error:
            return error.output(name)

    async def metadata(self, name: str, token: str) -> TokenInfo:
        chain = evm_chain(name)
        token = validate_address(chain.key, token)
        warnings: list[str] = []
        decimals: int | None = None
        if self.router.usable(chain, "blockscout"):
            try:
                response = await self.router.fetch(
                    chain,
                    "token",
                    "getToken",
                    {"contractaddress": token},
                    ttl=30,
                    pinned="blockscout",
                )
                data = obj(response.data)
                nft = data.get("type") in {"ERC-721", "ERC-1155"}
                decimals = 0 if nft else integer(data.get("decimals"))
                if not 0 <= decimals <= 255:
                    raise ProviderError("invalid_response", "Invalid token decimals")
                asset = Asset(
                    chain=chain.key,
                    kind="nft" if nft else "fungible",
                    id=token,
                    name=text(data.get("name")) or None,
                    symbol=text(data.get("symbol")) or None,
                    decimals=decimals,
                )
                supply = (
                    None
                    if data.get("totalSupply") is None
                    else Amount.from_raw(
                        str(integer(data["totalSupply"])),
                        decimals,
                    )
                )
                return TokenInfo(
                    asset=asset,
                    supply=supply,
                    provenance=response.provenance,
                    warnings=response.warnings,
                )
            except ProviderError as error:
                warnings.append(
                    f"{chain.key}: Blockscout token metadata unavailable ({error.code})"
                )
        values: dict[str, JsonValue] = {}
        provenance: Provenance | None = None
        for field, selector in (
            ("decimals", "313ce567"),
            ("symbol", "95d89b41"),
            ("name", "06fdde03"),
            ("supply", "18160ddd"),
        ):
            try:
                response = await self.router.fetch(
                    chain,
                    "proxy",
                    "eth_call",
                    {"to": token, "data": "0x" + selector, "tag": "latest"},
                    ttl=604800 if field != "supply" else 30,
                )
                values[field] = response.data
                provenance = response.provenance
                warnings.extend(response.warnings)
            except ProviderError as error:
                warnings.append(f"{chain.key}: token {field} unavailable ({error.code})")
        if provenance is None:
            raise ProviderError(
                "unsupported_on_current_plan", "No provider could read this token's metadata"
            )
        decimals = None
        try:
            decimals = integer(values.get("decimals"))
            if not 0 <= decimals <= 255:
                raise ProviderError("invalid_response", "Invalid token decimals")
        except ProviderError:
            decimals = None
            warnings.append(f"{chain.key}: token decimals unknown; no amount scaling is guessed")
        supply = None
        if decimals is not None:
            try:
                supply = Amount.from_raw(str(integer(values.get("supply"))), decimals)
            except ProviderError:
                warnings.append(f"{chain.key}: total supply unavailable")
        return TokenInfo(
            asset=Asset(
                chain=chain.key,
                kind="fungible" if decimals is not None else "other",
                id=token,
                symbol=decode_abi_text(values.get("symbol")),
                name=decode_abi_text(values.get("name")),
                decimals=decimals,
            ),
            supply=supply,
            provenance=provenance,
            warnings=list(dict.fromkeys(warnings)),
        )

    async def holders(
        self,
        name: str,
        token: str,
        limit: int = 25,
        cursor: str | None = None,
    ) -> Page[TokenHolder] | Failure:
        check_limit(limit)
        try:
            chain = evm_chain(name)
            token = validate_address(chain.key, token)
            await self.router.blockscout(chain)
            request = binding("holders", {"chain": chain.key, "token": token, "limit": limit})
            state = await self.cursors.load(cursor, "holders", request) if cursor else {"page": 1}
            page = integer(state["page"])
            if page * limit > 10000:
                raise ProviderError(
                    "result_window_exceeded", "Holder pagination is limited to 10,000 records"
                )
            metadata = await self.metadata(chain.key, token)
            if metadata.asset.decimals is None:
                raise ProviderError(
                    "metadata_unavailable", "Token decimals are required to scale holder balances"
                )
            response = await self.router.fetch(
                chain,
                "token",
                "getTokenHolders",
                {"contractaddress": token, "page": str(page), "offset": str(limit)},
                pinned="blockscout",
            )
            rows = records(response.data)
            items = [
                TokenHolder(
                    chain=chain.key,
                    address=validate_address(chain.key, text(row.get("address"))),
                    rank=(page - 1) * limit + i + 1,
                    asset=metadata.asset,
                    amount=Amount.from_raw(str(integer(row.get("value"))), metadata.asset.decimals),
                    provenance=response.provenance,
                )
                for i, row in enumerate(rows[:limit])
            ]
            next_cursor = (
                await self.cursors.save("holders", request, {"page": page + 1})
                if len(rows) >= limit
                else None
            )
            return Page(
                items=items, next_cursor=next_cursor, warnings=response.warnings + metadata.warnings
            )
        except ProviderError as error:
            return error.output(name)
