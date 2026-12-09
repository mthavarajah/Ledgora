import json
import re
import sys
from pathlib import Path

base = Path(sys.argv[1])  # directory containing official free, pro and cmc-schema.json downloads
routes = {}
for filename in ["free", "pro"]:
    text = (base / filename).read_text()
    for m in re.finditer(r"^### GET (\S+)\s*$", text, re.M):
        path = m[1]
        section = text[m.end() :]
        section = (
            section[: re.search(r"^###? ", section, re.M).start()]
            if re.search(r"^###? ", section, re.M)
            else section
        )
        if any(x in path.lower() for x in ["equities", "preipo", "pre-ipo", "/usage/"]):
            continue
        fields = {}
        for p in re.finditer(r"^\s*- `([^`]+)` \((query|path), ([^,)]+), ([^)]+)\)", section, re.M):
            if p[2] == "query":
                fields[p[1]] = {"type": p[3], "required": p[4] == "required"}
        host = re.search(r"\*\*Base URL:\*\* `([^`]+)`", section)
        pro = re.search(r"\*\*With an API key:\*\* `https://pro-api.llama.fi([^`]*)`", section)
        if filename == "free":
            host = host[1] if host else "https://api.llama.fi"
            routes[path] = {
                "host": host,
                "pro_path": pro[1] if pro else "/api" + path,
                "fields": fields,
                "pro_only": False,
            }
        elif path not in routes:
            routes[path] = {
                "host": "https://pro-api.llama.fi",
                "pro_path": path,
                "fields": fields,
                "pro_only": True,
            }
# Unambiguous exact templates from the official indexes, no URL/body supplied by callers.
# Deprecated free yield routes are Pro-only. The /chart price route owns this shape.
routes.pop("/chart/{pool}", None)
for spec in routes.values():
    if spec["host"] == "https://yields.llama.fi":
        spec["pro_only"] = True
Path("src/ledgora_mcp/providers/defillama_specs.json").write_text(
    json.dumps(routes, indent=2) + "\n"
)
j = json.loads((base / "cmc-schema.json").read_text())


def ref(s, depth=0):
    if depth > 12:
        return {}
    if isinstance(s, dict):
        if "$ref" in s:
            o = j
            for p in s["$ref"][2:].split("/"):
                o = o[p]
            return ref(o, depth + 1)
        return {
            k: ref(v, depth + 1)
            for k, v in s.items()
            if k
            in {
                "type",
                "properties",
                "items",
                "required",
                "enum",
                "minimum",
                "maximum",
                "maxItems",
                "additionalProperties",
                "oneOf",
                "anyOf",
            }
            or depth > 0
            and k
            not in {
                "description",
                "example",
                "examples",
                "externalDocs",
                "title",
                "default",
                "format",
            }
        }
    if isinstance(s, list):
        return [ref(v, depth + 1) for v in s]
    return s


# Only the endpoint families in AGENTS.md, plus read-only DEX platform discovery.
paths = {}
for path, ops in j["paths"].items():
    if not re.match(
        r"^/v[1-5]/(?:fiat/map$|cryptocurrency/|simple/price|global-metrics/|fear-and-greed/|index/|exchange/|derivatives/liquidations/|dex/(?:spot-pairs/latest|pairs/quotes/latest|networks/list$|token$|token/price|holders/(?:count|detail)$|platform/list$)|tools/price-conversion|key/info$|altcoin-season-index/)",
        path,
    ):
        continue
    if any(
        x in path
        for x in ["/airdrops", "/airdrop", "/assets", "listings/historical", "quotes/historical"]
    ) and path not in {
        "/v3/cryptocurrency/quotes/historical",
        "/v1/global-metrics/quotes/historical",
    }:
        continue
    for method, op in ops.items():
        if method not in ["get", "post"]:
            continue
        fields = {
            p["name"]: {
                **{
                    k: v
                    for k, v in p.get("schema", {}).items()
                    if k in {"type", "enum", "minimum", "maximum", "maxItems"}
                },
                "required": p.get("required", False),
            }
            for p in op.get("parameters", [])
        }
        body = (
            op.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema")
        )
        paths[path] = {
            "method": method.upper(),
            "keyless": op.get("x-keyless", False),
            "fields": fields,
            "body": ref(body) if body else None,
        }
Path("src/ledgora_mcp/providers/cmc_specs.json").write_text(json.dumps(paths, indent=2) + "\n")
print("Llama routes", len(routes), "CMC routes", len(paths))
