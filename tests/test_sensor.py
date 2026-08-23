"""Humidity, window state and the device-reported diagnostics."""

from __future__ import annotations

import pytest
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from . import payloads


async def test_room_humidity(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """``Room.averageHumidity`` becomes a percentage sensor."""
    state = hass.states.get("sensor.living_room_humidity")
    assert state.state == "46.0"
    assert state.attributes["device_class"] == "humidity"
    assert state.attributes["unit_of_measurement"] == "%"


async def test_room_temperature(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """``Room.averageTemperature`` is also a sensor, not just a climate attribute.

    A history graph can only plot a single-valued entity, and long-term
    statistics only cover entities with a state class — neither works from the
    climate entity's attributes.
    """
    state = hass.states.get("sensor.living_room_temperature")
    assert state.state == "25.42"
    assert state.attributes["device_class"] == "temperature"
    assert state.attributes["unit_of_measurement"] == "°C"
    assert state.attributes["state_class"] == "measurement"


async def test_every_room_has_both_measurements(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """All four rooms are graphable, the device-less one included."""
    for room in ("living_room", "bedroom", "bathroom", "corridor"):
        assert hass.states.get(f"sensor.{room}_temperature") is not None
        assert hass.states.get(f"sensor.{room}_humidity") is not None


async def test_device_less_room_temperature_is_unknown(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The corridor reports unknown rather than a fake 0 °C."""
    assert hass.states.get("sensor.corridor_temperature").state == STATE_UNKNOWN


async def test_room_sensor_matches_the_climate_entity(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The sensor and the climate attribute never disagree."""
    climate = hass.states.get("climate.living_room")
    sensor = hass.states.get("sensor.living_room_temperature")
    # The climate entity rounds for display; the sensor keeps full precision.
    assert float(sensor.state) == 25.42
    assert climate.attributes["current_temperature"] == 25.4


async def test_device_less_room_humidity_is_unknown(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """A room with no sensors reports unknown, not 0 % humidity."""
    assert hass.states.get("sensor.corridor_humidity").state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("entity_id", "expected"),
    [
        ("binary_sensor.bathroom_window", STATE_ON),
        ("binary_sensor.living_room_window", STATE_OFF),
    ],
)
async def test_window_open(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    entity_id: str,
    expected: str,
) -> None:
    """``Room.isWindowOpen`` becomes a window binary sensor (task §21)."""
    state = hass.states.get(entity_id)
    assert state.state == expected
    assert state.attributes["device_class"] == "window"


async def test_device_sensors_are_disabled_diagnostics(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Device-reported values ship as disabled diagnostics (task §24)."""
    registry = er.async_get(hass)
    serial = payloads.LIVING_ROOM_SERIAL.lower()

    for key in ("device_temperature", "device_reported_target", "device_humidity"):
        entry = registry.async_get(f"sensor.{serial}_{key}")
        assert entry is not None
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        assert entry.entity_category is EntityCategory.DIAGNOSTIC
        # Disabled entities have no state.
        assert hass.states.get(entry.entity_id) is None


async def test_no_battery_entity_is_invented(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The API sends no battery field, so no battery sensor may exist."""
    registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(registry, init_integration.entry_id)
    assert not [e for e in entries if "battery" in e.entity_id]


async def test_enabled_device_sensor_reports_the_lagging_value(
    hass: HomeAssistant, mock_api, init_integration: MockConfigEntry
) -> None:
    """Once enabled, the diagnostic shows the device's own stale target."""
    registry = er.async_get(hass)
    serial = payloads.LIVING_ROOM_SERIAL.lower()
    entity_id = f"sensor.{serial}_device_reported_target"
    registry.async_update_entity(entity_id, disabled_by=None)

    await hass.config_entries.async_reload(init_integration.entry_id)
    await hass.async_block_till_done()

    # 21.0 from the device while the room's target is 20.5.
    assert hass.states.get(entity_id).state == "21.0"
    assert hass.states.get("climate.living_room").attributes["temperature"] == 20.5
