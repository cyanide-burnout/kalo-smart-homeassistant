"""Binary sensor platform — the room's open-window state."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import KaloConfigEntry, KaloDataUpdateCoordinator
from .entity import KaloRoomEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: KaloConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up one open-window sensor per room."""
    coordinator = entry.runtime_data
    async_add_entities(
        KaloWindowOpen(coordinator, room_id) for room_id in coordinator.data.rooms
    )


class KaloWindowOpen(KaloRoomEntity, BinarySensorEntity):
    """``Room.isWindowOpen`` (task §21).

    This is the backend's own drop-in-temperature detection, not a contact
    sensor, so it only reflects what KALO believes about the room.
    """

    _attr_device_class = BinarySensorDeviceClass.WINDOW
    _attr_translation_key = "window_open"

    def __init__(self, coordinator: KaloDataUpdateCoordinator, room_id: str) -> None:
        """Initialise the open-window sensor."""
        super().__init__(coordinator, room_id, "window_open")

    @property
    def is_on(self) -> bool | None:
        """True when KALO reports the window as open."""
        room_data = self.room_data
        return room_data.room.is_window_open if room_data else None
