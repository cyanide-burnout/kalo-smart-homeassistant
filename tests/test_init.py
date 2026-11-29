"""Setup, unload and reauthentication of the config entry."""

from __future__ import annotations

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.kalo_smart.const import DOMAIN

from . import payloads
from .conftest import MockKaloApi


async def test_setup_and_unload(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The entry loads, creates entities and unloads cleanly."""
    assert init_integration.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(init_integration.entry_id)
    await hass.async_block_till_done()
    assert init_integration.state is ConfigEntryState.NOT_LOADED


async def test_setup_creates_a_device_per_room_and_thermostat(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Four rooms and four thermostats become eight registry devices."""
    registry = dr.async_get(hass)
    devices = dr.async_entries_for_config_entry(registry, init_integration.entry_id)
    rooms = [d for d in devices if any(i[1].startswith("room_") for i in d.identifiers)]
    thermostats = [
        d for d in devices if any(i[1].startswith("device_") for i in d.identifiers)
    ]
    assert len(rooms) == 4
    assert len(thermostats) == 4


@pytest.mark.parametrize(
    ("cognito_error", "expected_state"),
    [
        ("NotAuthorizedException", ConfigEntryState.SETUP_ERROR),
        ("InternalErrorException", ConfigEntryState.SETUP_RETRY),
    ],
)
async def test_setup_auth_outcomes(
    hass: HomeAssistant,
    mock_api: MockKaloApi,
    config_entry: MockConfigEntry,
    cognito_error: str,
    expected_state: ConfigEntryState,
) -> None:
    """Bad credentials trigger reauth; an unhealthy Cognito only retries."""
    mock_api.auth_error = cognito_error
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is expected_state
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert bool(flows) is (expected_state is ConfigEntryState.SETUP_ERROR)

async def test_setup_without_network_is_retried(
    hass: HomeAssistant, mock_api: MockKaloApi, config_entry: MockConfigEntry
) -> None:
    """A network failure on the way to Cognito retries the setup and asks for no reauth."""
    mock_api.cognito_unreachable = True
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_usage_type_labels_are_translated_not_title_cased(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The localised label wins over the raw-usage-type fallback.

    The two are deliberately distinguishable: the translation says
    "Living room" and title-casing ``LIVING_ROOM`` would say "Living Room", so
    a broken lookup cannot hide behind a plausible-looking name.
    """
    names = {
        room.id: room.name for room in init_integration.runtime_data.data.rooms.values()
    }
    assert names[payloads.LIVING_ROOM_ID] == "Living room"
    assert names[payloads.CORRIDOR_ID] == "Corridor"


async def test_unknown_usage_type_falls_back_to_title_case(
    hass: HomeAssistant, mock_api: MockKaloApi, config_entry: MockConfigEntry
) -> None:
    """A usage type with no label still beats showing a UUID."""
    mock_api.room(payloads.CORRIDOR_ID)["usageType"] = "WINTER_GARDEN"
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    corridor = config_entry.runtime_data.data.room(payloads.CORRIDOR_ID)
    assert corridor.name == "Winter Garden"
