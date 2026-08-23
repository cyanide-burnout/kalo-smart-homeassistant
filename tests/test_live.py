"""Read-only checks against a real KALO account.

Skipped unless you opt in twice: select the marker **and** provide credentials.

    KALO_EMAIL=... KALO_PASSWORD=... pytest tests/test_live.py -m live

Nothing here writes.  No test in this repository changes a temperature, a
schedule, a child lock or a window-detection setting on a live account (task
§36) — verify writes by hand, diffing the room payload around each one.
"""

from __future__ import annotations

import os

import pytest

from custom_components.kalo_smart.api import CognitoSrpAuth, KaloClient

pytestmark = pytest.mark.live

EMAIL = os.environ.get("KALO_EMAIL")
PASSWORD = os.environ.get("KALO_PASSWORD")

requires_credentials = pytest.mark.skipif(
    not (EMAIL and PASSWORD),
    reason="set KALO_EMAIL and KALO_PASSWORD to run the live checks",
)


@pytest.fixture(name="live_client")
async def live_client_fixture():
    """A client talking to the real API, closed afterwards."""
    client = KaloClient(auth=CognitoSrpAuth(EMAIL, PASSWORD))
    await client.async_login()
    try:
        yield client
    finally:
        await client.aclose()


@requires_credentials
async def test_live_account_shape(live_client: KaloClient) -> None:
    """The account still looks the way the integration assumes it does."""
    groups = await live_client.get_room_groups()
    rooms = await live_client.get_rooms()
    devices = await live_client.get_devices()

    assert groups, "the account has no room group"
    assert rooms, "the account has no rooms"

    for room in rooms:
        assert room.id
        assert room.minimum_temperature is not None
        assert room.maximum_temperature is not None

    for device in devices:
        # Child lock is keyed by the bare DevEUI; without one the switch
        # cannot exist.
        assert device.child_lock_identifier, device.thing_id


@requires_credentials
async def test_live_access_token_is_short_lived(live_client: KaloClient) -> None:
    """Confirms the ~5-minute lifetime the refresh strategy is built around."""
    tokens = live_client.tokens
    assert tokens is not None
    assert tokens.refresh_token
    assert tokens.lifetime is not None
    assert tokens.lifetime < 900, (
        f"access token lifetime is {tokens.lifetime} s; the integration assumes "
        "a short-lived token and refreshes eagerly"
    )
