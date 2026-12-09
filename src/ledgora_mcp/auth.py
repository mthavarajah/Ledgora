"""Per-user bearer keys and external OAuth introspection with resource binding."""

import hashlib
import hmac
import time
from dataclasses import dataclass

import httpx
from pydantic import JsonValue

from ledgora_mcp.transport_config import HTTPSettings


@dataclass(frozen=True)
class Principal:
    tenant: str
    expires_at: int | None = None


def oauth_principal(data: JsonValue, config: HTTPSettings, now: int) -> Principal | None:
    """Pure validation of a trusted authorization server's introspection response."""
    if not isinstance(data, dict) or data.get("active") is not True:
        return None
    subject, expiry = data.get("sub"), data.get("exp")
    if (
        not isinstance(subject, str)
        or not 1 <= len(subject) <= 256
        or any(ord(c) < 32 for c in subject)
    ):
        return None
    if type(expiry) is not int or expiry <= now:
        return None
    audience = data.get("aud")
    if audience != config.resource and not (
        isinstance(audience, list) and config.resource in audience
    ):
        return None
    if data.get("iss") is not None and data["iss"] != config.oauth_issuer:
        return None
    scope = data.get("scope")
    if not isinstance(scope, str) or config.oauth_scope not in scope.split():
        return None
    if str(data.get("token_type", "Bearer")).lower() != "bearer":
        return None
    identity = hashlib.sha256((config.oauth_issuer + "\0" + subject).encode()).hexdigest()
    return Principal("oauth:" + identity, expiry)


class Authenticator:
    def __init__(self, config: HTTPSettings) -> None:
        self.config = config
        self.client = httpx.AsyncClient(timeout=5, follow_redirects=False, trust_env=False)

    async def close(self) -> None:
        await self.client.aclose()

    async def authenticate(self, token: str) -> Principal | None:
        if not 24 <= len(token) <= 4096 or any(ord(c) < 33 or ord(c) > 126 for c in token):
            return None
        digest = hashlib.sha256(token.encode()).hexdigest()
        matched = None
        for user, digests in self.config.api_keys.items():
            for expected in digests:
                if hmac.compare_digest(digest, expected):
                    matched = "key:" + user
        if matched:
            return Principal(matched)
        if not self.config.oauth_issuer:
            return None
        try:
            response = await self.client.post(
                self.config.introspection_url,
                auth=httpx.BasicAuth(self.config.oauth_client_id, self.config.oauth_client_secret),
                data={"token": token, "token_type_hint": "access_token"},
                headers={"Accept": "application/json"},
            )
            if response.status_code != 200 or len(response.content) > 65536:
                return None
            from ledgora_mcp.json_types import JSON

            return oauth_principal(
                JSON.validate_json(response.content), self.config, int(time.time())
            )
        except (httpx.HTTPError, ValueError):
            # Do not include token, response text, auth URL or credentials in errors/logs.
            return None
