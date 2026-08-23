"""Construction of the vendored KALO client inside Home Assistant."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers.httpx_client import get_async_client

from .api import CognitoSrpAuth, KaloClient


def create_client(hass: HomeAssistant, email: str, password: str) -> KaloClient:
    """Build a client bound to Home Assistant's shared httpx session.

    The auth object is constructed explicitly so both the Cognito calls and
    the REST calls reuse that session; neither will close it, because the
    client only closes transports it created itself.
    """
    http = get_async_client(hass)
    auth = CognitoSrpAuth(email, password, http=http)
    return KaloClient(auth=auth, http=http)
