"""Climate entity mapping and control (task §35)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.climate import (
    ATTR_CURRENT_TEMPERATURE,
    ATTR_HVAC_ACTION,
    ATTR_MAX_TEMP,
    ATTR_MIN_TEMP,
    ATTR_TARGET_TEMP_STEP,
    SERVICE_SET_TEMPERATURE,
    HVACAction,
    HVACMode,
)
from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_TEMPERATURE,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.kalo_smart.const import TARGET_TEMPERATURE_STEP

from . import payloads
from .conftest import MockKaloApi

LIVING_ROOM = "climate.living_room"
BATHROOM = "climate.bathroom"
CORRIDOR = "climate.corridor"


async def _set_temperature(
    hass: HomeAssistant, entity_id: str, temperature: float
) -> None:
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: entity_id, ATTR_TEMPERATURE: temperature},
        blocking=True,
    )
    await hass.async_block_till_done()


async def test_state_mapping(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Room measurements and bounds land on the entity unchanged."""
    state = hass.states.get(LIVING_ROOM)

    assert state.state == HVACMode.HEAT
    # Home Assistant rounds the displayed measurement to its Celsius display
    # precision; the coordinator keeps the backend's two decimals.
    assert state.attributes[ATTR_CURRENT_TEMPERATURE] == 25.4
    assert (
        init_integration.runtime_data.data.room(
            payloads.LIVING_ROOM_ID
        ).room.average_temperature
        == 25.42
    )
    assert state.attributes[ATTR_TEMPERATURE] == 20.5
    assert state.attributes[ATTR_MIN_TEMP] == 6.0
    assert state.attributes[ATTR_MAX_TEMP] == 28.0
    assert state.attributes[ATTR_TARGET_TEMP_STEP] == TARGET_TEMPERATURE_STEP
    assert state.attributes[ATTR_TARGET_TEMP_STEP] == 0.5


