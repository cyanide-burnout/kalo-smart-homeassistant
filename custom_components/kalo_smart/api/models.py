"""Lightweight, tolerant models for the KALO Smart object model.

Design rules (see task §15):

* known fields become typed attributes,
* unknown fields are tolerated and kept in ``raw``,
* missing optional fields never raise.

The backend is undocumented and may add fields at any time, so nothing here
does strict schema validation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .const import DEVICE_TYPE_THERMOSTAT


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "false"):
            return lowered == "true"
    return None


def _as_str(value: Any) -> str | None:
    if value is None:
        return None
    return value if isinstance(value, str) else str(value)


def _as_name(value: Any) -> str | None:
    """Like :func:`_as_str`, but treats the empty string as "no value".

    The live API returns ``displayName: ""`` and ``floorLevel: ""`` rather than
    omitting them (observed 2026-08-23), so callers get ``None`` and can fall
    back cleanly.
    """
    text = _as_str(value)
    return text or None


@dataclass(slots=True)
class RoomGroup:
    """An apartment / home (``GET /resident-data/api/v1/room-groups``)."""

    id: str
    display_name: str | None = None
    user_device_name: str | None = None
    room_ids: list[str] = field(default_factory=list)
    tenancy_type: str | None = None      # MAIN_TENANT | SUB_TENANT
    user_type: str | None = None         # MAIN_USER | SUB_USER | NON_ONBOARDED_USER
    profile_name: str | None = None      # PROFILE_APP_AWAY | PROFILE_APP_SCHEDULE | NO_PROFILE
    profile_in_sync: bool | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> "RoomGroup":
        profile = data.get("profile") or {}
        if not isinstance(profile, dict):
            profile = {}
        room_ids = data.get("roomIds")
        return cls(
            id=_as_str(data.get("id")) or "",
            display_name=_as_name(data.get("displayName")),
            user_device_name=_as_name(data.get("userDeviceName")),
            room_ids=[str(r) for r in room_ids] if isinstance(room_ids, list) else [],
            tenancy_type=_as_str(data.get("tenancyType")),
            user_type=_as_str(data.get("userType")),
            profile_name=_as_str(profile.get("name")),
            profile_in_sync=_as_bool(profile.get("isInSync")),
            raw=data,
        )


@dataclass(slots=True)
class Room:
    """A room (``GET /homer/v2/rooms``).

    ``maximum_target_temperature`` is the *effective room setpoint* the app's
    dial shows and writes — not an upper bound.  The bound is
    ``maximum_temperature`` (CONFIRMED, spec §9).
    """

    id: str
    room_group_id: str | None = None
    display_name: str | None = None
    floor_level: str | None = None
    usage_type: str | None = None
    average_temperature: float | None = None
    average_humidity: float | None = None
    maximum_target_temperature: float | None = None
    minimum_temperature: float | None = None
    maximum_temperature: float | None = None
    radiator_status: str | None = None
    is_schedule_active: bool | None = None
    is_turned_off: bool | None = None
    is_window_open: bool | None = None
    is_window_open_detection_enabled: bool | None = None
    # Observed live 2026-08-23, absent from the static spec:
    # {"switchBackMode": "MANUAL_MODE_SWITCH_BACK_MODE_INFINITE",
    #  "durationInSeconds": 3600}
    manual_mode_switch_back: dict[str, Any] | None = None
    schedule: dict[str, Any] | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> "Room":
        schedule = data.get("schedule")
        switch_back = data.get("manualModeSwitchBack")
        return cls(
            id=_as_str(data.get("id")) or "",
            room_group_id=_as_str(data.get("roomGroupId")),
            display_name=_as_name(data.get("displayName")),
            floor_level=_as_name(data.get("floorLevel")),
            usage_type=_as_str(data.get("usageType")),
            average_temperature=_as_float(data.get("averageTemperature")),
            average_humidity=_as_float(data.get("averageHumidity")),
            maximum_target_temperature=_as_float(data.get("maximumTargetTemperature")),
            minimum_temperature=_as_float(data.get("minimumTemperature")),
            maximum_temperature=_as_float(data.get("maximumTemperature")),
            radiator_status=_as_str(data.get("radiatorStatus")),
            is_schedule_active=_as_bool(data.get("isScheduleActive")),
            is_turned_off=_as_bool(data.get("isTurnedOff")),
            is_window_open=_as_bool(data.get("isWindowOpen")),
            is_window_open_detection_enabled=_as_bool(data.get("isWindowOpenDetectionEnabled")),
            manual_mode_switch_back=switch_back if isinstance(switch_back, dict) else None,
            schedule=schedule if isinstance(schedule, dict) else None,
            raw=data,
        )

    @property
    def target_temperature(self) -> float | None:
        """Friendlier alias for the effective room setpoint."""
        return self.maximum_target_temperature


@dataclass(slots=True)
class Device:
    """A device, usually an MClimate smart radiator thermostat.

    ``GET /homer/v2/devices``.  Only ``SMART_RADIATOR_THERMOSTAT`` is
    controllable by the official app (CONFIRMED, spec §8).
    """

    serial: str | None = None
    thing_id: str | None = None
    room_id: str | None = None
    manufacturer: str | None = None
    display_name: str | None = None
    type: str | None = None
    temperature: float | None = None
    target_temperature: float | None = None
    humidity: float | None = None
    battery: float | None = None
    child_lock: bool | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> "Device":
        return cls(
            serial=_as_str(data.get("serial")),
            thing_id=_as_str(data.get("thingId")),
            room_id=_as_str(data.get("roomId")),
            manufacturer=_as_str(data.get("manufacturer")),
            display_name=_as_name(data.get("displayName")),
            type=_as_str(data.get("type")),
            temperature=_as_float(data.get("temperature")),
            target_temperature=_as_float(data.get("targetTemperature")),
            humidity=_as_float(data.get("humidity")),
            battery=_as_float(data.get("battery")),
            child_lock=_as_bool(data.get("childLock")),
            raw=data,
        )

    @property
    def is_thermostat(self) -> bool:
        return self.type == DEVICE_TYPE_THERMOSTAT

    @property
    def label(self) -> str:
        """A human-usable name.

        Live payloads set ``displayName`` to the ``thingId`` verbatim (observed
        2026-08-23), which is not a name — prefer the serial in that case.
        """
        if self.display_name and self.display_name != self.thing_id:
            return self.display_name
        return self.serial or self.thing_id or "unknown device"

    @property
    def eui(self) -> str | None:
        """The ``eui<16hex>`` part of ``thingId``, if present.

        ``thingId`` is ``io.beyonnex.connect:eui<16 hex>`` (CONFIRMED, §6).
        Which token ``/devices/{deviceEUI}/childLock`` expects is UNKNOWN —
        see :meth:`kalo_smart.client.KaloClient.probe_child_lock_identifier`.
        """
        if not self.thing_id or ":" not in self.thing_id:
            return None
        return self.thing_id.rsplit(":", 1)[1] or None

    @property
    def dev_eui_hex(self) -> str | None:
        """Bare 16-hex DevEUI (``eui`` prefix stripped)."""
        eui = self.eui
        if eui and eui.lower().startswith("eui"):
            return eui[3:] or None
        return eui

    @property
    def child_lock_identifier(self) -> str | None:
        """The ``{deviceEUI}`` token for ``/devices/{deviceEUI}/childLock``.

        **CONFIRMED live 2026-08-23:** the backend expects the **bare 16-hex
        DevEUI** (``0011223344556601``).  The ``eui``-prefixed form returns
        HTTP 500 ``DITTO_API_UPDATE_CHILDLOCK_ERROR``.  This resolves spec §14
        item 2, which listed the token form as UNKNOWN.
        """
        return self.dev_eui_hex

    def child_lock_identifier_candidates(self) -> list[tuple[str, str]]:
        """``(label, value)`` candidates for ``{deviceEUI}``, best first.

        The first entry is now the confirmed form; the rest are kept so the
        probe can still be re-run against a different firmware or account.
        """
        candidates: list[tuple[str, str]] = []
        if self.dev_eui_hex:
            candidates.append(("bare 16-hex DevEUI (CONFIRMED live)", self.dev_eui_hex))
        if self.eui and self.eui != self.dev_eui_hex:
            candidates.append(("eui<hex> (from thingId)", self.eui))
        if self.thing_id:
            candidates.append(("full thingId", self.thing_id))
        if self.serial:
            candidates.append(("serial", self.serial))
        return candidates


@dataclass(slots=True)
class RoomState:
    """A room plus the devices attached to it."""

    room: Room
    devices: list[Device] = field(default_factory=list)

    @property
    def thermostats(self) -> list[Device]:
        return [d for d in self.devices if d.is_thermostat]


@dataclass(slots=True)
class HomeState:
    """Combined hierarchy: room group -> rooms -> devices.

    Rooms whose ``roomGroupId`` matches no fetched group land in
    ``orphan_rooms``; devices whose ``roomId`` matches no room land in
    ``orphan_devices``.  Nothing is silently dropped (unlike the app, which
    discards device-less rooms — CONFIRMED, spec §6).
    """

    room_groups: list[RoomGroup] = field(default_factory=list)
    rooms_by_group: dict[str, list[RoomState]] = field(default_factory=dict)
    orphan_rooms: list[RoomState] = field(default_factory=list)
    orphan_devices: list[Device] = field(default_factory=list)

    def iter_rooms(self):
        for states in self.rooms_by_group.values():
            yield from states
        yield from self.orphan_rooms

    def find_room(self, room_id: str) -> RoomState | None:
        for state in self.iter_rooms():
            if state.room.id == room_id:
                return state
        return None


@dataclass(slots=True)
class CommandResult:
    """Raw result of a write call, kept verbose for protocol validation."""

    method: str
    url: str
    status_code: int
    body: str | None = None
    json_body: Any = None
    elapsed_ms: float | None = None

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    def summary(self) -> str:
        payload = self.json_body if self.json_body is not None else (self.body or "")
        return f"HTTP {self.status_code} {self.method} {self.url} body={payload!r}"
