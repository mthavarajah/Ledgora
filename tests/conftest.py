"""Default suite forbids network connections, including accidental provider calls."""

import os
import socket

import pytest


@pytest.fixture(autouse=True)
def no_network(monkeypatch, request):
    if request.node.get_closest_marker("live"):
        flag = (
            "RUN_LIVE_BLOCKCHAIN"
            if request.node.get_closest_marker("blockchain")
            else "RUN_LIVE_M6"
            if request.node.get_closest_marker("m6")
            else "RUN_LIVE_M4B"
            if request.node.get_closest_marker("m4b")
            else "RUN_LIVE_M5"
            if request.node.get_closest_marker("m5")
            else "RUN_LIVE_M4"
            if request.node.get_closest_marker("m4")
            else "RUN_LIVE_SOLANA"
            if request.node.get_closest_marker("solana")
            else "RUN_LIVE_HYPERLIQUID"
            if request.node.get_closest_marker("hyperliquid")
            else "RUN_LIVE_EVM"
        )
        if os.environ.get(flag) != "1":
            pytest.skip(f"Live provider tests require {flag}=1")
        return

    def denied(*args, **kwargs):
        raise AssertionError("Network access is forbidden in default tests")

    monkeypatch.setattr(socket.socket, "connect", denied)
    monkeypatch.setattr(socket, "create_connection", denied)


@pytest.fixture
def fast_http(monkeypatch):
    from ledgora_mcp import http

    async def acquire(self):
        return None

    monkeypatch.setattr(http.TokenBucket, "acquire", acquire)
    monkeypatch.setattr(http, "retry_wait", lambda state: 0)


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items):
    for item in items:
        if any(name in item.fixturenames for name in ("respx_mock", "fast_http", "backend")):
            item.add_marker(pytest.mark.mocked)
