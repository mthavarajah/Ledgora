import json
from pathlib import Path

for p in Path("tests/fixtures/defillama").glob("*.json"):
    r = json.loads(p.read_text())
    if p.stem == "chains":
        continue

    def trim(v, k=""):
        if isinstance(v, list):
            if not v:
                return []
            if k == "protocols":
                selected = v[:40]
            else:
                selected = (
                    v[-40:]
                    if k in {"tvl", "tokens", "tokensInUsd", "prices", "totalDataChart"}
                    or isinstance(v[0], dict)
                    and "date" in v[0]
                    else v[:40]
                )
            return [trim(x, k) for x in selected]
        if isinstance(v, dict):
            return {
                a: trim(b, a)
                for a, b in v.items()
                if a
                not in {
                    "totalDataChartBreakdown",
                    "hallmarks",
                    "tokensInUsdByChain",
                    "chainTvls",
                    "misrepresentedTokens",
                }
            }
        return v

    if p.stem == "protocols":
        r["data"] = [
            {
                k: v
                for k, v in x.items()
                if k
                in {
                    "id",
                    "slug",
                    "name",
                    "symbol",
                    "tvl",
                    "chains",
                    "category",
                    "chainTvls",
                    "change_1d",
                    "change_7d",
                }
            }
            for x in r["data"]
            if x.get("slug") in {"aave", "uniswap", "derive"} or "Base" in x.get("chains", [])
        ][:200]
    else:
        r["data"] = trim(r["data"])
    r["capture_note"] = (
        "Excerpt of actual response; lists trimmed for offline normalization; "
        "never an HTTP simulation."
    )
    p.write_text(json.dumps(r, indent=2) + "\n")
