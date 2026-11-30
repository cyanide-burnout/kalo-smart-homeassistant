"""Async client for the KALO Smart / beyonnex "Homer" tenant cloud API.

Behaviour checked against the live API is marked as such, with the date;
anything not yet observed is said to be unverified.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Callable, Sequence

import httpx

from .auth import CognitoSrpAuth, TokenSet, redact_token
from .const import (
    APP_VERSION,
    DEFAULT_MAX_RETRIES,
    DEFAULT_TIMEOUT,
    HEADER_APP_VERSION,
    HOMER_BASE,
    OPERATIONAL_MODE_OFF,
    PROFILE_AWAY,
    PROFILE_SCHEDULE,
    RESIDENT_DATA_BASE,
    RETRY_STATUS_CODES,
)
from .exceptions import (
    ApiError,
    AuthorizationError,
    ConflictError,
    NotFoundError,
    ProtocolError,
    RateLimitError,
    ServerError,
    UnauthorizedError,
)
from .models import CommandResult, Device, HomeState, Room, RoomGroup, RoomState

_LOGGER = logging.getLogger(__name__)

CaptureHook = Callable[[str, Any], None]


def encode_scalar_body(value: Any) -> str:
    """Serialise a **bare JSON scalar** body.

    These endpoints take raw scalars, not objects::

        PUT /homer/rooms/{roomId}/temperature      23
        PUT /homer/rooms/{roomId}/openWindowDetection    true
        POST /homer/schedulers/{roomId}/state            false

    Integral floats are narrowed to ints so ``23.0`` goes out as ``23``.
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return json.dumps(value)


def _redact_headers(headers: dict[str, str]) -> dict[str, str]:
    """Redact the Bearer token before anything reaches a log."""
    safe = dict(headers)
    auth = safe.get("Authorization")
    if auth:
        scheme, _, token = auth.partition(" ")
        safe["Authorization"] = f"{scheme} {redact_token(token)}"
    return safe


