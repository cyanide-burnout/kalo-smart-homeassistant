"""Exception hierarchy for the KALO Smart client.

Server response details are deliberately preserved on the exception objects:
this client is used for protocol validation, so hiding bodies would defeat the
purpose.
"""

from __future__ import annotations

from typing import Any


class KaloError(Exception):
    """Base class for every error raised by this library."""


class ProtocolError(KaloError):
    """The server answered in a way the documented protocol does not describe."""


class AuthenticationError(KaloError):
    """Login or token refresh failed (bad credentials, expired refresh token)."""

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


class ChallengeRequired(AuthenticationError):
    """Cognito asked for an interactive challenge this client cannot answer.

    e.g. ``NEW_PASSWORD_REQUIRED``, ``SMS_MFA``, ``SOFTWARE_TOKEN_MFA``.
    """

    def __init__(self, challenge_name: str, parameters: dict[str, Any] | None = None) -> None:
        super().__init__(f"Cognito requires the unsupported challenge {challenge_name!r}")
        self.challenge_name = challenge_name
        self.parameters = parameters or {}


class ApiError(KaloError):
    """A non-successful HTTP response from api.beyonnex.io."""

    def __init__(
        self,
        status_code: int,
        *,
        method: str = "",
        url: str = "",
        body: str | None = None,
        json_body: Any = None,
    ) -> None:
        detail = f" — {body[:400]}" if body else ""
        super().__init__(f"{method} {url} -> HTTP {status_code}{detail}")
        self.status_code = status_code
        self.method = method
        self.url = url
        self.body = body
        self.json_body = json_body


class AuthorizationError(ApiError):
    """HTTP 403 — the token is valid but the operation is not permitted."""


class UnauthorizedError(ApiError):
    """HTTP 401 — token missing/expired/rejected (after a refresh attempt)."""


class NotFoundError(ApiError):
    """HTTP 404."""


class ConflictError(ApiError):
    """HTTP 409 (e.g. apartment already registered)."""


class RateLimitError(ApiError):
    """HTTP 429."""

    def __init__(self, *args: Any, retry_after: float | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.retry_after = retry_after


class ServerError(ApiError):
    """HTTP 5xx."""
