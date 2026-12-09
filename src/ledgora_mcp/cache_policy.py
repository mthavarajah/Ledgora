"""Cache finalized history longer only when the response establishes settled data."""

import time

from pydantic import JsonValue

CURRENT_TTL = 30
HISTORY_TTL = 86400
METADATA_TTL = 604800
ABI_TTL = 2592000


def transaction_ttl(provider: str, data: JsonValue) -> int:
    if not isinstance(data, dict):
        return 0
    if provider == "solana_rpc":
        # The RPC adapter always requests finalized commitment.
        return HISTORY_TTL if isinstance(data.get("meta"), dict) else 0
    if provider == "tronscan":
        if data.get("confirmed") is not True:
            return 0
        confirmations = data.get("confirmations")
        return HISTORY_TTL if type(confirmations) is int and confirmations >= 100 else CURRENT_TTL
    # NearBlocks is an indexer: newly indexed receipts can still be incomplete.
    if provider == "nearblocks":
        value = data.get("data")
        if not isinstance(value, dict):
            return CURRENT_TTL
        stamp = value.get("block_timestamp")
        block = value.get("block")
        if stamp is None and isinstance(block, dict):
            stamp = block.get("block_timestamp")
        if (
            isinstance(stamp, str)
            and stamp.isdigit()
            and int(stamp) // 10**9 < int(time.time()) - 86400
        ):
            outcome = value.get("outcomes", value.get("outcome"))
            if isinstance(outcome, dict) and type(outcome.get("status")) is bool:
                return HISTORY_TTL
    return CURRENT_TTL
