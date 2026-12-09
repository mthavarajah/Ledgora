"""Cancellable POSIX stdin for SDK stdio; keep MCP framing and lifecycle unchanged."""

import asyncio
import os
import stat
import sys
from collections.abc import AsyncIterator
from typing import cast

import anyio
from mcp.server.fastmcp import FastMCP
from mcp.server.stdio import stdio_server


class PipeInput:
    def __init__(self, reader: asyncio.StreamReader) -> None:
        self.reader = reader

    async def __aiter__(self) -> AsyncIterator[str]:
        while line := await self.reader.readline():
            yield line.decode("utf-8", errors="replace")


async def serve(server: FastMCP) -> None:
    reader = asyncio.StreamReader(limit=4 * 1024 * 1024)
    protocol = asyncio.StreamReaderProtocol(reader)
    original_fd = sys.stdin.fileno()
    was_blocking = os.get_blocking(original_fd)
    pipe = os.fdopen(os.dup(original_fd), "rb", buffering=0)
    transport = None
    try:
        transport, _ = await asyncio.get_running_loop().connect_read_pipe(lambda: protocol, pipe)
        # The SDK stdin contract only consumes async lines. Avoid its thread-backed
        # readline: a terminal/pipe read can otherwise delay cancellation indefinitely.
        stdin = cast(anyio.AsyncFile[str], PipeInput(reader))
        async with stdio_server(stdin=stdin) as (incoming, outgoing):
            await server._mcp_server.run(
                incoming, outgoing, server._mcp_server.create_initialization_options()
            )
    finally:
        if transport is not None:
            transport.close()
        else:
            pipe.close()
        os.set_blocking(original_fd, was_blocking)


def run_stdio(server: FastMCP) -> None:
    if os.name != "posix" or stat.S_ISREG(os.fstat(sys.stdin.fileno()).st_mode):
        server.run(transport="stdio")
        return
    anyio.run(serve, server)
