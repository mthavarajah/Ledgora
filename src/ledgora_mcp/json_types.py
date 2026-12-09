"""Narrow untrusted JSON without allowing floating point into monetary paths."""

import re
from datetime import UTC, datetime

from pydantic import JsonValue, RootModel

from ledgora_mcp.errors import ProviderError


class _Document(RootModel[JsonValue]):
    pass


class JSON:
    @staticmethod
    def validate_json(value: str | bytes) -> JsonValue:
        return _Document.model_validate_json(value).root

    @staticmethod
    def validate_python(value: object) -> JsonValue:
        return _Document.model_validate(value).root


def obj(value: JsonValue) -> dict[str, JsonValue]:
    if not isinstance(value, dict):
        raise ProviderError("invalid_response", "Provider returned an unexpected object shape")
    return value


def records(value: JsonValue) -> list[dict[str, JsonValue]]:
    if not isinstance(value, list):
        raise ProviderError("invalid_response", "Provider returned an unexpected list shape")
    return [obj(item) for item in value]


def text(value: JsonValue, default: str = "") -> str:
    return value if isinstance(value, str) else default


def integer(value: JsonValue) -> int:
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and re.fullmatch(r"(?:0x[0-9a-fA-F]+|[0-9]+)", value):
        return int(value, 16 if value.startswith("0x") else 10)
    raise ProviderError(
        "invalid_response", "Provider returned an invalid integer; floats are rejected"
    )


def timestamp(value: JsonValue) -> datetime:
    try:
        return datetime.fromtimestamp(integer(value), UTC)
    except (OverflowError, OSError, ValueError):
        raise ProviderError("invalid_response", "Provider returned an invalid timestamp") from None
