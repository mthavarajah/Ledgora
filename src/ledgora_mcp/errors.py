"""Safe, structured provider failures; never expose request URLs or response text."""

from ledgora_mcp.models import Failure


class ProviderError(Exception):
    def __init__(self, code: str, hint: str, provider: str | None = None) -> None:
        super().__init__(hint)
        self.code = code
        self.hint = hint
        self.provider = provider

    def output(self, chain: str | None = None, warnings: list[str] | None = None) -> Failure:
        return Failure(
            error=self.code,
            chain=chain,
            provider=self.provider,
            hint=self.hint,
            warnings=warnings or [],
        )


class RetryableError(ProviderError):
    def __init__(self, hint: str, provider: str, retry_after: float | None = None) -> None:
        super().__init__("provider_unavailable", hint, provider)
        self.retry_after = retry_after
