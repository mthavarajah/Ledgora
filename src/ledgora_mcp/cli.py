"""Launch stdio by default or authenticated HTTP without secrets on command lines."""

import argparse
import logging
import os
from pathlib import Path

from ledgora_mcp.config import Settings
from ledgora_mcp.http import configure_logging


def main() -> None:
    try:
        run()
    except KeyboardInterrupt:
        # The SDK unwinds its async resources first. Preserve the conventional interrupt
        # exit status without writing a traceback or corrupting the MCP stdout channel.
        raise SystemExit(130) from None


def run() -> None:
    parser = argparse.ArgumentParser(description="Ledgora read-only MCP server")
    parser.add_argument(
        "--http", action="store_true", help="Serve authenticated Streamable HTTP at /mcp"
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        help="Read this .env file (defaults to .env in the working directory)",
    )
    args = parser.parse_args()
    from ledgora_mcp.environment import load_environment

    try:
        load_environment(args.env_file)
    except ValueError as error:
        parser.error(str(error))
    settings = Settings.from_env()
    secrets = (
        settings.etherscan_api_key,
        settings.blockscout_api_key,
        settings.routescan_api_key,
        settings.solscan_api_key,
        settings.tronscan_api_key,
        settings.nearblocks_api_key,
        settings.defillama_api_key,
        settings.cmc_api_key,
        settings.blockchain_api_key,
        settings.solana_rpc_url,
        os.environ.get("LEDGORA_OAUTH_CLIENT_SECRET", ""),
    )
    configure_logging(settings.log_level, secrets)
    logging.getLogger("mcp").setLevel(logging.INFO)
    logging.getLogger("websockets").setLevel(logging.WARNING)
    if not args.http:
        from ledgora_mcp.server import create_server
        from ledgora_mcp.stdio import run_stdio

        run_stdio(create_server(settings))
        return
    import uvicorn

    from ledgora_mcp.transport import create_http_app
    from ledgora_mcp.transport_config import HTTPSettings

    try:
        config = HTTPSettings.from_env(os.environ)
    except ValueError:
        parser.error(
            "Invalid HTTP configuration; set per-user key digests or complete "
            "OAuth settings and an HTTPS public URL for remote use"
        )
    uvicorn.run(
        create_http_app(settings, config),
        host=config.host,
        port=config.port,
        access_log=False,
        proxy_headers=False,
        log_config=None,
    )
