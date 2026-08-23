"""Diagnostics for KALO Smart.

Everything that could identify the account or authorise a request is redacted
(task §28).  What is left is the protocol shape, which is the reason this
integration needs diagnostics at all: the API is undocumented and its payloads
have already been observed to drift from the reverse-engineered spec.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration

from .const import (
    CONF_UPDATE_MODE,
    DEFAULT_UPDATE_MODE,
    DOMAIN,
    LEGACY_CONF_UPDATE_INTERVAL,
)
from .coordinator import KaloConfigEntry

# Credentials, bearer material and every backend identifier.  Room and device
# ids are account-scoped handles, so they go too — the structure survives, the
# identifiers do not.
TO_REDACT = {
    CONF_EMAIL,
    CONF_PASSWORD,
    "Authorization",
    "access_token",
    "displayName",
    "email",
    "id",
    "id_token",
    "refresh_token",
    "roomGroupId",
    "roomId",
    "serial",
    "sub",
    "thingId",
    "unique_id",
    "userDeviceName",
    "username",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: KaloConfigEntry
) -> dict[str, Any]:
    """Return sanitized diagnostics for a config entry."""
    coordinator = entry.runtime_data
    integration = await async_get_integration(hass, DOMAIN)
    data = coordinator.data

    rooms = list(data.rooms.values()) if data else []
    devices = [device for room in rooms for device in room.devices]
    tokens = coordinator.client.tokens

    return {
        "integration": {
            "domain": DOMAIN,
            "version": integration.version and str(integration.version),
            "official": False,
        },
        "options": {
            CONF_UPDATE_MODE: entry.options.get(CONF_UPDATE_MODE, DEFAULT_UPDATE_MODE),
            LEGACY_CONF_UPDATE_INTERVAL: entry.options.get(LEGACY_CONF_UPDATE_INTERVAL),
        },
        "coordinator": {
            # None means on-demand: no periodic cycle is scheduled.
            "update_interval_seconds": (
                coordinator.update_interval.total_seconds()
                if coordinator.update_interval
                else None
            ),
            "last_update_success": coordinator.last_update_success,
            "consecutive_failures": coordinator.consecutive_failures,
            "metadata_fetched_at": (
                coordinator.metadata_fetched_at.isoformat()
                if coordinator.metadata_fetched_at
                else None
            ),
        },
        "auth": {
            # The tokens themselves are never included; only how long the
            # current access token has left, which is the field that made the
            # ~5-minute lifetime visible in the first place.
            "has_access_token": tokens is not None,
            "has_refresh_token": bool(tokens and tokens.refresh_token),
            "access_token_expires_in": tokens.expires_in if tokens else None,
            "access_token_lifetime": tokens.lifetime if tokens else None,
        },
        "counts": {
            "room_groups": len(data.groups) if data else 0,
            "rooms": len(rooms),
            "devices": len(devices),
            "rooms_without_devices": sum(1 for room in rooms if not room.devices),
        },
        "usage_types": sorted(
            {room.room.usage_type for room in rooms if room.room.usage_type}
        ),
        "device_types": sorted({device.type for device in devices if device.type}),
        "api_field_names": coordinator.api_field_names(),
        "room_groups": async_redact_data(
            [group.raw for group in data.groups.values()] if data else [], TO_REDACT
        ),
        "rooms": async_redact_data([room.room.raw for room in rooms], TO_REDACT),
        "devices": async_redact_data([device.raw for device in devices], TO_REDACT),
    }
