# Ledgora

Read-only MCP server for blockchain activity, DeFi analytics and market data. Query
wallet balances, transactions, token holdings, protocol TVL and prices from your MCP client.
No signing, trading or transaction broadcasting.

Supports Ethereum, Base, Arbitrum, BNB Smart Chain, Polygon, Avalanche, Optimism,
Solana, TRON, Hyperliquid and NEAR. Blockchain.com tools add Bitcoin and Bitcoin Cash
explorer reads; these are separate from saved-wallet aggregation. DeFi and market data
come from DefiLlama and CoinMarketCap.

## Setup

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```sh
git clone https://github.com/mthavarajah/Ledgora.git
cd Ledgora
uv sync --locked
cp .env.example .env
```

Add provider API keys to `.env`. All settings are listed in [.env.example](.env.example).
DefiLlama's free endpoints need no key; BscScan uses `ETHERSCAN_API_KEY`.
Provider features depend on your API plan. Keep real keys out of commits.

To start the stdio server manually:

```sh
uv run ledgora-mcp
```

It waits for an MCP client. Claude starts it automatically with the configuration below.

## Claude Desktop

Add this to `claude_desktop_config.json`, replacing `/ABS/PATH/Ledgora` with your project path:

```json
{
  "mcpServers": {
    "ledgora": {
      "command": "uv",
      "args": [
        "--directory", "/ABS/PATH/Ledgora",
        "run", "--locked", "ledgora-mcp",
        "--env-file", "/ABS/PATH/Ledgora/.env"
      ]
    }
  }
}
```

On macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`.
Use the absolute path to `uv` if Claude cannot find it, then restart Claude Desktop.

## Claude Code

```sh
claude mcp add ledgora -- uv --directory /ABS/PATH/Ledgora run --locked ledgora-mcp --env-file /ABS/PATH/Ledgora/.env
```

## Example requests

- “Save this address as treasury on Ethereum and Base.”
- “Show treasury's balances and activity from the last seven days.”
- “Explain this transaction on Solana.”
- “Compare Aave and Uniswap fees over the last month.”

## Development

```sh
uv run ruff check .
uv run ruff format --check .
uv run mypy --strict src/
uv run pytest
```

Default tests run offline. Provider verification and remote HTTP setup are documented in
[docs/](docs/). Powered by Nearblocks.io APIs; Etherscan data is provided by Etherscan.
