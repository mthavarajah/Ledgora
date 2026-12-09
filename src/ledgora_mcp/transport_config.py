"""Fail-closed HTTP and OAuth configuration; transport secrets never appear in repr."""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit


@dataclass(frozen=True)
class HTTPSettings:
    host: str = "127.0.0.1"
    port: int = 8000
    public_url: str = "http://127.0.0.1:8000"
    api_keys: dict[str, tuple[str, ...]] = field(default_factory=dict, repr=False)
    oauth_issuer: str = ""
    introspection_url: str = ""
    oauth_client_id: str = field(default="", repr=False)
    oauth_client_secret: str = field(default="", repr=False)
    oauth_scope: str = "ledgora"
    max_users: int = 64
    concurrency: int = 16
    allowed_origins: tuple[str, ...] = ()

    @property
    def resource(self) -> str:
        return self.public_url + "/mcp"

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "HTTPSettings":
        host = env.get("LEDGORA_HTTP_HOST", "127.0.0.1")
        port = int(env.get("LEDGORA_HTTP_PORT", "8000"))
        max_users = int(env.get("LEDGORA_HTTP_MAX_USERS", "64"))
        concurrency = int(env.get("LEDGORA_HTTP_CONCURRENCY", "16"))
        if not 1 <= port <= 65535 or not 1 <= max_users <= 1024 or not 1 <= concurrency <= 256:
            raise ValueError("Invalid HTTP port/user/concurrency limits")
        public = env.get("LEDGORA_HTTP_PUBLIC_URL", f"http://127.0.0.1:{port}").rstrip("/")
        parsed = urlsplit(public)
        if (
            not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or parsed.path
            or parsed.scheme not in {"https", "http"}
        ):
            raise ValueError(
                "LEDGORA_HTTP_PUBLIC_URL must be an origin without path or credentials"
            )
        if parsed.scheme != "https" and parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("Public deployments require an HTTPS public URL")
        if host not in {"127.0.0.1", "localhost", "::1"} and parsed.scheme != "https":
            raise ValueError("Non-loopback listeners require an HTTPS public URL/reverse proxy")
        try:
            raw = json.loads(env.get("LEDGORA_HTTP_API_KEYS", "{}"))
            if not isinstance(raw, dict) or len(raw) > max_users:
                raise ValueError
            keys: dict[str, tuple[str, ...]] = {}
            seen: set[str] = set()
            for user, hashes in raw.items():
                if not isinstance(user, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", user):
                    raise ValueError
                if not isinstance(hashes, list) or not 1 <= len(hashes) <= 4:
                    raise ValueError
                for digest in hashes:
                    if (
                        not isinstance(digest, str)
                        or not re.fullmatch(r"[0-9a-f]{64}", digest)
                        or digest in seen
                    ):
                        raise ValueError
                    seen.add(digest)
                keys[user] = tuple(hashes)
        except (ValueError, TypeError):
            raise ValueError(
                "LEDGORA_HTTP_API_KEYS must map user IDs to unique SHA-256 key digests"
            ) from None
        issuer = env.get("LEDGORA_OAUTH_ISSUER", "")
        introspection = env.get("LEDGORA_OAUTH_INTROSPECTION_URL", "")
        client_id = env.get("LEDGORA_OAUTH_CLIENT_ID", "")
        secret = env.get("LEDGORA_OAUTH_CLIENT_SECRET", "")
        oauth_scope = env.get("LEDGORA_OAUTH_SCOPE", "ledgora")
        if not re.fullmatch(r"[a-zA-Z0-9:._-]{1,64}", oauth_scope):
            raise ValueError("Invalid OAuth required scope")
        if any([issuer, introspection, client_id, secret]):
            if not all([issuer, introspection, client_id, secret]) or parsed.scheme != "https":
                raise ValueError(
                    "OAuth requires an HTTPS public URL, issuer, introspection and "
                    "client credentials"
                )
            for value in [issuer, introspection]:
                url = urlsplit(value)
                if (
                    url.scheme != "https"
                    or not url.hostname
                    or url.username
                    or url.password
                    or url.query
                    or url.fragment
                ):
                    raise ValueError(
                        "OAuth endpoints must be fixed HTTPS URLs without credentials/query"
                    )
        if not keys and not issuer:
            raise ValueError(
                "HTTP requires per-user key digests or configured OAuth; anonymous "
                "access is disabled"
            )
        origins = tuple(
            v.strip()
            for v in env.get("LEDGORA_HTTP_ALLOWED_ORIGINS", public).split(",")
            if v.strip()
        )
        for origin in origins:
            parsed_origin = urlsplit(origin)
            if (
                parsed_origin.scheme not in {"http", "https"}
                or not parsed_origin.netloc
                or parsed_origin.path
                or parsed_origin.query
                or parsed_origin.fragment
                or parsed_origin.username
            ):
                raise ValueError("HTTP allowed origins must be exact origins")
        return cls(
            host,
            port,
            public,
            keys,
            issuer,
            introspection,
            client_id,
            secret,
            oauth_scope,
            max_users,
            concurrency,
            origins,
        )
