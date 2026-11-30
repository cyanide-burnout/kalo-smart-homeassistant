"""The single source of truth for every KALO Smart entity.

One coordinator per config entry refreshes the *whole* account in one cycle.
Entities never talk to the API for reads; they read
:attr:`KaloDataUpdateCoordinator.data`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.translation import async_get_translations
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    ApiError,
    AuthenticationError,
    AuthorizationError,
    ChallengeRequired,
    Device,
    KaloClient,
    RateLimitError,
    Room,
    RoomGroup,
    UnauthorizedError,
)
from .const import (
    BACKOFF_BASE_SECONDS,
    BACKOFF_MAX_SECONDS,
    COGNITO_AUTH_FAILURE_CODES,
    CONVERGENCE_REFRESH_DELAY,
    DOMAIN,
    METADATA_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)

type KaloConfigEntry = ConfigEntry[KaloDataUpdateCoordinator]


@dataclass(slots=True)
class KaloRoomData:
    """One KALO room plus everything that hangs off it."""

    room: Room
    devices: list[Device] = field(default_factory=list)
    group: RoomGroup | None = None
    name: str = ""

    @property
    def id(self) -> str:
        """Return the backend room id — the stable half of every unique id."""
        return self.room.id

    @property
    def thermostats(self) -> list[Device]:
        """Physical radiator thermostats in this room, if any.

        A room can legitimately have none.
        """
        return [device for device in self.devices if device.is_thermostat]


@dataclass(slots=True)
class KaloData:
    """The whole account, as one immutable-ish snapshot."""

    rooms: dict[str, KaloRoomData] = field(default_factory=dict)
    groups: dict[str, RoomGroup] = field(default_factory=dict)

    def room(self, room_id: str) -> KaloRoomData | None:
        """Find a room by its backend id."""
        return self.rooms.get(room_id)

    def device(self, serial: str) -> tuple[KaloRoomData, Device] | None:
        """Find a device (and its room) by serial."""
        for room_data in self.rooms.values():
            for device in room_data.devices:
                if device.serial == serial:
                    return room_data, device
        return None


class KaloDataUpdateCoordinator(DataUpdateCoordinator[KaloData]):
    """Poll the KALO cloud once per cycle for the entire account."""

    config_entry: KaloConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: KaloConfigEntry,
        client: KaloClient,
        update_interval: int | None,
    ) -> None:
        """Initialise the coordinator.

        ``update_interval=None`` is on-demand mode: no periodic cycle is
        scheduled at all, and the only refreshes are the one at setup, the one
        after each write, and any Home Assistant asks for explicitly.
        """
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=(
                timedelta(seconds=update_interval)
                if update_interval is not None
                else None
            ),
        )
        self.client = client
        # Slow-moving metadata, refreshed on its own schedule.
        self._groups: dict[str, RoomGroup] = {}
        self._room_names: dict[str, str] = {}
        self._metadata_fetched_at: datetime | None = None
        self._usage_type_labels: dict[str, str] = {}
        # Failure backoff.
        self._consecutive_failures = 0
        # The single pending convergence refresh.
        self._convergence_unsub: CALLBACK_TYPE | None = None

    # ------------------------------------------------------------------
    # Update cycle
    # ------------------------------------------------------------------
    async def _async_update_data(self) -> KaloData:
        """Refresh the account.

        Three requests on a normal cycle (``room-groups``, ``v2/rooms`` and
        ``v2/devices``), plus the room names when they have aged out.  The room
        groups are read every cycle because they carry the away profile.
        """
        try:
            if self._metadata_is_stale():
                await self._async_refresh_metadata()
            else:
                await self._async_refresh_groups()

            rooms = await self.client.get_rooms()
            devices = await self.client.get_devices()

            # A room whose group we have never seen means the topology changed
            # under us — pick the metadata back up rather than waiting hours.
            if self._topology_changed(rooms):
                await self._async_refresh_metadata()
        except (AuthenticationError, ChallengeRequired) as err:
            raise self._auth_or_transient(err) from err
        except UnauthorizedError as err:
            self._consecutive_failures += 1
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="auth_expired"
            ) from err
        except ApiError as err:
            raise self._api_failure(err) from err

        self._consecutive_failures = 0
        data = self._assemble(rooms, devices)
        _LOGGER.debug(
            "Refreshed %s room(s) and %s device(s) across %s group(s)",
            len(data.rooms),
            sum(len(room.devices) for room in data.rooms.values()),
            len(data.groups),
        )
        return data

    def _metadata_is_stale(self) -> bool:
        if self._metadata_fetched_at is None:
            return True
        return dt_util.utcnow() - self._metadata_fetched_at >= METADATA_INTERVAL

    def _topology_changed(self, rooms: list[Room]) -> bool:
        """Report whether a room references a group we have not fetched."""
        known = set(self._groups)
        return any(
            room.room_group_id and room.room_group_id not in known for room in rooms
        )

    async def _async_refresh_groups(self) -> None:
        """Re-read room groups, which carry the away profile."""
        groups = await self.client.get_room_groups()
        self._groups = {group.id: group for group in groups if group.id}

    async def _async_refresh_metadata(self) -> None:
        """Re-read room groups and room names."""
        await self._async_refresh_groups()

        names: dict[str, str] = {}
        for group_id in self._groups:
            try:
                names.update(await self.client.get_room_names(group_id))
            except ApiError as err:
                # Names are cosmetic; never fail a refresh over them.
                _LOGGER.debug("room-names for %s unavailable: %s", group_id, err)
        self._room_names = {k: v for k, v in names.items() if v}
        self._metadata_fetched_at = dt_util.utcnow()

    def _assemble(self, rooms: list[Room], devices: list[Device]) -> KaloData:
        """Join rooms, devices and groups into the entity-facing snapshot."""
        home = self.client.assemble_home_state(
            list(self._groups.values()), rooms, devices, dict(self._room_names)
        )
        sole_group = (
            next(iter(self._groups.values())) if len(self._groups) == 1 else None
        )

        data = KaloData(groups=dict(self._groups))
        for group_id, room_states in home.rooms_by_group.items():
            group = self._groups.get(group_id)
            for state in room_states:
                data.rooms[state.room.id] = KaloRoomData(
                    room=state.room,
                    devices=state.devices,
                    group=group,
                    name=self._resolve_name(state.room),
                )
        # Rooms the backend could not attribute to a group still get entities;
        # dropping them would silently hide a working room.
        for state in home.orphan_rooms:
            data.rooms[state.room.id] = KaloRoomData(
                room=state.room,
                devices=state.devices,
                group=sole_group,
                name=self._resolve_name(state.room),
            )
        return data

    # ------------------------------------------------------------------
    # Naming
    # ------------------------------------------------------------------
    async def async_load_usage_type_labels(self) -> None:
        """Cache localised ``usageType`` labels for the user's language.

        The labels live under the ``common`` category because hassfest allows
        only a fixed set of top-level keys in ``strings.json``, and a custom
        one would fail validation.

        Loaded once per setup; the labels only change when the user changes
        Home Assistant's language, which reloads integrations anyway.
        """
        prefix = f"component.{DOMAIN}.common.usage_type_"
        try:
            translations = await async_get_translations(
                self.hass, self.hass.config.language, "common", {DOMAIN}
            )
        except Exception:
            _LOGGER.debug("Usage-type translations unavailable", exc_info=True)
            return
        self._usage_type_labels = {
            key.removeprefix(prefix): value
            for key, value in translations.items()
            if key.startswith(prefix)
        }

    def _resolve_name(self, room: Room) -> str:
        """Pick the best available room label.

        Priority: explicit ``displayName`` -> the ``room-names``
        map -> a translated ``usageType`` -> the room id.  On the validated
        account the first two are always empty, so ``usageType`` does the work.
        """
        if room.display_name:
            return room.display_name
        if mapped := self._room_names.get(room.id):
            return mapped
        if room.usage_type:
            if label := self._usage_type_labels.get(room.usage_type.lower()):
                return label
            # An unknown usage type still reads better than a UUID.
            return room.usage_type.replace("_", " ").title()
        return f"Room {room.id}"

    # ------------------------------------------------------------------
    # Error mapping
    # ------------------------------------------------------------------
    def _auth_or_transient(self, err: Exception) -> Exception:
        """Cognito failed — decide between reauth and "try again later".

        A wrong password is permanent; Cognito being throttled or unhealthy is
        not, and must not push the user into a reauth dialog.
        """
        if isinstance(err, ChallengeRequired):
            return ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="challenge_required",
                translation_placeholders={"challenge": err.challenge_name},
            )
        code = getattr(err, "code", None)
        if code in COGNITO_AUTH_FAILURE_CODES:
            return ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            )
        self._consecutive_failures += 1
        return UpdateFailed(
            f"Cognito authentication is unavailable ({code or 'unknown error'})",
            retry_after=self._backoff_seconds(),
        )

    def _api_failure(self, err: ApiError) -> UpdateFailed:
        """Turn an HTTP failure into an ``UpdateFailed`` with sane backoff."""
        self._consecutive_failures += 1
        retry_after: float | None = None
        if isinstance(err, RateLimitError) and err.retry_after:
            # Server-supplied Retry-After always wins.
            retry_after = min(err.retry_after, BACKOFF_MAX_SECONDS)
        message = f"KALO cloud request failed: HTTP {err.status_code}"
        if isinstance(err, RateLimitError):
            message = "KALO cloud is rate limiting this account (HTTP 429)"
        elif isinstance(err, AuthorizationError):
            message = "KALO cloud refused the request (HTTP 403)"
        return UpdateFailed(message, retry_after=self._backoff_seconds(retry_after))

    def _backoff_seconds(self, retry_after: float | None = None) -> float | None:
        """How long to wait before the next attempt, or ``None`` for normal.

        Returns ``None`` whenever the computed backoff is no longer than the
        configured interval: the coordinator's own schedule already waits that
        long, and the configured interval is never permanently changed by a
        transient failure.
        """
        if self.update_interval is None:
            # On-demand mode schedules nothing, so there is no next attempt to
            # push back — the next request will be one the user asked for.
            return None
        interval = self.update_interval.total_seconds()
        if retry_after is None:
            exponent = max(self._consecutive_failures - 1, 0)
            retry_after = min(BACKOFF_BASE_SECONDS * (2**exponent), BACKOFF_MAX_SECONDS)
        if retry_after <= interval:
            return None
        _LOGGER.debug(
            "Backing off for %.0f s after %s consecutive failure(s)",
            retry_after,
            self._consecutive_failures,
        )
        return retry_after

    # ------------------------------------------------------------------
    # Write support
    # ------------------------------------------------------------------
    async def async_refresh_after_write(self) -> None:
        """Refresh now, then once more when the hardware has had time to follow.

        The immediate refresh picks up the cloud-side room state, which is
        authoritative.  The single delayed refresh exists only so the
        device-reported diagnostics converge without waiting for the next
        background cycle; it is deliberately one-shot.
        """
        await self.async_request_refresh()
        self._schedule_convergence_refresh()

    @callback
    def _schedule_convergence_refresh(self) -> None:
        self._cancel_convergence_refresh()

        async def _converge(_now: datetime) -> None:
            self._convergence_unsub = None
            await self.async_request_refresh()

        self._convergence_unsub = async_call_later(
            self.hass, CONVERGENCE_REFRESH_DELAY, _converge
        )

    @callback
    def _cancel_convergence_refresh(self) -> None:
        if self._convergence_unsub is not None:
            self._convergence_unsub()
            self._convergence_unsub = None

    @callback
    def async_shutdown_convergence(self) -> None:
        """Drop any pending delayed refresh (called on unload)."""
        self._cancel_convergence_refresh()

    # ------------------------------------------------------------------
    # Diagnostics support
    # ------------------------------------------------------------------
    @property
    def metadata_fetched_at(self) -> datetime | None:
        """Return when room groups and names were last read."""
        return self._metadata_fetched_at

    @property
    def consecutive_failures(self) -> int:
        """Return how many refreshes have failed in a row."""
        return self._consecutive_failures

    def api_field_names(self) -> dict[str, list[str]]:
        """Field names the backend actually sent, for protocol drift checks."""
        rooms: set[str] = set()
        devices: set[str] = set()
        groups: set[str] = set()
        data: Any = self.data
        if data:
            for room_data in data.rooms.values():
                rooms.update(room_data.room.raw)
                for device in room_data.devices:
                    devices.update(device.raw)
            for group in data.groups.values():
                groups.update(group.raw)
        return {
            "room": sorted(rooms),
            "device": sorted(devices),
            "room_group": sorted(groups),
        }
