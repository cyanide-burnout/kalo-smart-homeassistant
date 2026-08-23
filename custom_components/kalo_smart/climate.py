"""Climate platform — one entity per KALO room.

The backend controls temperature at the room level, so this is a room entity
even when the room contains several thermostats, and it exists for rooms that
contain none at all (task §13/§25).
"""

from __future__ import annotations

from typing import Any, ClassVar

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    DOMAIN,
    RADIATOR_HEATING_STATUSES,
    RADIATOR_STATUS_OFF,
    TARGET_TEMPERATURE_STEP,
)
from .coordinator import KaloConfigEntry, KaloDataUpdateCoordinator
from .entity import KaloRoomEntity

# Fallbacks used only if the backend ever omits the per-room bounds; the live
# API always sends them, and they are never hard-coded over (task §14).
FALLBACK_MIN_TEMP = 6.0
FALLBACK_MAX_TEMP = 28.0

ATTR_SCHEDULE_ACTIVE = "schedule_active"
ATTR_RADIATOR_STATUS = "radiator_status"
ATTR_THERMOSTAT_COUNT = "thermostat_count"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: KaloConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up one climate entity per room."""
    coordinator = entry.runtime_data
    async_add_entities(
        KaloClimate(coordinator, room_id) for room_id in coordinator.data.rooms
    )


class KaloClimate(KaloRoomEntity, ClimateEntity):
    """A KALO room's thermostat."""

    _attr_name = None
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = TARGET_TEMPERATURE_STEP
    # Only the two modes the API actually confirms (task §17).
    _attr_hvac_modes: ClassVar[list[HVACMode]] = [HVACMode.HEAT, HVACMode.OFF]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.TURN_ON
    )

    def __init__(self, coordinator: KaloDataUpdateCoordinator, room_id: str) -> None:
        """Initialise the room's climate entity."""
        super().__init__(coordinator, room_id, "climate")

    @property
    def current_temperature(self) -> float | None:
        """``Room.averageTemperature`` — the room-level measurement.

        A device-less room reports a flat ``0``, which is an absence of a
        sensor rather than a freezing room, so it is reported as unknown.
        """
        room_data = self.room_data
        if room_data is None:
            return None
        value = room_data.room.average_temperature
        if not room_data.devices and not value:
            return None
        return value

    @property
    def current_humidity(self) -> float | None:
        """``Room.averageHumidity``, with the same device-less caveat."""
        room_data = self.room_data
        if room_data is None:
            return None
        value = room_data.room.average_humidity
        if not room_data.devices and not value:
            return None
        return value

    @property
    def target_temperature(self) -> float | None:
        """``Room.maximumTargetTemperature`` — the cloud's desired setpoint.

        Never ``Device.targetTemperature``: the device-reported value lags the
        room by more than a poll cycle and can disagree outright (task §23).
        """
        room_data = self.room_data
        return room_data.room.maximum_target_temperature if room_data else None

    @property
    def min_temp(self) -> float:
        """Per-room lower bound, as sent by the backend."""
        room_data = self.room_data
        if room_data and room_data.room.minimum_temperature is not None:
            return room_data.room.minimum_temperature
        return FALLBACK_MIN_TEMP

    @property
    def max_temp(self) -> float:
        """Per-room upper bound, as sent by the backend."""
        room_data = self.room_data
        if room_data and room_data.room.maximum_temperature is not None:
            return room_data.room.maximum_temperature
        return FALLBACK_MAX_TEMP

    @property
    def hvac_mode(self) -> HVACMode | None:
        """``OFF`` when the room is switched off, otherwise ``HEAT``."""
        room_data = self.room_data
        if room_data is None:
            return None
        return HVACMode.OFF if room_data.room.is_turned_off else HVACMode.HEAT

    @property
    def hvac_action(self) -> HVACAction | None:
        """Derived from ``Room.radiatorStatus`` (case-insensitive, task §18).

        No valve percentage is invented; the backend only exposes a coarse
        heat level.
        """
        room_data = self.room_data
        if room_data is None:
            return None
        if room_data.room.is_turned_off:
            return HVACAction.OFF
        status = (room_data.room.radiator_status or "").strip().lower()
        if status in RADIATOR_HEATING_STATUSES:
            return HVACAction.HEATING
        if status == RADIATOR_STATUS_OFF:
            return HVACAction.IDLE
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Room facts that have no first-class climate representation."""
        room_data = self.room_data
        if room_data is None:
            return None
        return {
            ATTR_SCHEDULE_ACTIVE: room_data.room.is_schedule_active,
            ATTR_RADIATOR_STATUS: room_data.room.radiator_status,
            ATTR_THERMOSTAT_COUNT: len(room_data.thermostats),
        }

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Write a room setpoint.

        **This pauses the room's schedule.**  The backend turns any manual
        setpoint into an indefinite hold (``isScheduleActive`` goes false and,
        with ``MANUAL_MODE_SWITCH_BACK_MODE_INFINITE``, stays false).  The
        integration deliberately does not re-enable the schedule behind the
        user's back — that is what ``switch.<room>_schedule`` is for (task §16).
        """
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is None:
            return
        room_data = self.room_data
        if room_data is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="room_unavailable"
            )
        if not self.min_temp <= temperature <= self.max_temp:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="temperature_out_of_range",
                translation_placeholders={
                    "value": str(temperature),
                    "min": str(self.min_temp),
                    "max": str(self.max_temp),
                },
            )

        def _optimistic() -> None:
            room_data.room.maximum_target_temperature = temperature
            # Mirror the backend's documented side effect immediately, so the
            # schedule switch does not show a stale "on" until the next poll.
            room_data.room.is_schedule_active = False
            room_data.room.is_turned_off = False

        await self._async_write(
            self.coordinator.client.set_temperature(
                self._room_id, temperature, room=room_data.room
            ),
            _optimistic,
        )

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Switch the room off, or back on."""
        if hvac_mode is HVACMode.OFF:
            await self.async_turn_off()
        elif hvac_mode is HVACMode.HEAT:
            await self.async_turn_on()
        else:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unsupported_hvac_mode",
                translation_placeholders={"mode": str(hvac_mode)},
            )

    async def async_turn_off(self) -> None:
        """``PUT v2/rooms/{id}/operational-mode`` with ``{"mode": "OFF"}``."""
        room_data = self.room_data
        if room_data is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="room_unavailable"
            )

        def _optimistic() -> None:
            room_data.room.is_turned_off = True

        await self._async_write(
            self.coordinator.client.turn_room_off(self._room_id), _optimistic
        )

    async def async_turn_on(self) -> None:
        """Resume heating by re-writing the room's current setpoint.

        The API has no confirmed "operational mode ON"; the only validated way
        back out of ``OFF`` is a setpoint write (or re-enabling the schedule),
        so nothing is invented here (task §17).
        """
        room_data = self.room_data
        if room_data is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="room_unavailable"
            )
        target = room_data.room.maximum_target_temperature
        if target is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="cannot_turn_on"
            )
        await self.async_set_temperature(**{ATTR_TEMPERATURE: target})