async def test_target_is_the_room_not_the_device(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Room 20.5 vs device 21.0: the climate target stays 20.5 (task §23).

    The device-reported value is still available, as a diagnostic sensor.
    """
    coordinator = init_integration.runtime_data
    living_room = coordinator.data.room(payloads.LIVING_ROOM_ID)

    assert living_room.room.maximum_target_temperature == 20.5
    assert living_room.devices[0].target_temperature == 21.0
    assert hass.states.get(LIVING_ROOM).attributes[ATTR_TEMPERATURE] == 20.5


async def test_bounds_are_never_hard_coded(
    hass: HomeAssistant,
    mock_api: MockKaloApi,
    init_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Changing the backend's bounds changes the entity's bounds."""
    room = mock_api.room(payloads.LIVING_ROOM_ID)
    room["minimumTemperature"] = 12.0
    room["maximumTemperature"] = 24.0

    freezer.tick(timedelta(seconds=300))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(LIVING_ROOM)
    assert state.attributes[ATTR_MIN_TEMP] == 12.0
    assert state.attributes[ATTR_MAX_TEMP] == 24.0


@pytest.mark.parametrize(
    ("radiator_status", "expected"),
    [
        ("OFF", HVACAction.IDLE),
        ("off", HVACAction.IDLE),
        ("lew", HVACAction.HEATING),
        ("WARM", HVACAction.HEATING),
        ("hot", HVACAction.HEATING),
    ],
)
async def test_radiator_status_maps_to_hvac_action(
    hass: HomeAssistant,
    mock_api: MockKaloApi,
    init_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    radiator_status: str,
    expected: HVACAction,
) -> None:
    """The status is matched case-insensitively, in both spellings seen."""
    mock_api.room(payloads.LIVING_ROOM_ID)["radiatorStatus"] = radiator_status
    freezer.tick(timedelta(seconds=300))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(LIVING_ROOM).attributes[ATTR_HVAC_ACTION] == expected


async def test_turned_off_room(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """``isTurnedOff`` is the only thing that makes the mode OFF."""
    state = hass.states.get(BATHROOM)
    assert state.state == HVACMode.OFF
    assert state.attributes[ATTR_HVAC_ACTION] == HVACAction.OFF


async def test_device_less_room_reports_no_measurement(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """A room with no thermostat still gets an entity, with no fake 0 °C."""
    state = hass.states.get(CORRIDOR)
    assert state.state == HVACMode.HEAT
    assert state.attributes[ATTR_CURRENT_TEMPERATURE] is None
    assert state.attributes[ATTR_TEMPERATURE] == 20.0


async def test_set_temperature_sends_a_bare_number(
    hass: HomeAssistant, mock_api: MockKaloApi, init_integration: MockConfigEntry
) -> None:
    """The setpoint goes out as a bare JSON number at room level."""
    await _set_temperature(hass, LIVING_ROOM, 21.5)

    method, path, body = mock_api.writes[0]
    assert method == "PUT"
    assert path == f"/homer/rooms/{payloads.LIVING_ROOM_ID}/temperature"
    assert body == 21.5
    assert hass.states.get(LIVING_ROOM).attributes[ATTR_TEMPERATURE] == 21.5


async def test_half_degree_setpoints_are_not_rounded(
    hass: HomeAssistant, mock_api: MockKaloApi, init_integration: MockConfigEntry
) -> None:
    """Production accepts 20.5, so nothing here may round it away."""
    await _set_temperature(hass, LIVING_ROOM, 19.5)

    assert mock_api.writes[0][2] == 19.5
    assert mock_api.room(payloads.LIVING_ROOM_ID)["maximumTargetTemperature"] == 19.5


async def test_manual_setpoint_pauses_the_schedule(
    hass: HomeAssistant, mock_api: MockKaloApi, init_integration: MockConfigEntry
) -> None:
    """Setting a temperature is a manual hold, and HA reflects that.

    The integration must never re-enable the schedule on the user's behalf
    (task §16), so the only schedule write here is the backend's own.
    """
    assert hass.states.get("switch.bedroom_schedule").state == "on"

    await _set_temperature(hass, "climate.bedroom", 19.0)

    assert mock_api.room(payloads.BEDROOM_ID)["isScheduleActive"] is False
    assert hass.states.get("switch.bedroom_schedule").state == "off"
    # No scheduler write was issued by the integration.
    assert not [w for w in mock_api.writes if "schedulers" in w[1]]


async def test_set_temperature_out_of_range_is_rejected_locally(
    hass: HomeAssistant, mock_api: MockKaloApi, init_integration: MockConfigEntry
) -> None:
    """A value outside the room's own bounds never reaches the API."""
    with pytest.raises(ServiceValidationError):
        await _set_temperature(hass, LIVING_ROOM, 35.0)
    assert mock_api.writes == []


async def test_turn_off(
    hass: HomeAssistant, mock_api: MockKaloApi, init_integration: MockConfigEntry
) -> None:
    """Turning a room off uses the operational-mode endpoint."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: LIVING_ROOM},
        blocking=True,
    )
    await hass.async_block_till_done()

    method, path, body = mock_api.writes[0]
    assert method == "PUT"
    assert path == f"/homer/v2/rooms/{payloads.LIVING_ROOM_ID}/operational-mode"
    assert body == {"mode": "OFF"}
    assert hass.states.get(LIVING_ROOM).state == HVACMode.OFF


async def test_turn_on_restores_the_setpoint(
    hass: HomeAssistant, mock_api: MockKaloApi, init_integration: MockConfigEntry
) -> None:
    """There is no confirmed "ON" mode, so heating resumes via the setpoint."""
    await hass.services.async_call(
        CLIMATE_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: BATHROOM}, blocking=True
    )
    await hass.async_block_till_done()

    method, path, body = mock_api.writes[0]
    assert method == "PUT"
    assert path.endswith("/temperature")
    assert body == 22.0
    assert hass.states.get(BATHROOM).state == HVACMode.HEAT


async def test_only_heat_and_off_are_offered(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """No AUTO mode is invented for an API that does not confirm one."""
    modes = hass.states.get(LIVING_ROOM).attributes["hvac_modes"]
    assert set(modes) == {HVACMode.HEAT, HVACMode.OFF}
