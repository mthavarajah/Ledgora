"""Mainnet input validation for Blockchain.com's four documented networks."""

import re
from typing import Literal

import base58

from ledgora_mcp.safety import validate_address, validate_tx_hash

ExplorerNetwork = Literal["btc", "bch", "eth", "sol"]
_ALPHABET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def network(value: str) -> ExplorerNetwork:
    aliases: dict[str, ExplorerNetwork] = {
        "btc": "btc",
        "bitcoin": "btc",
        "bch": "bch",
        "bitcoin-cash": "bch",
        "eth": "eth",
        "ethereum": "eth",
        "sol": "sol",
        "solana": "sol",
    }
    try:
        return aliases[value.strip().lower()]
    except KeyError:
        raise ValueError("Blockchain.com supports btc, bch, eth and sol only") from None


def _polymod(values: list[int], generators: tuple[int, ...], bits: int) -> int:
    checksum = 1
    for value in values:
        top = checksum >> bits
        checksum = ((checksum & ((1 << bits) - 1)) << 5) ^ value
        for i, generator in enumerate(generators):
            if (top >> i) & 1:
                checksum ^= generator
    return checksum


def _convert(values: list[int]) -> bytes:
    result = bytearray()
    accumulator = bits = 0
    for value in values:
        accumulator = (accumulator << 5) | value
        bits += 5
        while bits >= 8:
            bits -= 8
            result.append((accumulator >> bits) & 255)
    if bits >= 5 or (accumulator & ((1 << bits) - 1)):
        raise ValueError("Invalid address padding")
    return bytes(result)


def address(chain: ExplorerNetwork, value: str) -> str:
    if chain in {"eth", "sol"}:
        return validate_address("ethereum" if chain == "eth" else "solana", value)
    if not isinstance(value, str) or not 14 <= len(value) <= 100 or value != value.strip():
        raise ValueError("Invalid mainnet address")
    try:
        decoded = base58.b58decode_check(value)
        if len(decoded) == 21 and decoded[0] in {0, 5}:
            return value
    except ValueError:
        pass
    if value.lower() != value and value.upper() != value:
        raise ValueError("Mixed-case encoded address")
    lowered = value.lower()
    if chain == "btc":
        if not lowered.startswith("bc1") or len(lowered) > 90:
            raise ValueError("Expected a Bitcoin mainnet address")
        hrp, payload = "bc", lowered[3:]
        try:
            digits = [_ALPHABET.index(c) for c in payload]
        except ValueError:
            raise ValueError("Invalid witness address alphabet") from None
        if len(digits) < 7 or digits[0] > 16:
            raise ValueError("Invalid witness version")
        expanded = [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp]
        checksum = _polymod(
            expanded + digits, (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3), 25
        )
        if checksum != (1 if digits[0] == 0 else 0x2BC830A3):
            raise ValueError("Invalid witness address checksum")
        program = _convert(digits[1:-6])
        if not 2 <= len(program) <= 40 or (digits[0] == 0 and len(program) not in {20, 32}):
            raise ValueError("Invalid witness program length")
        return lowered
    payload = lowered.removeprefix("bitcoincash:")
    if ":" in payload:
        raise ValueError("Expected a Bitcoin Cash mainnet address")
    try:
        digits = [_ALPHABET.index(c) for c in payload]
    except ValueError:
        raise ValueError("Invalid CashAddr alphabet") from None
    prefix = [ord(c) & 31 for c in "bitcoincash"] + [0]
    if (
        len(digits) < 9
        or _polymod(
            prefix + digits,
            (0x98F2BC8E61, 0x79B76D99E2, 0xF33E5FB3C4, 0xAE2EABE2A8, 0x1E4F43E470),
            35,
        )
        != 1
    ):
        raise ValueError("Invalid CashAddr checksum")
    decoded = _convert(digits[:-8])
    if not decoded or decoded[0] & 128 or decoded[0] >> 3 not in {0, 1}:
        raise ValueError("Unsupported CashAddr version")
    if len(decoded) - 1 != (20, 24, 28, 32, 40, 48, 56, 64)[decoded[0] & 7]:
        raise ValueError("Invalid CashAddr payload length")
    return "bitcoincash:" + payload


def tx_hash(chain: ExplorerNetwork, value: str) -> str:
    if chain in {"eth", "sol"}:
        return validate_tx_hash("ethereum" if chain == "eth" else "solana", value)
    if not re.fullmatch(r"[0-9a-fA-F]{64}", value):
        raise ValueError("Expected a 64-character transaction hash")
    return value.lower()
