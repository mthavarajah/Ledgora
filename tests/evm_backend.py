"""Small HTTP fake with provider-shaped data and real block/page filtering."""

import json
from collections import Counter

import httpx

A, B, C, T, U = ["0x" + digit * 40 for digit in ("1", "2", "3", "a", "b")]
TX = "0x" + "f" * 64
NOW = 1700000000
ABI = [
    {
        "type": "function",
        "name": "transfer",
        "inputs": [{"name": "to", "type": "address"}, {"name": "amount", "type": "uint256"}],
        "outputs": [],
    }
]


def history_row(number, sender=A, recipient=B, **extra):
    return {
        "hash": "0x" + f"{number:064x}",
        "blockNumber": str(number),
        "timeStamp": str(NOW + number),
        "from": sender,
        "to": recipient,
        "value": "1000000000000000000",
        "gasUsed": "21000",
        "gasPrice": "1000000000",
        "isError": "0",
        "txreceipt_status": "1",
        "input": "0x",
        "transactionIndex": "0",
        **extra,
    }


class Backend:
    def __init__(self):
        self.history = {}
        self.chain_bounds = {}
        self.metadata = {
            T: {
                "name": "Test",
                "symbol": "TEST",
                "decimals": "6",
                "totalSupply": "1000000000",
                "type": "ERC-20",
            },
            U: {
                "name": "Other",
                "symbol": "TEST",
                "decimals": "18",
                "totalSupply": "1000000000000000000",
                "type": "ERC-20",
            },
        }
        self.calls = Counter()
        self.requests = []
        self.portfolio = []
        self.holders = [{"address": B, "value": "1000000"}, {"address": C, "value": "500000"}]
        self.tx = {
            "hash": TX,
            "from": A,
            "to": B,
            "blockNumber": "0x64",
            "transactionIndex": "0x0",
            "value": "0xde0b6b3a7640000",
            "gasPrice": "0x3b9aca00",
            "input": "0x",
        }
        self.receipt = {
            "transactionHash": TX,
            "blockNumber": "0x64",
            "status": "0x1",
            "gasUsed": "0x5208",
            "effectiveGasPrice": "0x3b9aca00",
            "logs": [],
        }
        self.internals = []
        self.fail = {}

    def __call__(self, request):
        self.requests.append(request)
        params = dict(request.url.params)
        if request.method == "POST":
            body = json.loads(request.content)
            action = body["method"]
            args = body["params"]
            if action in {"eth_getTransactionByHash", "eth_getTransactionReceipt"}:
                params["txhash"] = args[0]
            elif action == "eth_getBlockByNumber":
                params["tag"] = args[0]
            elif action == "eth_call":
                params.update(args[0])
            elif action == "eth_getCode":
                params["address"] = args[0]
        else:
            action = params.get("action", "portfolio")
        chain_id = params.get("chainid", params.get("chain_id", request.url.path.split("/")[1]))
        self.calls[action] += 1
        if action in self.fail:
            return httpx.Response(
                200, json={"status": "0", "message": "NOTOK", "result": self.fail[action]}
            )
        result = None
        if action == "portfolio" and request.url.path.endswith("/counters"):
            return httpx.Response(200, json={"token_holders_count": "42", "transfers_count": "100"})
        if action == "portfolio":
            start = int(params.get("id", 0))
            size = int(params.get("items_count", 2))
            items = self.portfolio[start : start + size]
            next_page = (
                {"id": str(start + size), "items_count": str(size)}
                if start + size < len(self.portfolio)
                else None
            )
            return httpx.Response(200, json={"items": items, "next_page_params": next_page})
        if action == "getblocknobytime":
            if chain_id in self.chain_bounds:
                low, high = self.chain_bounds[chain_id]
                result = str(low if int(params["timestamp"]) == NOW else high)
            else:
                result = str(max(0, int(params["timestamp"]) - NOW))
        elif action == "balance":
            result = "2000000000000000000"
        elif action == "tokenbalance":
            result = "1000000"
        elif action in {"txlist", "txlistinternal", "tokentx", "tokennfttx", "token1155tx"}:
            if "txhash" in params:
                rows = self.internals
            else:
                rows = self.history.get(
                    (chain_id, params.get("address", A), action),
                    self.history.get((params.get("address", A), action), []),
                )
                rows = [
                    r
                    for r in rows
                    if int(params.get("startblock", 0))
                    <= int(r["blockNumber"])
                    <= int(params.get("endblock", 999999999))
                ]
            rows = sorted(
                rows, key=lambda r: int(r["blockNumber"]), reverse=params.get("sort") != "asc"
            )
            offset = int(params.get("offset", 10000 if "txhash" in params else 25))
            start = (int(params.get("page", 1)) - 1) * offset
            result = rows[start : start + offset]
        elif action == "getToken":
            result = self.metadata[params["contractaddress"]]
        elif action == "getTokenHolders":
            size = int(params["offset"])
            start = (int(params["page"]) - 1) * size
            result = self.holders[start : start + size]
        elif action == "getsourcecode":
            result = [
                {
                    "ABI": json.dumps(ABI),
                    "ContractName": "Example",
                    "CompilerVersion": "v0.8.0",
                    "SourceCode": "contract Example {}",
                }
            ]
        elif action == "getcontractcreation":
            result = [{"contractCreator": C, "txHash": TX}]
        elif action == "getabi":
            result = json.dumps(ABI)
        elif action == "eth_call":
            token = self.metadata[params["to"]]
            selector = params["data"][2:10]
            if selector in {"313ce567", "18160ddd"}:
                number = token["decimals"] if selector == "313ce567" else token["totalSupply"]
                result = "0x" + f"{int(number):064x}"
            else:
                value = token["symbol"] if selector == "95d89b41" else token["name"]
                raw = value.encode()
                result = (
                    "0x"
                    + f"{32:064x}{len(raw):064x}"
                    + raw.hex().ljust(((len(raw) + 31) // 32) * 64, "0")
                )
        elif action == "eth_blockNumber":
            result = "0x64"
        elif action == "eth_getBlockByNumber":
            result = {"number": params["tag"], "timestamp": hex(NOW + int(params["tag"], 16))}
        elif action == "eth_gasPrice":
            result = "0x3b9aca00"
        elif action == "eth_getTransactionByHash":
            result = self.tx
        elif action == "eth_getTransactionReceipt":
            result = self.receipt
        elif action == "eth_getCode":
            result = "0x6000"
        else:
            raise AssertionError(f"Unexpected read action: {action}")
        return httpx.Response(200, json={"status": "1", "message": "OK", "result": result})
