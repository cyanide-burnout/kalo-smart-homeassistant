"""Sensor platform — room measurements, plus device-reported diagnostics."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import Device
from .coordinator import KaloConfigEntry, KaloDataUpdateCoordinator, KaloRoomData
from .entity import KaloDeviceEntity, KaloRoomEntity


@dataclass(frozen=True, kw_only=True)
class KaloRoomSensorDescription(SensorEntityDescription):
    """Describes a room-level measurement."""

    value_fn: Callable[[KaloRoomData], float | None]


@dataclass(frozen=True, kw_only=True)
class KaloDeviceSensorDescription(SensorEntityDescription):
    """Describes a value read straight off one physical thermostat."""

    value_fn: Callable[[Device], float | None]


def _room_measurement(value: float | None, room_data: KaloRoomData) -> float | None:
    """Treat a flat zero from a room with no thermostats as "no reading"."""
    if not room_data.devices and not value:
        return None
    return value


# The room temperature is also the climate entity's ``current_temperature``.
# It is duplicated here on purpose: climate attributes are kept in state
# history but never in long-term statistics, so only a sensor with a state
# class can be graphed or aggregated over months.
ROOM_SENSORS: tuple[KaloRoomSensorDescription, ...] = (
    KaloRoomSensorDescription(
        key="temperature",
        translation_key="temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda room: _room_measurement(room.room.average_temperature, room),
    ),
    KaloRoomSensorDescription(
        key="humidity",
        translation_key="humidity",
        device_class=SensorDeviceClass.HUMIDITY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda room: _room_measurement(room.room.average_humidity, room),
    ),
)


# Device-reported values are diagnostics, not controls: they lag the room and
# exist mainly to watch cloud -> LoRaWAN convergence, so they ship disabled
# (task §24).  No battery sensor is offered — the API never sends the field.
DEVICE_SENSORS: tuple[KaloDeviceSensorDescription, ...] = (
    KaloDeviceSensorDescription(
        key="device_temperature",
        translation_key="device_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda device: device.temperature,
    ),
    KaloDeviceSensorDescription(
        key="device_target_temperature",
        translation_key="device_target_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda device: device.target_temperature,
    ),
    KaloDeviceSensorDescription(
        key="device_humidity",
        translation_key="device_humidity",
        device_class=SensorDeviceClass.HUMIDITY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda device: device.humidity,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: KaloConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the room measurements and the device diagnostics."""
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = []
    for room_id, room_data in coordinator.data.rooms.items():
        entities.extend(
            KaloRoomSensor(coordinator, room_id, description)
            for description in ROOM_SENSORS
        )
        for device in room_data.devices:
            if not device.serial:
                continue
            entities.extend(
                KaloDeviceSensor(coordinator, room_id, device.serial, description)
                for description in DEVICE_SENSORS
            )
    async_add_entities(entities)


class KaloRoomSensor(KaloRoomEntity, SensorEntity):
    """One measurement the KALO cloud reports for a whole room."""

    entity_description: KaloRoomSensorDescription

    def __init__(
        self,
        coordinator: KaloDataUpdateCoordinator,
        room_id: str,
        description: KaloRoomSensorDescription,
    ) -> None:
        """Initialise the room sensor."""
        super().__init__(coordinator, room_id, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> float | None:
        """The room average, or unknown for a room with no sensors at all."""
        room_data = self.room_data
        return self.entity_description.value_fn(room_data) if room_data else None


class KaloDeviceSensor(KaloDeviceEntity, SensorEntity):
    """One value reported by one physical thermostat."""

    entity_description: KaloDeviceSensorDescription

    def __init__(
        self,
        coordinator: KaloDataUpdateCoordinator,
        room_id: str,
        serial: str,
        description: KaloDeviceSensorDescription,
    ) -> None:
        """Initialise the diagnostic sensor."""
        super().__init__(coordinator, room_id, serial, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> float | None:
        """The device-reported value, exactly as the cloud twin holds it."""
        device = self.device
        return self.entity_description.value_fn(device) if device else None