class KaloClient:
    """Read and control KALO Smart rooms/thermostats.

    Usage::

        async with KaloClient(email, password) as client:
            rooms = await client.get_rooms()
    """

    def __init__(
        self,
        email: str | None = None,
        password: str | None = None,
        *,
        auth: CognitoSrpAuth | None = None,
        homer_base: str = HOMER_BASE,
        resident_data_base: str = RESIDENT_DATA_BASE,
        app_version: str = APP_VERSION,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        http: httpx.AsyncClient | None = None,
        capture: CaptureHook | None = None,
        log_bodies: bool = False,
    ) -> None:
        if auth is None:
            if not email:
                raise ValueError("Either an email/password pair or an auth object is required")
            auth = CognitoSrpAuth(email, password, timeout=timeout)
        self.auth = auth
        self.homer_base = homer_base.rstrip("/") + "/"
        self.resident_data_base = resident_data_base.rstrip("/") + "/"
        self.app_version = app_version
        self.max_retries = max_retries
        self._http = http or httpx.AsyncClient(timeout=timeout, follow_redirects=False)
        self._own_http = http is None
        # Called as capture(name, payload) for every response, when set.
        self._capture = capture
        # Response bodies are only logged when explicitly opted in.
        self.log_bodies = log_bodies
        self._room_cache: dict[str, Room] = {}

    # -- lifecycle ---------------------------------------------------------
    async def __aenter__(self) -> "KaloClient":
        await self.async_login()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self.auth.aclose()
        if self._own_http:
            await self._http.aclose()

    async def async_login(self) -> TokenSet:
        """Authenticate (Cognito SRP) and return the token set."""
        await self.auth.async_get_access_token()
        assert self.auth.tokens is not None
        return self.auth.tokens

    @property
    def tokens(self) -> TokenSet | None:
        return self.auth.tokens

    # -- URL building ------------------------------------------------------
    def homer_url(self, path: str) -> str:
        return self.homer_base + path.lstrip("/")

    def resident_url(self, path: str) -> str:
        return self.resident_data_base + path.lstrip("/")

    # -- request plumbing --------------------------------------------------
    async def _headers(self, *, force_refresh: bool = False, content_type: str | None = "application/json") -> dict[str, str]:
        """Headers every request carries: the Bearer token and the app version."""
        token = await self.auth.async_get_access_token(force_refresh=force_refresh)
        headers = {
            "Authorization": f"Bearer {token}",
            HEADER_APP_VERSION: self.app_version,
            "Accept": "application/json, text/plain, */*",
        }
        if content_type:
            headers["Content-Type"] = content_type
        return headers

    @staticmethod
    def _raise_for_status(response: httpx.Response, method: str, url: str) -> None:
        status = response.status_code
        if status < 400:
            return
        body = response.text
        try:
            json_body: Any = response.json()
        except ValueError:
            json_body = None

        kwargs = {"method": method, "url": url, "body": body, "json_body": json_body}
        if status == 401:
            raise UnauthorizedError(status, **kwargs)
        if status == 403:
            raise AuthorizationError(status, **kwargs)
        if status == 404:
            raise NotFoundError(status, **kwargs)
        if status == 409:
            raise ConflictError(status, **kwargs)
        if status == 429:
            retry_after = response.headers.get("Retry-After")
            try:
                retry_after_value = float(retry_after) if retry_after else None
            except ValueError:
                retry_after_value = None
            raise RateLimitError(status, retry_after=retry_after_value, **kwargs)
        if status >= 500:
            raise ServerError(status, **kwargs)
        raise ApiError(status, **kwargs)

    async def request(
        self,
        method: str,
        url: str,
        *,
        content: str | None = None,
        json_body: Any = None,
        params: dict[str, Any] | None = None,
        content_type: str | None = "application/json",
        expect_json: bool = True,
        capture_name: str | None = None,
    ) -> CommandResult:
        """Perform one authenticated request, with retry + 401 refresh.

        At most one retry, and deliberately narrow: only transport failures (connect/read errors and
        timeouts) and 502/503/504.  Auth failures, validation errors and other
        4xx are never retried — blindly repeating a write would be unsafe.

        A 401 is handled separately: the access token is force-refreshed once
        and the request replayed.

        A transport failure that exhausts the retries surfaces as
        ``ApiError`` with ``status_code == 0``.
        """
        body = content
        if body is None and json_body is not None:
            body = json.dumps(json_body)

        attempt = 0
        refreshed = False
        while True:
            headers = await self._headers(content_type=content_type)
            started = time.perf_counter()
            try:
                response = await self._http.request(
                    method, url, headers=headers, content=body, params=params
                )
            except httpx.TransportError as err:
                if attempt < self.max_retries:
                    attempt += 1
                    _LOGGER.debug("%s %s transport error (%s); retry %s", method, url, err, attempt)
                    continue
                raise ApiError(0, method=method, url=url, body=f"transport error: {err}") from err

            elapsed_ms = (time.perf_counter() - started) * 1000
            _LOGGER.debug(
                "%s %s -> %s in %.0f ms (headers=%s)",
                method, url, response.status_code, elapsed_ms, _redact_headers(headers),
            )

            # A 401 usually means the access token aged out; refresh once.
            if response.status_code == 401 and not refreshed:
                refreshed = True
                _LOGGER.debug("401 from %s; forcing a token refresh and retrying once", url)
                await self.auth.async_get_access_token(force_refresh=True)
                continue

            if response.status_code in RETRY_STATUS_CODES and attempt < self.max_retries:
                attempt += 1
                _LOGGER.debug("%s %s -> %s; retry %s", method, url, response.status_code, attempt)
                continue

            self._raise_for_status(response, method, url)

            text = response.text
            parsed: Any = None
            if expect_json and text.strip():
                try:
                    parsed = response.json()
                except ValueError:
                    # Some endpoints answer text/plain (e.g. single room-name).
                    parsed = None

            if self.log_bodies:
                _LOGGER.debug("%s %s body: %s", method, url, parsed if parsed is not None else text)

            result = CommandResult(
                method=method,
                url=url,
                status_code=response.status_code,
                body=text,
                json_body=parsed,
                elapsed_ms=elapsed_ms,
            )
            if self._capture and capture_name:
                self._capture(capture_name, parsed if parsed is not None else text)
            return result

    async def _get_json(self, url: str, *, capture_name: str | None = None, params: dict[str, Any] | None = None) -> Any:
        result = await self.request("GET", url, params=params, capture_name=capture_name)
        return result.json_body

    @staticmethod
    def _expect_list(payload: Any, what: str) -> list[dict[str, Any]]:
        if payload is None:
            return []
        if not isinstance(payload, list):
            raise ProtocolError(f"Expected a JSON array of {what}, got {type(payload).__name__}")
        return [item for item in payload if isinstance(item, dict)]

    # ------------------------------------------------------------------
    # Read operations
    # ------------------------------------------------------------------
    async def get_room_groups(self) -> list[RoomGroup]:
        """``GET /resident-data/api/v1/room-groups`` — the user's apartments/homes."""
        payload = await self._get_json(self.resident_url("room-groups"), capture_name="room-groups")
        return [RoomGroup.from_api(item) for item in self._expect_list(payload, "room groups")]

    async def get_rooms(self) -> list[Room]:
        """``GET /homer/v2/rooms`` — every room across the user's groups.

        ``displayName`` is often empty here; :meth:`get_room_names` fills it.
        """
        payload = await self._get_json(self.homer_url("v2/rooms"), capture_name="rooms")
        rooms = [Room.from_api(item) for item in self._expect_list(payload, "rooms")]
        # Cache bounds so set_temperature can validate without an extra GET.
        self._room_cache = {room.id: room for room in rooms if room.id}
        return rooms

    async def get_devices(self) -> list[Device]:
        """``GET /homer/v2/devices`` — all accessible devices."""
        payload = await self._get_json(self.homer_url("v2/devices"), capture_name="devices")
        return [Device.from_api(item) for item in self._expect_list(payload, "devices")]

    async def get_room_names(self, room_group_id: str) -> dict[str, str]:
        """``GET /resident-data/api/v1/room-groups/{id}/room-names`` — ``{roomId: displayName}``."""
        payload = await self._get_json(
            self.resident_url(f"room-groups/{room_group_id}/room-names"),
            capture_name=f"room-names-{room_group_id}",
        )
        if payload is None:
            return {}
        if not isinstance(payload, dict):
            raise ProtocolError(f"Expected an object of room names, got {type(payload).__name__}")
        return {str(k): str(v) for k, v in payload.items()}

    async def get_room_name(self, room_group_id: str, room_id: str) -> str:
        """``GET /resident-data/api/v1/room-groups/{id}/room-names/{roomId}`` — plain text response."""
        result = await self.request(
            "GET",
            self.resident_url(f"room-groups/{room_group_id}/room-names/{room_id}"),
            expect_json=False,
        )
        return (result.body or "").strip().strip('"')

    async def get_schedule(self, room_id: str) -> dict[str, Any] | None:
        """``GET /homer/schedulers/room/{roomId}`` — the weekly schedule.

        Usually unnecessary: live ``v2/rooms`` responses already embed the full
        weekly ``schedule`` per room (observed 2026-08-23), so prefer
        :attr:`Room.schedule` and keep this for cross-checking.
        """
        payload = await self._get_json(
            self.homer_url(f"schedulers/room/{room_id}"),
            capture_name=f"schedule-{room_id}",
        )
        return payload if isinstance(payload, dict) else None

    async def get_main_users(self, room_group_id: str) -> list[dict[str, Any]]:
        """``GET /resident-data/api/v1/room-groups/{id}/app-users?userType=MAIN_USER``."""
        payload = await self._get_json(
            self.resident_url(f"room-groups/{room_group_id}/app-users"),
            params={"userType": "MAIN_USER"},
            capture_name=f"app-users-{room_group_id}",
        )
        return self._expect_list(payload, "app users")

    # ------------------------------------------------------------------
    # Combined state
    # ------------------------------------------------------------------
    async def get_home_state(self, *, include_room_names: bool = True) -> HomeState:
        """Build ``RoomGroup -> Room -> Device[]``, keeping all raw ids.

        Device-less rooms are kept, not dropped.

        Three requests, plus one per room group for the names.  If you have
        already fetched the parts, call :meth:`assemble_home_state` instead of
        re-reading them.
        """
        room_groups = await self.get_room_groups()
        rooms = await self.get_rooms()
        devices = await self.get_devices()

        room_names: dict[str, str] = {}
        if include_room_names:
            for group in room_groups:
                if not group.id:
                    continue
                try:
                    room_names.update(await self.get_room_names(group.id))
                except ApiError as err:  # non-fatal: names are cosmetic
                    _LOGGER.debug("room-names for %s failed: %s", group.id, err)

        return self.assemble_home_state(room_groups, rooms, devices, room_names)

    def assemble_home_state(
        self,
        room_groups: list[RoomGroup],
        rooms: list[Room],
        devices: list[Device],
        room_names: dict[str, str] | None = None,
    ) -> HomeState:
        """Join already-fetched parts into the hierarchy — no requests.

        Rooms are attributed to a group by ``Room.roomGroupId`` first, then by
        ``RoomGroup.roomIds``, then — if the account has exactly one group — to
        that group.  The third rule exists because the live API omits
        ``roomIds`` from ``room-groups`` entirely (observed 2026-08-23), so the
        second rule can never fire there.
        """
        for room in rooms:
            if room_names and not room.display_name and room.id in room_names:
                room.display_name = room_names[room.id] or None

        devices_by_room: dict[str, list[Device]] = {}
        for device in devices:
            devices_by_room.setdefault(device.room_id or "", []).append(device)

        state = HomeState(room_groups=room_groups)
        known_group_ids = {g.id for g in room_groups}
        assigned_rooms: set[str] = set()

        for group in room_groups:
            state.rooms_by_group[group.id] = []

        sole_group = room_groups[0].id if len(room_groups) == 1 else None

        for room in rooms:
            room_state = RoomState(room=room, devices=devices_by_room.get(room.id, []))
            group_id = room.room_group_id
            if group_id and group_id in known_group_ids:
                state.rooms_by_group[group_id].append(room_state)
            else:
                # room-groups may list roomIds even when roomGroupId is absent
                owner = next(
                    (g.id for g in room_groups if room.id in g.room_ids), sole_group
                )
                if owner:
                    state.rooms_by_group[owner].append(room_state)
                else:
                    state.orphan_rooms.append(room_state)
            assigned_rooms.add(room.id)

        state.orphan_devices = [
            d for d in devices if not d.room_id or d.room_id not in assigned_rooms
        ]
        return state

    # ------------------------------------------------------------------
    # Write operations
    # ------------------------------------------------------------------
    async def set_temperature(
        self,
        room_id: str,
        temperature: float,
        *,
        validate: bool = True,
        room: Room | None = None,
    ) -> CommandResult:
        """``PUT /homer/rooms/{roomId}/temperature`` with a **bare JSON number**.

        Room-level, not device-level: the backend fans the setpoint out to the
        room's thermostats.

        Bounds come from the room's own ``minimumTemperature`` /
        ``maximumTemperature`` — never hard-coded 6..28.  Validation is skipped
        when the room's bounds are unknown.

        Fractional setpoints (20.5) are passed through unchanged.

        **Response, observed live 2026-08-23:** HTTP 200 with a bare JSON
        **integer** (``1``).
        The value matched the room's thermostat count, so "number of affected
        devices" is the leading reading — still unconfirmed against a room with
        a different device count.

        **Side effect, observed live:** this write *pauses the room's schedule*
        (``isScheduleActive`` true -> false) and, with
        ``manualModeSwitchBack.switchBackMode == MANUAL_MODE_SWITCH_BACK_MODE_INFINITE``,
        it does not resume on its own.  Use :meth:`set_schedule_active` to
        restore it.
        """
        bounds_room = room or self._room_cache.get(room_id)
        if validate and bounds_room is not None:
            low = bounds_room.minimum_temperature
            high = bounds_room.maximum_temperature
            if low is not None and temperature < low:
                raise ValueError(f"{temperature} °C is below the room minimum of {low} °C")
            if high is not None and temperature > high:
                raise ValueError(f"{temperature} °C is above the room maximum of {high} °C")
        elif validate:
            _LOGGER.debug("No cached bounds for room %s; skipping client-side validation", room_id)

        return await self.request(
            "PUT",
            self.homer_url(f"rooms/{room_id}/temperature"),
            content=encode_scalar_body(temperature),
            capture_name="set-temperature-response",
        )

    async def turn_room_off(self, room_id: str) -> CommandResult:
        """``PUT /homer/v2/rooms/{roomId}/operational-mode`` with ``{"mode":"OFF"}``.

        Only ``OFF`` is written; other modes have not been observed.
        Heating is resumed by setting a temperature or re-enabling the schedule.
        """
        return await self.request(
            "PUT",
            self.homer_url(f"v2/rooms/{room_id}/operational-mode"),
            json_body={"mode": OPERATIONAL_MODE_OFF},
            capture_name="operational-mode-response",
        )

    async def set_schedule_active(self, room_id: str, active: bool) -> CommandResult:
        """``POST /homer/schedulers/{roomId}/state`` with a **bare JSON boolean**.

        ``true`` resumes the schedule, ``false`` pauses it.
        """
        return await self.request(
            "POST",
            self.homer_url(f"schedulers/{room_id}/state"),
            content=encode_scalar_body(bool(active)),
            capture_name="schedule-state-response",
        )

    async def set_open_window_detection(self, room_id: str, enabled: bool) -> CommandResult:
        """``PUT /homer/rooms/{roomId}/openWindowDetection`` — bare JSON boolean."""
        return await self.request(
            "PUT",
            self.homer_url(f"rooms/{room_id}/openWindowDetection"),
            content=encode_scalar_body(bool(enabled)),
            capture_name="open-window-detection-response",
        )

    async def set_child_lock(self, device: Device | str, enabled: bool) -> CommandResult:
        """``PUT /homer/devices/{deviceEUI}/childLock`` — bare JSON boolean.

        Accepts a :class:`Device` (whose confirmed identifier is used) or an
        explicit identifier string.

        The ``{deviceEUI}`` token is the **bare 16-hex DevEUI**, e.g.
        ``0011223344556601`` — observed live 2026-08-23.  Returns **HTTP 204**
        with an empty body.  The ``eui``-prefixed form is rejected with HTTP 500 ``DITTO_API_UPDATE_CHILDLOCK_ERROR``.
        """
        if isinstance(device, Device):
            identifier = device.child_lock_identifier
            if not identifier:
                raise ValueError(
                    f"Device {device.serial or device.thing_id!r} has no usable DevEUI "
                    "for childLock; pass an explicit identifier"
                )
        else:
            identifier = device
        return await self.request(
            "PUT",
            self.homer_url(f"devices/{identifier}/childLock"),
            content=encode_scalar_body(bool(enabled)),
            capture_name="child-lock-response",
        )

    async def set_away(self, room_group_id: str, away: bool) -> CommandResult:
        """``PUT /resident-data/api/v1/room-groups/{id}/profile`` — the home's away mode.

        The away profile puts every thermostat of the home into frost
        protection; the schedule profile returns every room of the home to its
        weekly schedule, dropping manual holds.  The backend rolls the change
        out to the thermostats over several minutes, and
        ``RoomGroup.profile_in_sync`` turns true once it has reached them all.
        """
        return await self.request(
            "PUT",
            self.resident_url(f"room-groups/{room_group_id}/profile"),
            json_body={"name": PROFILE_AWAY if away else PROFILE_SCHEDULE},
            capture_name="profile-response",
        )

    async def update_room(self, room_id: str, fields: dict[str, Any]) -> CommandResult:
        """``PATCH /homer/rooms/{roomId}`` — partial room update."""
        return await self.request(
            "PATCH",
            self.homer_url(f"rooms/{room_id}"),
            json_body=fields,
            capture_name="patch-room-response",
        )

    # ------------------------------------------------------------------
    # Protocol probes — explicit, isolated, never called implicitly
    # ------------------------------------------------------------------
    async def probe_child_lock_identifier(
        self,
        device: Device,
        *,
        enabled: bool | None = None,
        candidates: Sequence[tuple[str, str]] | None = None,
    ) -> list[dict[str, Any]]:
        """Try each candidate ``{deviceEUI}`` form and report what happened.

        Isolated on purpose: it is the only place
        that guesses, and it never runs unless called directly.

        ``enabled`` defaults to the device's *current* ``childLock`` value, so
        a successful probe is a no-op write rather than a state change.
        """
        if enabled is None:
            enabled = bool(device.child_lock)
        attempts = list(candidates or device.child_lock_identifier_candidates())
        report: list[dict[str, Any]] = []
        for label, value in attempts:
            entry: dict[str, Any] = {"label": label, "identifier": value}
            try:
                result = await self.set_child_lock(value, enabled)
                entry.update(status=result.status_code, body=result.body, accepted=result.ok)
            except ApiError as err:
                entry.update(status=err.status_code, body=err.body, accepted=False)
            report.append(entry)
            _LOGGER.debug("child-lock probe %s (%s) -> %s", label, value, entry["status"])
            if entry["accepted"]:
                break
        return report

    async def poll_room(self, room_id: str) -> Room | None:
        """Re-read one room via ``v2/rooms`` (there is no single-room GET)."""
        for room in await self.get_rooms():
            if room.id == room_id:
                return room
        return None

    async def poll_devices_for_room(self, room_id: str) -> list[Device]:
        return [d for d in await self.get_devices() if d.room_id == room_id]
