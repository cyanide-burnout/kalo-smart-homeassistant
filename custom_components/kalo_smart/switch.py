"""Switch platform — home away mode, schedule, open-window detection and child lock."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import KaloConfigEntry, KaloDataUpdateCoordinator
from .api import PROFILE_AWAY, PROFILE_SCHEDULE, RoomGroup
from .entity import KaloDeviceEntity, KaloHomeEntity, KaloRoomEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: KaloConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the away switch per home, the room switches and the child locks."""
    coordinator = entry.runtime_data
    entities: list[SwitchEntity] = [
        KaloAwaySwitch(coordinator, group_id) for group_id in coordinator.data.groups
    ]
    for room_id, room_data in coordinator.data.rooms.items():
        entities.extend(
            (
                KaloScheduleSwitch(coordinator, room_id),
                KaloWindowDetectionSwitch(coordinator, room_id),
            )
        )
        # The child-lock endpoint is keyed by the bare DevEUI; a device without
        # one cannot be controlled, so no entity is created for it.
        entities.extend(
            KaloChildLockSwitch(coordinator, room_id, device.serial)
            for device in room_data.devices
            if device.serial and device.child_lock_identifier
        )
    async_add_entities(entities)


class KaloAwaySwitch(KaloHomeEntity, SwitchEntity):
    """The home's away mode, the same as the away button of the KALO app.

    On puts every thermostat of the home into frost protection; off returns
    every room of the home to its weekly schedule, which also ends manual
    holds.  Writes are skipped when the home is already in the requested
    state, so an automation that fires twice does not restart the rollout.
    """

    _attr_translation_key = "away"

    def __init__(self, coordinator: KaloDataUpdateCoordinator, group_id: str) -> None:
        """Initialise the away switch."""
        super().__init__(coordinator, group_id, "away")

    @property
    def is_on(self) -> bool | None:
        """True while the home's away profile is selected."""
        group = self.room_group
        return group.is_away if group else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Whether the profile has reached every thermostat yet."""
        group = self.room_group
        return {"in_sync": group.profile_in_sync} if group else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Switch the home to away."""
        group = self.room_group
        if group is not None and not group.is_away:
            await self._async_set(group, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Return the home to its schedule, only when it is away."""
        group = self.room_group
        if group is not None and group.is_away:
            await self._async_set(group, False)

    async def _async_set(self, group: RoomGroup, away: bool) -> None:
        def _optimistic() -> None:
            group.profile_name = PROFILE_AWAY if away else PROFILE_SCHEDULE
            group.profile_in_sync = False

        await self._async_write(
            self.coordinator.client.set_away(self._group_id, away), _optimistic
        )


class KaloScheduleSwitch(KaloRoomEntity, SwitchEntity):
    """``Room.isScheduleActive``.

    Turning this on resumes the weekly schedule; the schedule is also what a
    manual setpoint pauses, so this switch is how a room gets back out of a
    manual hold.
    """

    _attr_translation_key = "schedule"

    def __init__(self, coordinator: KaloDataUpdateCoordinator, room_id: str) -> None:
        """Initialise the schedule switch."""
        super().__init__(coordinator, room_id, "schedule")

    @property
    def is_on(self) -> bool | None:
        """True while the room follows its weekly schedule."""
        room_data = self.room_data
        return room_data.room.is_schedule_active if room_data else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Resume the schedule."""
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Pause the schedule, holding the current setpoint."""
        await self._async_set(False)

    async def _async_set(self, active: bool) -> None:
        room_data = self.room_data

        def _optimistic() -> None:
            if room_data is not None:
                room_data.room.is_schedule_active = active

        await self._async_write(
            self.coordinator.client.set_schedule_active(self._room_id, active),
            _optimistic,
        )


class KaloWindowDetectionSwitch(KaloRoomEntity, SwitchEntity):
    """``Room.isWindowOpenDetectionEnabled``."""

    _attr_translation_key = "window_detection"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: KaloDataUpdateCoordinator, room_id: str) -> None:
        """Initialise the open-window detection switch."""
        super().__init__(coordinator, room_id, "window_detection")

    @property
    def is_on(self) -> bool | None:
        """True while KALO watches this room for an open window."""
        room_data = self.room_data
        return room_data.room.is_window_open_detection_enabled if room_data else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable open-window detection."""
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable open-window detection."""
        await self._async_set(False)

    async def _async_set(self, enabled: bool) -> None:
        room_data = self.room_data

        def _optimistic() -> None:
            if room_data is not None:
                room_data.room.is_window_open_detection_enabled = enabled

        await self._async_write(
            self.coordinator.client.set_open_window_detection(self._room_id, enabled),
            _optimistic,
        )


class KaloChildLockSwitch(KaloDeviceEntity, SwitchEntity):
    """``Device.childLock`` for one physical thermostat."""

    _attr_translation_key = "child_lock"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: KaloDataUpdateCoordinator,
        room_id: str,
        serial: str,
    ) -> None:
        """Initialise the child-lock switch."""
        super().__init__(coordinator, room_id, serial, "child_lock")

    @property
    def is_on(self) -> bool | None:
        """True while the thermostat's buttons are locked."""
        device = self.device
        return device.child_lock if device else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Lock the thermostat's buttons."""
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Unlock the thermostat's buttons."""
        await self._async_set(False)

    async def _async_set(self, enabled: bool) -> None:
        device = self.device
        if device is None:
            return

        def _optimistic() -> None:
            device.child_lock = enabled

        # The client derives the bare 16-hex DevEUI from the device itself.
        await self._async_write(
            self.coordinator.client.set_child_lock(device, enabled), _optimistic
        )
