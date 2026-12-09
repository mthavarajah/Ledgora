"""Frozen official endpoint contracts; never fetch schemas at server startup."""

import json
import re
from functools import lru_cache
from importlib.resources import files

from pydantic import JsonValue

from ledgora_mcp.json_types import JSON, obj


@lru_cache(maxsize=2)
def contracts(source: str) -> dict[str, JsonValue]:
    filename = "defillama_specs.json" if source == "defillama" else "cmc_specs.json"
    return obj(JSON.validate_json(files("ledgora_mcp.providers").joinpath(filename).read_text()))


def endpoint(source: str, path: str) -> tuple[str, dict[str, JsonValue]]:
    if (
        len(path) > 16384
        or not path.startswith("/")
        or any(p in path for p in ["..", "\\", "%", "?", "#", "//"])
    ):
        raise ValueError("Invalid market API path")
    routes = contracts(source)
    for template in sorted(routes, key=lambda t: (t.count("{"), -len(t))):
        value = routes[template]
        pattern = re.escape(template)
        pattern = re.sub(r"\\\{[^{}]+\\\}", r"([A-Za-z0-9_:,. -]+)", pattern)
        match = re.fullmatch(pattern, path)
        if match:
            names = re.findall(r"\{([^{}]+)\}", template)
            arguments = dict(zip(names, match.groups(), strict=True))
            if "metric" in arguments and arguments["metric"] not in {
                "fees",
                "liquidations",
                "dexs",
                "derivatives",
                "options",
                "aggregators",
                "bridge-aggregators",
                "bridges",
                "open-interest",
                "normalized-volume",
                "active-users",
            }:
                raise ValueError("Unsupported documented DeFi metric")
            return template, obj(value)
    raise ValueError("Not an allowlisted documented market read")


def parameters(
    spec: dict[str, JsonValue], params: dict[str, JsonValue], *, body: bool = False
) -> dict[str, JsonValue]:
    fields = obj(spec.get("fields") or {})
    schema = obj(spec.get("body") or {})
    if body:
        fields = obj(schema.get("properties") or {})
    if not set(params) <= set(fields):
        raise ValueError("Unknown market query fields")
    for key, value in fields.items():
        rule = obj(value)
        if rule.get("required") is True and key not in params:
            raise ValueError("Missing required market query fields")

    required = schema.get("required") if body else []
    if isinstance(required, list) and any(k not in params for k in required if isinstance(k, str)):
        raise ValueError("Missing required market body fields")

    def check(value: JsonValue, rule: dict[str, JsonValue], depth: int = 0) -> None:
        if depth > 8:
            raise ValueError("Market request nesting limit exceeded")
        kind = rule.get("type")
        allowed = rule.get("enum")
        if isinstance(allowed, list) and value not in allowed:
            raise ValueError("Unsupported market query value")
        if kind == "object":
            data = obj(value)
            props = obj(rule.get("properties") or {})
            if not set(data) <= set(props):
                raise ValueError("Unknown nested market request fields")
            required = rule.get("required")
            if isinstance(required, list) and any(
                k not in data for k in required if isinstance(k, str)
            ):
                raise ValueError("Missing nested market request fields")
            for k, v in data.items():
                check(v, obj(props[k]), depth + 1)
        elif kind == "array":
            if not isinstance(value, list) or len(value) > 200:
                raise ValueError("Market arrays are capped at 200")
            for v in value:
                check(v, obj(rule.get("items") or {}), depth + 1)
        elif kind in {"integer", "number"}:
            if type(value) is not int and not (
                isinstance(value, str) and re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", value)
            ):
                raise ValueError("Market numbers must be exact strings or integers")
        elif kind == "boolean":
            if type(value) is not bool:
                raise ValueError("Expected a boolean market query field")
        elif value is not None and not isinstance(value, str) and type(value) not in {int, bool}:
            raise ValueError("Market scalar fields must be strings/integers/booleans")
        if isinstance(value, str) and (len(value) > 65536 or any(ord(c) < 32 for c in value)):
            raise ValueError("Invalid market query text")

    for key, value in params.items():
        check(value, obj(fields[key]))
    return params


def query_strings(params: dict[str, JsonValue]) -> dict[str, str]:
    return {
        k: "true"
        if v is True
        else "false"
        if v is False
        else str(v)
        if isinstance(v, (str, int))
        else json.dumps(v, separators=(",", ":"))
        for k, v in params.items()
    }
