from ledgora_mcp.normalize.evm_logs import BATCH, SINGLE, TRANSFER, transfer_logs

A, B, TOKEN = ["0x" + digit * 40 for digit in ("1", "2", "a")]
HASH = "0x" + "f" * 64


def topic(address):
    return "0x" + address[2:].zfill(64)


def test_erc1155_single_and_batch_and_erc721_receipt_logs():
    logs = [
        {
            "address": TOKEN,
            "logIndex": "0x1",
            "topics": [SINGLE, topic(A), topic(A), topic(B)],
            "data": "0x" + f"{42:064x}{3:064x}",
        },
        {
            "address": TOKEN,
            "logIndex": "0x2",
            "topics": [BATCH, topic(A), topic(A), topic(B)],
            "data": "0x" + "".join(f"{word:064x}" for word in (64, 160, 2, 7, 8, 2, 3, 4)),
        },
        {
            "address": TOKEN,
            "logIndex": "0x3",
            "topics": [TRANSFER, topic(A), topic(B), "0x" + f"{123:064x}"],
            "data": "0x",
        },
    ]
    rows, warnings = transfer_logs({"logs": logs}, HASH, 100, 1700000000)
    assert warnings == []
    assert [r[0] for r in rows] == ["token1155tx", "token1155tx", "token1155tx", "tokennfttx"]
    assert [r[1]["tokenID"] for r in rows] == ["42", "7", "8", "123"]
    assert [r[1].get("tokenValue") for r in rows[:3]] == ["3", "3", "4"]


def test_malformed_transfer_log_is_visible_and_unknown_logs_are_ignored():
    rows, warnings = transfer_logs(
        {
            "logs": [
                {"topics": [TRANSFER, topic(A)], "data": "0x", "address": TOKEN, "logIndex": "0x0"},
                {"topics": ["0x" + "0" * 64], "data": "0x", "address": TOKEN, "logIndex": "0x1"},
            ]
        },
        HASH,
        100,
        1700000000,
    )
    assert not rows
    assert len(warnings) == 1 and "partial" in warnings[0]
