"""Away, schedule, window-detection and child-lock switches."""

from __future__ import annotations

import pytest
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from . import payloads
from .conftest import MockKaloApi

CHILD_LOCK = f"switch.{payloads.LIVING_ROOM_SERIAL.lower()}_child_lock"
AWAY = "switch.home_in_berlin_away"
PROFILE_PATH = f"/resident-data/api/v1/room-groups/{payloads.GROUP_ID}/profile"


async def _toggle(hass: HomeAssistant, entity_id: str, turn_on: bool) -> None:
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_ON if turn_on else SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("entity_id", "expected"),
    [
        ("switch.living_room_schedule", STATE_OFF),
        ("switch.bedroom_schedule", STATE_ON),
        ("switch.bedroom_open_window_detection", STATE_ON),
        (CHILD_LOCK, STATE_OFF),
        (f"switch.{payloads.BATHROOM_SERIAL.lower()}_child_lock", STATE_ON),
    ],
)
async def test_switch_states(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    entity_id: str,
    expected: str,
) -> None:
    """Every switch reads its own backend field."""
    assert hass.states.get(entity_id).state == expected


@pytest.mark.parametrize("turn_on", [True, False])
async def test_schedule_switch_writes_a_bare_boolean(
    hass: HomeAssistant,
    mock_api: MockKaloApi,
    init_integration: MockConfigEntry,
    turn_on: bool,
) -> None:
    """``POST schedulers/{roomId}/state`` with ``true``/``false``."""
    await _toggle(hass, "switch.bedroom_schedule", turn_on)

    method, path, body = mock_api.writes[0]
    assert method == "POST"
    assert path == f"/homer/schedulers/{payloads.BEDROOM_ID}/state"
    assert body is turn_on
    assert mock_api.room(payloads.BEDROOM_ID)["isScheduleActive"] is turn_on
    assert hass.states.get("switch.bedroom_schedule").state == (
        STATE_ON if turn_on else STATE_OFF
    )


async def test_schedule_switch_recovers_a_manual_hold(
    hass: HomeAssistant, mock_api: MockKaloApi, init_integration: MockConfigEntry
) -> None:
    """The living room is in a manual hold; the switch is the way out."""
    assert hass.states.get("switch.living_room_schedule").state == STATE_OFF

    await _toggle(hass, "switch.living_room_schedule", True)

    assert mock_api.room(payloads.LIVING_ROOM_ID)["isScheduleActive"] is True
    assert hass.states.get("switch.living_room_schedule").state == STATE_ON


@pytest.mark.parametrize("turn_on", [True, False])
async def test_window_detection_switch(
    hass: HomeAssistant,
    mock_api: MockKaloApi,
    init_integration: MockConfigEntry,
    turn_on: bool,
) -> None:
    """``PUT rooms/{roomId}/openWindowDetection`` with a bare boolean."""
    await _toggle(hass, "switch.bedroom_open_window_detection", turn_on)

    method, path, body = mock_api.writes[0]
    assert method == "PUT"
    assert path == f"/homer/rooms/{payloads.BEDROOM_ID}/openWindowDetection"
    assert body is turn_on
    assert mock_api.room(payloads.BEDROOM_ID)["isWindowOpenDetectionEnabled"] is turn_on


@pytest.mark.parametrize("turn_on", [True, False])
async def test_child_lock_uses_the_bare_dev_eui(
    hass: HomeAssistant,
    mock_api: MockKaloApi,
    init_integration: MockConfigEntry,
    turn_on: bool,
) -> None:
    """The path carries the bare 16-hex DevEUI, not the ``eui``-prefixed form.

    The backend answers the prefixed form with a 500 — which the mock
    reproduces, so a regression fails loudly instead of silently.
    """
    await _toggle(hass, CHILD_LOCK, turn_on)

    method, path, body = mock_api.writes[0]
    assert method == "PUT"
    assert path == "/homer/devices/0011223344556601/childLock"
    assert body is turn_on
    assert mock_api.device(payloads.LIVING_ROOM_SERIAL)["childLock"] is turn_on
    assert hass.states.get(CHILD_LOCK).state == (STATE_ON if turn_on else STATE_OFF)


async def test_write_failure_surfaces_the_backend_error(
    hass: HomeAssistant, mock_api: MockKaloApi, init_integration: MockConfigEntry
) -> None:
    """A rejected write raises, with the backend's own detail text."""
    mock_api.fail_next(
        409,
        path_contains="childLock",
        body={"detail": "Device is busy", "errorCode": "HB_106"},
    )
    with pytest.raises(HomeAssistantError, match="Device is busy"):
        await _toggle(hass, CHILD_LOCK, True)

    # The optimistic update never happened, so the state still reads the truth.
    assert hass.states.get(CHILD_LOCK).state == STATE_OFF


async def test_rate_limited_write_is_reported_as_such(
    hass: HomeAssistant, mock_api: MockKaloApi, init_integration: MockConfigEntry
) -> None:
    """A 429 on a write gets its own message rather than a raw HTTP code."""
    mock_api.fail_next(429, path_contains="childLock", retry_after="30")
    with pytest.raises(HomeAssistantError, match="rate limiting"):
        await _toggle(hass, CHILD_LOCK, True)


async def test_away_switch_reads_the_home_profile(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The home's away switch follows ``profile.name`` and shows the rollout."""
    state = hass.states.get(AWAY)
    assert state.state == STATE_OFF
    assert state.attributes["in_sync"] is False


async def test_away_switch_writes_the_profile(
    hass: HomeAssistant,
    mock_api: MockKaloApi,
    init_integration: MockConfigEntry,
) -> None:
    """On selects the away profile, off returns the home to its schedule."""
    await _toggle(hass, AWAY, True)
    assert mock_api.writes == [("PUT", PROFILE_PATH, {"name": "PROFILE_APP_AWAY"})]
    assert hass.states.get(AWAY).state == STATE_ON

    await _toggle(hass, AWAY, False)
    assert mock_api.writes[-1] == ("PUT", PROFILE_PATH, {"name": "PROFILE_APP_SCHEDULE"})
    assert hass.states.get(AWAY).state == STATE_OFF


async def test_away_switch_skips_writes_that_change_nothing(
    hass: HomeAssistant,
    mock_api: MockKaloApi,
    init_integration: MockConfigEntry,
) -> None:
    """Off on a home that is not away must not put every room on its schedule.

    And a second on must not restart the rollout.
    """
    await _toggle(hass, AWAY, False)
    assert mock_api.writes == []

    await _toggle(hass, AWAY, True)
    await _toggle(hass, AWAY, True)
    assert len(mock_api.writes) == 1


async def test_away_set_in_the_app_shows_up_on_the_next_cycle(
    hass: HomeAssistant,
    mock_api: MockKaloApi,
    init_integration: MockConfigEntry,
) -> None:
    """The profile is read every cycle, not with the cached room names."""
    mock_api.groups[0]["profile"] = {"name": "PROFILE_APP_AWAY", "isInSync": True}
    await init_integration.runtime_data.async_refresh()
    await hass.async_block_till_done()

    state = hass.states.get(AWAY)
    assert state.state == STATE_ON
    assert state.attributes["in_sync"] is True
