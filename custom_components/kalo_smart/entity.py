"""Shared entity plumbing for KALO Smart.

Three device shapes exist in the registry:

* one device per **KALO home** (room group), which carries the away mode;
* one device per **KALO room**, which carries every room-level entity — the
  backend controls temperature per room, not per thermostat;
* one device per **physical thermostat**, attached to its room via
  ``via_device_id``, carrying the child lock and the device-reported
  diagnostics.

A room with no thermostat is normal and simply has no child device.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import ApiError, Device, KaloError, RateLimitError, RoomGroup
from .const import DOMAIN
from .coordinator import KaloDataUpdateCoordinator, KaloRoomData

MANUFACTURER = "KALO"


class KaloEntity(CoordinatorEntity[KaloDataUpdateCoordinator]):
    """Base for every KALO entity: naming and the write path."""

    _attr_has_entity_name = True

    async def _async_write(
        self, coro: Any, optimistic: Callable[[], None] | None = None
    ) -> None:
        """Await a client write, apply an optimistic update, then refresh.

        The optimistic callback runs only after the backend has accepted the
        write, and only mutates the coordinator snapshot — the very next
        refresh overwrites it with whatever the cloud actually says.
        """
        try:
            await coro
        except RateLimitError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="rate_limited"
            ) from err
        except ApiError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="write_failed",
                translation_placeholders={
                    "status": str(err.status_code),
                    "detail": _error_detail(err),
                },
            ) from err
        except KaloError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="write_failed",
                translation_placeholders={"status": "?", "detail": str(err)},
            ) from err
        if optimistic is not None:
            optimistic()
            self.coordinator.async_update_listeners()
        await self.coordinator.async_refresh_after_write()


class KaloHomeEntity(KaloEntity):
    """Base for entities that represent a KALO home (room group)."""

    def __init__(
        self, coordinator: KaloDataUpdateCoordinator, group_id: str, key: str
    ) -> None:
        """Initialise the entity for the home ``group_id``."""
        super().__init__(coordinator)
        self._group_id = group_id
        self._attr_unique_id = f"{DOMAIN}_{group_id}_{key}"
        group = coordinator.data.groups[group_id]
        self._attr_device_info = dr.DeviceInfo(
            identifiers={(DOMAIN, f"home_{group_id}")},
            name=group.display_name or group.user_device_name or "Home",
            manufacturer=MANUFACTURER,
            model="Home",
        )

    @property
    def room_group(self) -> RoomGroup | None:
        """The home's current snapshot, or ``None`` if it has disappeared."""
        return self.coordinator.data.groups.get(self._group_id)

    @property
    def available(self) -> bool:
        """Available while the coordinator succeeds and the home still exists."""
        return super().available and self.group is not None


class KaloRoomEntity(KaloEntity):
    """Base for entities that represent a KALO room."""

    def __init__(
        self, coordinator: KaloDataUpdateCoordinator, room_id: str, key: str
    ) -> None:
        """Initialise the entity for ``room_id``."""
        super().__init__(coordinator)
        self._room_id = room_id
        self._attr_unique_id = f"{DOMAIN}_{room_id}_{key}"
        room_data = coordinator.data.rooms[room_id]
        self._attr_device_info = dr.DeviceInfo(
            identifiers={(DOMAIN, f"room_{room_id}")},
            name=room_data.name,
            manufacturer=MANUFACTURER,
            model="Room",
            suggested_area=room_data.name,
        )

    @property
    def room_data(self) -> KaloRoomData | None:
        """The room's current snapshot, or ``None`` if it has disappeared."""
        return self.coordinator.data.room(self._room_id)

    @property
    def available(self) -> bool:
        """Available while the coordinator succeeds and the room still exists."""
        return super().available and self.room_data is not None


class KaloDeviceEntity(KaloRoomEntity):
    """Base for entities that represent one physical thermostat."""

    def __init__(
        self,
        coordinator: KaloDataUpdateCoordinator,
        room_id: str,
        serial: str,
        key: str,
    ) -> None:
        """Initialise the entity for the thermostat with ``serial``."""
        super().__init__(coordinator, room_id, key)
        self._serial = serial
        self._attr_unique_id = f"{DOMAIN}_{serial}_{key}"
        self._attr_device_info = dr.DeviceInfo(
            identifiers={(DOMAIN, f"device_{serial}")},
            # The API sends no manufacturer field, so none is claimed here.
            name=serial,
            model="Smart radiator thermostat",
            serial_number=serial,
            via_device_id=dr.async_get_device_id_by_identifier(
                coordinator.hass,
                (DOMAIN, f"room_{room_id}"),
                config_entry_id=coordinator.config_entry.entry_id,
            ),
        )

    @property
    def device(self) -> Device | None:
        """The device's current snapshot, or ``None`` if it has disappeared."""
        found = self.coordinator.data.device(self._serial)
        return found[1] if found else None

    @property
    def available(self) -> bool:
        """The API exposes no connectivity field, so this only tracks presence."""
        return super().available and self.device is not None


def _error_detail(err: ApiError) -> str:
    """Pull the backend's own error text out of its RFC-7807 envelope."""
    body = err.json_body
    if isinstance(body, dict):
        for key in ("detail", "title", "errorKey", "errorCode"):
            if value := body.get(key):
                return str(value)
    return (err.body or "").strip()[:120] or "no detail"
