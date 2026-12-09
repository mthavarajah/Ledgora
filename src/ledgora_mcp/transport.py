"""Authenticated Streamable HTTP with isolated tenant state and bounded concurrency."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from ledgora_mcp.auth import Authenticator
from ledgora_mcp.config import Settings
from ledgora_mcp.store import Store
from ledgora_mcp.transport_config import HTTPSettings

if TYPE_CHECKING:
    from mcp.server.fastmcp import FastMCP


class TenantGateway:
    def __init__(self, settings: Settings, config: HTTPSettings) -> None:
        self.settings, self.config = settings, config
        self.auth = Authenticator(config)
        self.stack = AsyncExitStack()
        self.ready: dict[str, asyncio.Future[ASGIApp]] = {}
        self.tasks: list[tuple[asyncio.Task[None], asyncio.Event]] = []
        self.lock = asyncio.Lock()
        self.active = 0
        self.failed: set[str] = set()
        self.started = False

    @asynccontextmanager
    async def lifespan(self, app: Starlette) -> AsyncIterator[None]:
        async with self.stack:
            self.stack.push_async_callback(self.auth.close)
            from ledgora_mcp.services.chains import list_supported_chains

            for chain in list_supported_chains(self.settings).items:
                logging.getLogger("ledgora").info(
                    "%s: %s (configuration only; network unverified)", chain.chain, chain.status
                )
            self.started = True
            try:
                yield
            finally:
                self.started = False
                for _, stop in self.tasks:
                    stop.set()
                await asyncio.gather(*(task for task, _ in self.tasks), return_exceptions=True)
                self.ready.clear()

    async def run_tenant(
        self, tenant: str, ready: asyncio.Future[ASGIApp], stop: asyncio.Event
    ) -> None:
        try:
            async with AsyncExitStack() as lifetime:
                from ledgora_mcp.server import create_server

                store = await lifetime.enter_async_context(
                    Store(self.settings.db_path, namespace=tenant)
                )
                server: FastMCP = create_server(
                    self.settings, store=store, external_lifetime=lifetime
                )
                server.settings.stateless_http = True
                server.settings.json_response = True
                server.settings.transport_security = TransportSecuritySettings(
                    enable_dns_rebinding_protection=True,
                    allowed_hosts=[urlsplit(self.config.public_url).netloc],
                    allowed_origins=list(self.config.allowed_origins),
                )
                server.settings.max_request_body_size = 1024 * 1024
                app = server.streamable_http_app()
                app.router.redirect_slashes = False
                # AnyIO cancel scopes must enter and exit in the same background task.
                async with server.session_manager.run():
                    ready.set_result(app)
                    await stop.wait()
        except Exception:
            self.failed.add(tenant)
            if not ready.done():
                ready.set_exception(RuntimeError("Tenant runtime could not start"))

    async def tenant_app(self, tenant: str) -> ASGIApp | None:
        async with self.lock:
            if tenant in self.failed:
                return None
            if tenant not in self.ready:
                if len(self.ready) >= self.config.max_users:
                    return None
                ready = asyncio.get_running_loop().create_future()
                stop = asyncio.Event()
                self.ready[tenant] = ready
                self.tasks.append((asyncio.create_task(self.run_tenant(tenant, ready, stop)), stop))
            pending = self.ready[tenant]
        try:
            return await asyncio.shield(pending)
        except Exception:
            return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not self.started:
            await JSONResponse({"error": "not_ready"}, status_code=503)(scope, receive, send)
            return
        headers = Headers(scope=scope)
        # Validate before authentication, including metadata-independent DNS rebinding checks.
        host = headers.getlist("host")
        origin = headers.getlist("origin")
        if host != [urlsplit(self.config.public_url).netloc] or (
            origin and (len(origin) != 1 or origin[0] not in self.config.allowed_origins)
        ):
            await JSONResponse({"error": "invalid_host_or_origin"}, status_code=403)(
                scope, receive, send
            )
            return
        if scope.get("query_string"):
            await JSONResponse({"error": "query_parameters_not_supported"}, status_code=400)(
                scope, receive, send
            )
            return
        length = headers.get("content-length")
        if length and (not length.isdigit() or int(length) > 1024 * 1024):
            await JSONResponse({"error": "request_too_large"}, status_code=413)(
                scope, receive, send
            )
            return
        # Counter operations contain no await; tasks cannot interleave an increment/check.
        if self.active >= self.config.concurrency:
            await JSONResponse({"error": "busy"}, status_code=429, headers={"Retry-After": "1"})(
                scope, receive, send
            )
            return
        self.active += 1
        try:
            authorization = headers.getlist("authorization")
            token = ""
            if len(authorization) == 1:
                scheme, _, candidate = authorization[0].partition(" ")
                if scheme.lower() == "bearer":
                    token = candidate
            principal = await self.auth.authenticate(token)
            if principal is None:
                challenge = 'Bearer realm="Ledgora"'
                if self.config.oauth_issuer:
                    challenge += (
                        ', resource_metadata="'
                        + self.config.public_url
                        + '/.well-known/oauth-protected-resource/mcp"'
                    )
                await JSONResponse(
                    {"error": "unauthorized"},
                    status_code=401,
                    headers={"WWW-Authenticate": challenge},
                )(scope, receive, send)
                return
            app = await self.tenant_app(principal.tenant)
            if app is None:
                await JSONResponse({"error": "user_capacity_reached"}, status_code=503)(
                    scope, receive, send
                )
                return
            await app(scope, receive, send)
        finally:
            self.active -= 1


def create_http_app(settings: Settings, config: HTTPSettings) -> Starlette:
    if str(settings.db_path) == ":memory:":
        raise ValueError("HTTP requires a persistent SQLite path for shared credit accounting")
    gateway = TenantGateway(settings, config)

    async def health(request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    async def metadata(request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "resource": config.resource,
                "authorization_servers": [config.oauth_issuer],
                "scopes_supported": [config.oauth_scope],
                "bearer_methods_supported": ["header"],
                "resource_name": "Ledgora",
            },
            headers={"Access-Control-Allow-Origin": "*"},
        )

    routes = [Route("/mcp", gateway), Route("/healthz", health)]
    if config.oauth_issuer:
        routes.extend(
            [
                Route("/.well-known/oauth-protected-resource/mcp", metadata),
                Route("/.well-known/oauth-protected-resource", metadata),
            ]
        )
    app = Starlette(routes=routes, lifespan=gateway.lifespan)
    app.router.redirect_slashes = False
    return app
