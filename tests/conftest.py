"""Test harness for the KALO Smart integration.

The tests run against the *real* client — the vendored one the integration
ships — over an ``httpx.MockTransport``.  Nothing between the entity and the
wire is stubbed out, so URL building, the bare-scalar bodies, the Cognito SRP
handshake, token refresh and the error envelopes are all exercised for real.
"""

from __future__ import annotations

import base64
import json
import time
from collections.abc import Generator
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.kalo_smart.const import CONF_UPDATE_MODE, DOMAIN

from . import payloads

pytest_plugins = "pytest_homeassistant_custom_component"

EMAIL = "resident@example.com"
PASSWORD = "hunter2"

# The pool really does issue ~299 s access tokens, not Cognito's 60 min default.
ACCESS_TOKEN_LIFETIME = 299


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Make ``custom_components/kalo_smart`` loadable in every test."""
    return


def _fake_jwt(lifetime: int = ACCESS_TOKEN_LIFETIME) -> str:
    """A signature-less JWT whose ``exp`` the client can read."""

    def part(payload: dict[str, Any]) -> str:
        raw = json.dumps(payload).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    header = part({"alg": "RS256", "kid": "test"})
    body = part(
        {
            "sub": "11111111-2222-3333-4444-555555555555",
            "token_use": "access",
            "exp": int(time.time()) + lifetime,
        }
    )
    return f"{header}.{body}.signature"


class MockKaloApi:
    """A stand-in for api.beyonnex.io plus its Cognito user pool."""

    def __init__(self) -> None:
        """Start from the validated account's state."""
        self.groups = payloads.room_groups()
        self.rooms = payloads.rooms()
        self.devices = payloads.devices()
        self.room_names: dict[str, str] = {}

        # Every REST call, as (method, path).
        self.calls: list[tuple[str, str]] = []
        # Every write, as (method, path, decoded body).
        self.writes: list[tuple[str, str, Any]] = []
        self.cognito_calls: list[str] = []

        # Failure injection.
        self.auth_error: str | None = None
        self.cognito_unreachable = False
        self._queued: list[dict[str, Any]] = []
        self.access_token_lifetime = ACCESS_TOKEN_LIFETIME

    # -- helpers used by tests -----------------------------------------
    def fail_next(
        self,
        status: int,
        *,
        count: int = 1,
        retry_after: str | None = None,
        path_contains: str | None = None,
        body: Any = None,
    ) -> None:
        """Queue ``count`` failed responses for the next matching request(s)."""
        for _ in range(count):
            self._queued.append(
                {
                    "status": status,
                    "retry_after": retry_after,
                    "path": path_contains,
                    "body": body,
                }
            )

    def paths(self, method: str | None = None) -> list[str]:
        """Paths seen so far, optionally filtered by HTTP method."""
        return [
            path
            for call_method, path in self.calls
            if method is None or call_method == method
        ]

    def count(self, path_fragment: str) -> int:
        """How many requests touched a path containing ``path_fragment``."""
        return sum(1 for path in self.paths() if path_fragment in path)

    def reset_calls(self) -> None:
        """Forget the request log (not the state)."""
        self.calls.clear()
        self.writes.clear()
        self.cognito_calls.clear()

    def room(self, room_id: str) -> dict[str, Any]:
        """The mutable server-side room record."""
        return next(room for room in self.rooms if room["id"] == room_id)

    def device(self, serial: str) -> dict[str, Any]:
        """The mutable server-side device record."""
        return next(device for device in self.devices if device["serial"] == serial)

    # -- transport ------------------------------------------------------
    def handler(self, request: httpx.Request) -> httpx.Response:
        """Route one request to Cognito or to the REST API."""
        if "cognito-idp" in request.url.host:
            if self.cognito_unreachable:
                raise httpx.ConnectError("Cognito is unreachable", request=request)
            return self._cognito(request)
        return self._rest(request)

    def _cognito(self, request: httpx.Request) -> httpx.Response:
        target = request.headers["X-Amz-Target"].rsplit(".", 1)[-1]
        body = json.loads(request.content)
        flow = body.get("AuthFlow")
        self.cognito_calls.append(f"{target}:{flow}" if flow else target)

        if self.auth_error:
            return httpx.Response(
                400,
                json={
                    "__type": f"com.amazonaws.cognitoidp#{self.auth_error}",
                    "message": "Incorrect username or password.",
                },
            )

        if target == "InitiateAuth" and flow == "USER_SRP_AUTH":
            return httpx.Response(
                200,
                json={
                    "ChallengeName": "PASSWORD_VERIFIER",
                    "ChallengeParameters": {
                        "USERNAME": "11111111-2222-3333-4444-555555555555",
                        "USER_ID_FOR_SRP": "11111111-2222-3333-4444-555555555555",
                        "SALT": "a1b2c3d4e5f60718",
                        "SRP_B": "b" * 768,
                        "SECRET_BLOCK": base64.b64encode(b"secret-block").decode(),
                    },
                },
            )
        if target == "InitiateAuth" and flow == "REFRESH_TOKEN_AUTH":
            # Cognito does not reissue a refresh token on this flow.
            return httpx.Response(
                200, json={"AuthenticationResult": self._tokens(with_refresh=False)}
            )
        if target == "RespondToAuthChallenge":
            return httpx.Response(
                200, json={"AuthenticationResult": self._tokens(with_refresh=True)}
            )
        return httpx.Response(400, json={"__type": "InvalidParameterException"})

    def _tokens(self, *, with_refresh: bool) -> dict[str, Any]:
        result = {
            "AccessToken": _fake_jwt(self.access_token_lifetime),
            "IdToken": _fake_jwt(self.access_token_lifetime),
            "TokenType": "Bearer",
            "ExpiresIn": self.access_token_lifetime,
        }
        if with_refresh:
            result["RefreshToken"] = "refresh-token-value"
        return result

    def _rest(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        self.calls.append((method, path))

        if (queued := self._match_queued(path)) is not None:
            headers = {}
            if queued["retry_after"]:
                headers["Retry-After"] = queued["retry_after"]
            return httpx.Response(
                queued["status"],
                headers=headers,
                json=queued["body"]
                if queued["body"] is not None
                else {
                    "type": "TEST_ERROR",
                    "title": "Injected failure",
                    "status": queued["status"],
                    "detail": "Injected failure",
                    "errorCode": "HB_999",
                    "errorKey": "TEST_ERROR",
                },
            )

        body: Any = None
        if request.content:
            body = json.loads(request.content)
        if method != "GET":
            self.writes.append((method, path, body))

        if method == "GET":
            return self._get(path)
        return self._write(method, path, body)

    def _match_queued(self, path: str) -> dict[str, Any] | None:
        for index, queued in enumerate(self._queued):
            if queued["path"] is None or queued["path"] in path:
                return self._queued.pop(index)
        return None

    def _get(self, path: str) -> httpx.Response:
        if path.endswith("/homer/v2/rooms"):
            return httpx.Response(200, json=self.rooms)
        if path.endswith("/homer/v2/devices"):
            return httpx.Response(200, json=self.devices)
        if path.endswith("/resident-data/api/v1/room-groups"):
            return httpx.Response(200, json=self.groups)
        if path.endswith("/room-names"):
            return httpx.Response(200, json=self.room_names)
        return httpx.Response(404, json={"errorKey": "NOT_FOUND"})

    def _write(self, method: str, path: str, body: Any) -> httpx.Response:
        parts = path.strip("/").split("/")

        if method == "PUT" and parts[-1] == "temperature":
            room = self.room(parts[-2])
            room["maximumTargetTemperature"] = body
            # The documented side effect: a manual setpoint pauses the schedule.
            room["isScheduleActive"] = False
            room["isTurnedOff"] = False
            # HTTP 200 with a bare integer, not a list of ids.
            return httpx.Response(
                200, content="1", headers={"Content-Type": "application/json"}
            )

        if method == "PUT" and parts[-1] == "operational-mode":
            room = self.room(parts[-2])
            if body.get("mode") == "OFF":
                room["isTurnedOff"] = True
            return httpx.Response(204)

        if method == "POST" and parts[-1] == "state" and parts[-3] == "schedulers":
            self.room(parts[-2])["isScheduleActive"] = bool(body)
            return httpx.Response(204)

        if method == "PUT" and parts[-1] == "profile" and parts[-3] == "room-groups":
            for group in self.groups:
                if group["id"] == parts[-2]:
                    # The rollout to the thermostats takes minutes, so a fresh
                    # profile is never in sync yet.
                    group["profile"] = {"name": body["name"], "isInSync": False}
                    return httpx.Response(204)
            return httpx.Response(404, json={"errorKey": "NOT_FOUND"})

        if method == "PUT" and parts[-1] == "openWindowDetection":
            self.room(parts[-2])["isWindowOpenDetectionEnabled"] = bool(body)
            return httpx.Response(204)

        if method == "PUT" and parts[-1] == "childLock":
            identifier = parts[-2]
            # The backend rejects the eui-prefixed form with a 500, so keep
            # that behaviour: it is the only guard against the derivation
            # regressing back to the prefixed form.
            if not identifier.startswith("eui"):
                for device in self.devices:
                    if device["thingId"].endswith(f"eui{identifier}"):
                        device["childLock"] = bool(body)
                        return httpx.Response(204)
            return httpx.Response(
                500,
                json={
                    "type": "DITTO_API_UPDATE_CHILDLOCK_ERROR",
                    "title": "Error updating childlock configuration",
                    "status": "INTERNAL_SERVER_ERROR",
                    "detail": "Error updating childlock configuration",
                    "errorCode": "HB_106",
                    "errorKey": "DITTO_API_UPDATE_CHILDLOCK_ERROR",
                },
            )

        return httpx.Response(404, json={"errorKey": "NOT_FOUND"})


@pytest.fixture(name="mock_api")
def mock_api_fixture() -> Generator[MockKaloApi]:
    """Serve the KALO cloud from memory for the whole test."""
    api = MockKaloApi()
    client = httpx.AsyncClient(transport=httpx.MockTransport(api.handler))
    with patch(
        "custom_components.kalo_smart.connection.get_async_client",
        return_value=client,
    ):
        yield api


@pytest.fixture(name="config_entry")
def config_entry_fixture() -> MockConfigEntry:
    """A configured KALO Smart entry with default options."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=EMAIL,
        unique_id=EMAIL,
        data={CONF_EMAIL: EMAIL, CONF_PASSWORD: PASSWORD},
    )


async def setup_with_mode(
    hass: HomeAssistant, entry: MockConfigEntry, mode: str | None
) -> MockConfigEntry:
    """Set the entry up with an explicit update mode (``None`` = default)."""
    entry.add_to_hass(hass)
    if mode is not None:
        hass.config_entries.async_update_entry(entry, options={CONF_UPDATE_MODE: mode})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.fixture(name="init_integration")
async def init_integration_fixture(
    hass: HomeAssistant, mock_api: MockKaloApi, config_entry: MockConfigEntry
) -> MockConfigEntry:
    """Set up the integration and return its entry."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry
