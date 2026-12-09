"""Load a chosen local .env without overriding explicit process environment values."""

import os
from pathlib import Path

from dotenv import dotenv_values
from dotenv.parser import parse_stream


def load_environment(path: Path | None = None) -> None:
    selected = path if path is not None else Path.cwd() / ".env"
    if not selected.is_file():
        if path is not None:
            raise ValueError("The requested environment file does not exist")
        return
    with selected.open(encoding="utf-8") as stream:
        seen = set()
        for binding in parse_stream(stream):
            if binding.error:
                raise ValueError("Invalid .env syntax; check assignment and quoting")
            if binding.key is not None:
                if binding.key in seen:
                    raise ValueError("Duplicate variable in .env; keep one assignment per variable")
                seen.add(binding.key)
    for name, value in dotenv_values(selected, interpolate=False).items():
        if value is not None:
            os.environ.setdefault(name, value)
