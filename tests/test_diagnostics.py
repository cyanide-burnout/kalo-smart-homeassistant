"""Diagnostics must be useful and must not leak anything (task §28)."""

from __future__ import annotations

import json

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.kalo_smart.const import MODE_ON_DEMAND
from custom_components.kalo_smart.diagnostics import (
    async_get_config_entry_diagnostics,
)

from . import payloads
from .conftest import EMAIL, PASSWORD, setup_with_mode


async def test_diagnostics_content(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The report describes the account's shape and the protocol's fields."""
    result = await async_get_config_entry_diagnostics(hass, init_integration)

    assert result["integration"]["official"] is False
    assert result["options"]["update_mode"] == "1800"
    assert result["coordinator"]["update_interval_seconds"] == 1800
    assert result["counts"] == {
        "room_groups": 1,
        "rooms": 4,
        "devices": 4,
        "rooms_without_devices": 1,
    }
    assert result["usage_types"] == [
        "BATHROOM",
        "BEDROOM",
        "CORRIDOR",
        "LIVING_ROOM",
    ]
    assert result["device_types"] == ["SMART_RADIATOR_THERMOSTAT"]
    assert "maximumTargetTemperature" in result["api_field_names"]["room"]
    assert "childLock" in result["api_field_names"]["device"]
    # Token lifetime is diagnostic gold on this API; the token itself is not.
    assert result["auth"]["has_refresh_token"] is True
    # ~299 s, measured from receipt — the finding that drove the refresh design.
    assert 290 < result["auth"]["access_token_lifetime"] <= 299


async def test_diagnostics_redacts_everything_sensitive(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """No credential, token or backend identifier survives the report."""
    result = await async_get_config_entry_diagnostics(hass, init_integration)
    dumped = json.dumps(result)

    for secret in (
        EMAIL,
        PASSWORD,
        "refresh-token-value",
        payloads.GROUP_ID,
        payloads.LIVING_ROOM_ID,
        payloads.LIVING_ROOM_SERIAL,
        "eui0011223344556601",
        "Bearer",
        "eyJ",
    ):
        assert secret not in dumped

    assert result["rooms"][0]["id"] == "**REDACTED**"
    assert result["devices"][0]["serial"] == "**REDACTED**"
    # The protocol shape survives redaction, which is the whole point.
    assert result["rooms"][0]["usageType"] == "LIVING_ROOM"
    assert result["rooms"][0]["maximumTargetTemperature"] == 20.5


async def test_diagnostics_reports_on_demand_mode(
    hass: HomeAssistant, mock_api, config_entry: MockConfigEntry
) -> None:
    """On-demand shows up as a null interval, not as a missing field."""
    await setup_with_mode(hass, config_entry, MODE_ON_DEMAND)
    result = await async_get_config_entry_diagnostics(hass, config_entry)

    assert result["options"]["update_mode"] == MODE_ON_DEMAND
    assert result["coordinator"]["update_interval_seconds"] is None
