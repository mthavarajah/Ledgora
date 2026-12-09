"""Bounded local pagination with tool-scoped opaque cursors."""

import base64
import binascii
import json
from typing import TypeVar

from ledgora_mcp.models import Page

T = TypeVar("T")


def paginate(items: list[T], limit: int, cursor: str | None, scope: str) -> Page[T]:
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("limit must be between 1 and 200")
    offset = 0
    if cursor is not None:
        try:
            if len(cursor) > 1024:
                raise ValueError
            decoded = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
            if not isinstance(decoded, dict) or decoded.get("scope") != scope:
                raise ValueError
            offset = decoded["offset"]
            if type(offset) is not int or offset < 0:
                raise ValueError
        except (ValueError, KeyError, TypeError, binascii.Error, UnicodeError):
            raise ValueError("Invalid cursor for this list") from None
    end = offset + limit
    next_cursor = None
    if end < len(items):
        next_cursor = base64.urlsafe_b64encode(
            json.dumps({"scope": scope, "offset": end}).encode()
        ).decode()
    return Page[T](items=items[offset:end], next_cursor=next_cursor, warnings=[])
