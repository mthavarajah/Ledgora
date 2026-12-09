"""Decode standard transfer events only; arbitrary logs remain uninterpreted."""

from eth_utils.crypto import keccak
from pydantic import JsonValue

from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import integer, records, text
from ledgora_mcp.safety import validate_address

TRANSFER = "0x" + keccak(text="Transfer(address,address,uint256)").hex()
SINGLE = "0x" + keccak(text="TransferSingle(address,address,address,uint256,uint256)").hex()
BATCH = "0x" + keccak(text="TransferBatch(address,address,address,uint256[],uint256[])").hex()


def _word(data: bytes, index: int) -> int:
    start = index * 32
    if start < 0 or start + 32 > len(data):
        raise ValueError("Invalid ABI word")
    return int.from_bytes(data[start : start + 32], "big")


def _array(data: bytes, offset: int) -> list[int]:
    if offset % 32:
        raise ValueError("Invalid ABI offset")
    size = _word(data, offset // 32)
    if size > 10000 or offset + (size + 1) * 32 > len(data):
        raise ValueError("Invalid ABI array")
    return [_word(data, offset // 32 + i + 1) for i in range(size)]


def transfer_logs(
    receipt: dict[str, JsonValue],
    tx_hash: str,
    block: int,
    timestamp: int,
) -> tuple[list[tuple[str, dict[str, JsonValue]]], list[str]]:
    output: list[tuple[str, dict[str, JsonValue]]] = []
    warnings: list[str] = []
    for log in records(receipt.get("logs", [])):
        topics_value = log.get("topics")
        if not isinstance(topics_value, list):
            warnings.append("Malformed receipt log topics were not decoded")
            continue
        topics = [text(t).lower() for t in topics_value]
        if not topics or topics[0] not in {TRANSFER, SINGLE, BATCH} or log.get("removed") is True:
            continue
        try:
            token = validate_address("ethereum", text(log.get("address")))
            if any(len(t) != 66 for t in topics):
                raise ValueError
            data = bytes.fromhex(text(log.get("data"), "0x")[2:])
            is_1155 = topics[0] in {SINGLE, BATCH}
            sender_index, recipient_index = (2, 3) if is_1155 else (1, 2)
            sender = validate_address("ethereum", "0x" + topics[sender_index][-40:])
            recipient = validate_address("ethereum", "0x" + topics[recipient_index][-40:])
            base: dict[str, JsonValue] = {
                "hash": tx_hash,
                "blockNumber": str(block),
                "timeStamp": str(timestamp),
                "from": sender,
                "to": recipient,
                "contractAddress": token,
                "logIndex": str(integer(log.get("logIndex"))),
            }
            if is_1155:
                if len(topics) != 4:
                    raise ValueError
                pairs = (
                    [(_word(data, 0), _word(data, 1))]
                    if topics[0] == SINGLE
                    else list(
                        zip(_array(data, _word(data, 0)), _array(data, _word(data, 1)), strict=True)
                    )
                )
                output.extend(
                    ("token1155tx", {**base, "tokenID": str(token_id), "tokenValue": str(value)})
                    for token_id, value in pairs
                )
            elif len(topics) == 4:
                output.append(("tokennfttx", {**base, "tokenID": str(integer(topics[3]))}))
            elif len(topics) == 3 and len(data) == 32:
                output.append(("tokentx", {**base, "value": str(_word(data, 0))}))
            else:
                raise ValueError
        except (ValueError, IndexError, ProviderError):
            warnings.append(
                "Malformed standard transfer log was not decoded; movements are partial"
            )
    return output, warnings
