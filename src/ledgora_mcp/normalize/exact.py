"""Exact decimal magnitudes and integer timestamp conversions for explorer data."""

import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from pydantic import JsonValue

from ledgora_mcp.errors import ProviderError
from ledgora_mcp.json_types import integer
from ledgora_mcp.models import Amount


def number(value: JsonValue) -> Decimal:
    if type(value) is int:
        value = str(value)
    if (
        not isinstance(value, str)
        or len(value) > 512
        or not re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?", value)
    ):
        raise ProviderError(
            "invalid_response", "Expected an exact decimal string; floats are rejected"
        )
    parsed = Decimal(value)
    exponent = parsed.as_tuple().exponent
    if not isinstance(exponent, int) or abs(exponent) > 255:
        raise ProviderError("invalid_response", "Unsupported decimal precision")
    return parsed


def magnitude(value: JsonValue) -> Amount:
    parsed = number(value).copy_abs()
    rendered = format(parsed, "f")
    whole, _, fraction = rendered.partition(".")
    fraction = fraction.rstrip("0")
    return Amount.from_raw((whole + fraction).lstrip("0") or "0", len(fraction))


def epoch_time(value: JsonValue, scale: int) -> datetime:
    raw = integer(value)
    seconds, remainder = divmod(raw, scale)
    try:
        return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(
            seconds=seconds, microseconds=remainder * 1000000 // scale
        )
    except OverflowError:
        raise ProviderError("invalid_response", "Explorer timestamp is out of range") from None
