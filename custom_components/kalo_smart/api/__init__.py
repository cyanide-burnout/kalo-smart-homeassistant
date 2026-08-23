"""Vendored copy of ``kalo-smart-client`` 0.1.0 — the API layer for this integration.

The sources in this package are the standalone, production-validated KALO
Smart client, copied in **unchanged**.
They are vendored rather than declared in ``manifest.json`` because the client
is not published on PyPI; nothing in the integration outside this package
speaks the beyonnex protocol.

To switch to a PyPI distribution later, delete this package, add
``"requirements": ["kalo-smart-client==<version>"]`` to ``manifest.json`` and
change the imports in ``..api`` call sites from
``from .api import KaloClient`` to ``from kalo_smart import KaloClient``.

Only ``httpx`` is required, which Home Assistant already ships.

The protocol was established by reverse engineering the KALO Smart app for
interoperability and validated against the live API.  This package is scoped so
it can be reused outside Home Assistant unchanged.
"""

from .auth import CognitoSrpAuth, TokenSet, redact_token
from .client import KaloClient, encode_scalar_body
from .const import (
    APP_VERSION,
    COGNITO_CLIENT_ID,
    COGNITO_REGION,
    COGNITO_USER_POOL_ID,
    HOMER_BASE,
    POLL_INTERVAL_SECONDS,
    RESIDENT_DATA_BASE,
)
from .exceptions import (
    ApiError,
    AuthenticationError,
    AuthorizationError,
    ChallengeRequired,
    ConflictError,
    KaloError,
    NotFoundError,
    ProtocolError,
    RateLimitError,
    ServerError,
    UnauthorizedError,
)
from .models import CommandResult, Device, HomeState, Room, RoomGroup, RoomState

__version__ = "0.1.0"

__all__ = [
    "APP_VERSION",
    "ApiError",
    "AuthenticationError",
    "AuthorizationError",
    "COGNITO_CLIENT_ID",
    "COGNITO_REGION",
    "COGNITO_USER_POOL_ID",
    "ChallengeRequired",
    "CognitoSrpAuth",
    "CommandResult",
    "ConflictError",
    "Device",
    "HOMER_BASE",
    "HomeState",
    "KaloClient",
    "KaloError",
    "NotFoundError",
    "POLL_INTERVAL_SECONDS",
    "ProtocolError",
    "RESIDENT_DATA_BASE",
    "RateLimitError",
    "Room",
    "RoomGroup",
    "RoomState",
    "ServerError",
    "TokenSet",
    "UnauthorizedError",
    "__version__",
    "encode_scalar_body",
    "redact_token",
]
