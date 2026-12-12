"""Errors raised while translating external disaster feeds."""

from dataclasses import dataclass

from disaster_monitor.application.disaster import ProviderIssue
from disaster_monitor.application.ports.provider_failures import ProviderFailureReason


@dataclass(frozen=True, slots=True)
class ProviderFailure:
    """Safe transport/translation metadata retained until composition."""

    reason_code: ProviderFailureReason | str
    retryable: bool = False
    http_status: int | None = None
    detail: str | None = None


class DisasterProviderError(RuntimeError):
    """Base error for a provider transport or response problem."""

    def __init__(self, message: str, *, failure: ProviderFailure | None = None) -> None:
        super().__init__(message)
        self.failure = failure or ProviderFailure(ProviderFailureReason.NETWORK_ERROR)

    def as_issue(
        self, provider: str, message: str, *, context: str | None = None
    ) -> ProviderIssue:
        """Keep transport metadata and optionally locate a recoverable failure."""
        failure = self.failure
        detail = failure.detail
        if context is not None:
            detail = f"{context}: {detail or str(self)}"
        return ProviderIssue(
            provider,
            message,
            reason_code=failure.reason_code,
            retryable=failure.retryable,
            http_status=failure.http_status,
            detail=detail,
        )


def empty_result(provider: str, *, label: str | None = None) -> ProviderIssue:
    return ProviderIssue(
        provider,
        f"{label or provider}: The provider returned no matching records.",
        reason_code="empty_result",
    )


class DisasterProviderResponseError(DisasterProviderError):
    """The provider returned an unsupported or malformed payload."""

    def __init__(
        self,
        message: str,
        *,
        reason_code: ProviderFailureReason
        | str = ProviderFailureReason.INVALID_PAYLOAD,
        detail: str | None = None,
        retryable: bool = False,
        http_status: int | None = None,
    ) -> None:
        super().__init__(
            message,
            failure=ProviderFailure(
                reason_code,
                retryable=retryable,
                http_status=http_status,
                detail=detail,
            ),
        )
