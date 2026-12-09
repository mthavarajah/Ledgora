"""EVM head and gas reads with factual provider provenance."""

from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import integer, obj, timestamp
from ledgora_mcp.models import Amount, ChainStatus, Failure
from ledgora_mcp.providers.etherscan_compat import EvmRouter, evm_chain


class ChainStatusService:
    def __init__(self, router: EvmRouter) -> None:
        self.router = router

    async def get(self, name: str) -> ChainStatus | Failure:
        try:
            chain = evm_chain(name)
            latest = await self.router.fetch(chain, "proxy", "eth_blockNumber")
            number = integer(latest.data)
            response = await self.router.fetch(
                chain, "proxy", "eth_getBlockByNumber", {"tag": hex(number), "boolean": "false"}
            )
            block = obj(response.data)
            warnings = latest.warnings + response.warnings
            gas = None
            try:
                quote = await self.router.fetch(chain, "proxy", "eth_gasPrice")
                gas = Amount.from_raw(str(integer(quote.data)), chain.native_decimals)
                warnings.extend(quote.warnings)
            except ProviderError as error:
                warnings.append(f"{chain.key}: gas estimate unavailable ({error.code})")
            return ChainStatus(
                chain=chain.key,
                block=number,
                time=timestamp(block.get("timestamp")),
                gas_price=gas,
                provenance=response.provenance,
                warnings=warnings,
            )
        except ProviderError as error:
            return error.output(name)
