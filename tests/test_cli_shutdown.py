"""Ctrl+C stops the actual stdio process without a traceback or provider calls."""

import asyncio
import os
import signal
import sys

import pytest


@pytest.mark.skipif(os.name != "posix", reason="POSIX terminal/pipe signal semantics")
@pytest.mark.parametrize("input_mode", ["pipe", "terminal"])
async def test_stdio_sigint_exits_without_traceback(tmp_path, input_mode):
    master, slave = os.openpty() if input_mode == "terminal" else (None, None)
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "ledgora_mcp.server",
        cwd=tmp_path,
        env={**os.environ, "LEDGORA_DB": str(tmp_path / "shutdown.db")},
        stdin=slave if slave is not None else asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    logs = b""
    try:
        assert process.stderr is not None
        for _ in range(20):
            line = await asyncio.wait_for(process.stderr.readline(), timeout=10)
            logs += line
            if b"near:" in line:
                break
            assert line, "Server exited before reaching its ready state"
        else:
            raise AssertionError("Server did not finish startup")
        process.send_signal(signal.SIGINT)
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=10)
        logs += stderr
        assert process.returncode == 130
        assert stdout == b""
        assert b"Traceback" not in logs and b"KeyboardInterrupt" not in logs
    finally:
        if process.returncode is None:
            process.kill()
            await process.communicate()
        for fd in (master, slave):
            if fd is not None:
                os.close(fd)
