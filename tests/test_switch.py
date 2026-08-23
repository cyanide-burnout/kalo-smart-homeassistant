"""Schedule, window-detection and child-lock switches (task §35)."""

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

    The prefixed form is what the reverse-engineered spec guessed, and the
    backend answers it with a 500 — which the mock reproduces, so a regression
    fails loudly instead of silently.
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
