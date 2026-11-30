"""Coordinator behaviour: update modes, one shared cycle, and backoff.

These tests are the ones that keep the integration a good citizen against an
undocumented cloud API, so they assert on the *number of HTTP requests*, not
just on the resulting state.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.kalo_smart.const import (
    CONF_UPDATE_MODE,
    DEFAULT_UPDATE_MODE,
    DOMAIN,
    MODE_ON_DEMAND,
    resolve_update_interval,
)

from . import payloads
from .conftest import MockKaloApi, setup_with_mode

ROOMS_PATH = "/homer/v2/rooms"
DEVICES_PATH = "/homer/v2/devices"
GROUPS_PATH = "/resident-data/api/v1/room-groups"
NAMES_PATH = "/room-names"

# 30 minutes. Long enough that most tests are clearer run in the 5-minute mode.
DEFAULT_INTERVAL = 1800
FAST_MODE = "300"
FAST_INTERVAL = 300


async def _advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float
) -> None:
    """Move time forward and let every due timer run."""
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


# ---------------------------------------------------------------------------
# Update modes
# ---------------------------------------------------------------------------
async def test_default_mode_is_thirty_minutes(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """With no option set, the background cycle is 30 minutes."""
    assert DEFAULT_UPDATE_MODE == "1800"
    assert resolve_update_interval({}) == DEFAULT_INTERVAL
    assert init_integration.runtime_data.update_interval == timedelta(
        seconds=DEFAULT_INTERVAL
    )


@pytest.mark.parametrize("mode", ["300", "900", "1800", "3600"])
async def test_periodic_modes_poll_at_their_interval(
    hass: HomeAssistant,
    mock_api: MockKaloApi,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    mode: str,
) -> None:
    """Each periodic mode refreshes once per interval — no more, no less."""
    await setup_with_mode(hass, config_entry, mode)
    interval = int(mode)
    assert config_entry.runtime_data.update_interval == timedelta(seconds=interval)

    mock_api.reset_calls()
    # Two intervals of clock time, walked in fine steps so that anything
    # firing more often than the interval would show up in the count.
    for _ in range(8):
        await _advance(hass, freezer, interval / 4)

    assert mock_api.count(ROOMS_PATH) == 2
    assert mock_api.count(DEVICES_PATH) == 2


async def test_on_demand_mode_never_polls_in_the_background(
    hass: HomeAssistant,
    mock_api: MockKaloApi,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """On demand only means exactly that: no periodic cycle is scheduled."""
    await setup_with_mode(hass, config_entry, MODE_ON_DEMAND)
    assert config_entry.runtime_data.update_interval is None

    mock_api.reset_calls()
    # Two hours of clock time, walked in five-minute steps.
    for _ in range(24):
        await _advance(hass, freezer, 300)

    assert mock_api.calls == []


async def test_on_demand_mode_still_fetches_at_startup(
    hass: HomeAssistant, mock_api: MockKaloApi, config_entry: MockConfigEntry
) -> None:
    """Startup populates state even though nothing polls afterwards."""
    await setup_with_mode(hass, config_entry, MODE_ON_DEMAND)

    assert config_entry.state is ConfigEntryState.LOADED
    assert mock_api.count(ROOMS_PATH) == 1
    assert mock_api.count(DEVICES_PATH) == 1
    assert hass.states.get("climate.living_room").state == "heat"


async def test_on_demand_mode_refreshes_when_asked(
    hass: HomeAssistant, mock_api: MockKaloApi, config_entry: MockConfigEntry
) -> None:
    """``homeassistant.update_entity`` is the manual way to pull state."""
    assert await async_setup_component(hass, "homeassistant", {})
    await setup_with_mode(hass, config_entry, MODE_ON_DEMAND)
    mock_api.reset_calls()

    await hass.services.async_call(
        "homeassistant",
        "update_entity",
        {"entity_id": "climate.living_room"},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert mock_api.count(ROOMS_PATH) == 1


async def test_changing_the_mode_takes_effect_after_reload(
    hass: HomeAssistant,
    mock_api: MockKaloApi,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Switching from a periodic mode to on-demand stops the traffic."""
    await setup_with_mode(hass, config_entry, FAST_MODE)
    assert config_entry.runtime_data.update_interval == timedelta(seconds=FAST_INTERVAL)

    # Go through the real options flow: completing it is what reloads the
    # entry, so the coordinator is rebuilt rather than re-created by the user.
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_UPDATE_MODE: MODE_ON_DEMAND}
    )
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert config_entry.options == {CONF_UPDATE_MODE: MODE_ON_DEMAND}
    assert config_entry.runtime_data.update_interval is None

    mock_api.reset_calls()
    for _ in range(6):
        await _advance(hass, freezer, 300)
    assert mock_api.calls == []


# ---------------------------------------------------------------------------
# One shared cycle
# ---------------------------------------------------------------------------
async def test_one_cycle_reads_the_whole_account_once(
    hass: HomeAssistant,
    mock_api: MockKaloApi,
    init_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A refresh costs exactly three requests, whatever the entity count.

    Four rooms and four thermostats are refreshed by one ``room-groups``, one
    ``v2/rooms`` and one ``v2/devices`` call — never per room and never per
    entity.  The room groups carry the away profile, so they are read every
    cycle.
    """
    mock_api.reset_calls()
    await _advance(hass, freezer, DEFAULT_INTERVAL)

    assert mock_api.count(GROUPS_PATH) == 1
    assert mock_api.count(ROOMS_PATH) == 1
    assert mock_api.count(DEVICES_PATH) == 1
    # Room names are cached, so they are not re-read every cycle.
    assert mock_api.count(NAMES_PATH) == 0
    assert len(mock_api.calls) == 3


async def test_metadata_is_refreshed_on_its_own_slow_schedule(
    hass: HomeAssistant,
    mock_api: MockKaloApi,
    init_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Room names come back after hours, not every cycle."""
    mock_api.reset_calls()
    await _advance(hass, freezer, DEFAULT_INTERVAL)
    assert mock_api.count(NAMES_PATH) == 0

    await _advance(hass, freezer, 6 * 3600)
    assert mock_api.count(NAMES_PATH) >= 1


async def test_new_room_group_forces_a_metadata_refresh(
    hass: HomeAssistant,
    mock_api: MockKaloApi,
    init_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A room pointing at an unknown group is picked up without waiting."""
    mock_api.room(payloads.BEDROOM_ID)["roomGroupId"] = "a-brand-new-group"
    mock_api.groups.append(
        {"id": "a-brand-new-group", "displayName": "Cabin", "userType": "MAIN_USER"}
    )
    mock_api.reset_calls()

    await _advance(hass, freezer, DEFAULT_INTERVAL)
    assert mock_api.count(GROUPS_PATH) >= 1
    assert len(init_integration.runtime_data.data.groups) == 2


# ---------------------------------------------------------------------------
# Failure handling
# ---------------------------------------------------------------------------
async def test_transient_failure_marks_entities_unavailable_then_recovers(
    hass: HomeAssistant,
    mock_api: MockKaloApi,
    init_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A 503 is an update failure, not a reason to re-authenticate."""
    mock_api.fail_next(503, count=3, path_contains=ROOMS_PATH)
    await _advance(hass, freezer, DEFAULT_INTERVAL)

    assert hass.states.get("climate.living_room").state == STATE_UNAVAILABLE
    assert init_integration.state is ConfigEntryState.LOADED
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)

    # The backoff for a single failure is far shorter than the poll interval,
    # so the normal cycle is what recovers it.
    await _advance(hass, freezer, DEFAULT_INTERVAL)
    assert hass.states.get("climate.living_room").state == "heat"


async def test_rate_limit_honours_retry_after(
    hass: HomeAssistant,
    mock_api: MockKaloApi,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A 429 delays the next attempt by the server's own Retry-After."""
    await setup_with_mode(hass, config_entry, FAST_MODE)
    coordinator = config_entry.runtime_data

    mock_api.fail_next(429, retry_after="600", path_contains=ROOMS_PATH)
    await _advance(hass, freezer, FAST_INTERVAL)
    assert not coordinator.last_update_success

    mock_api.reset_calls()
    # The normal interval would have retried by now; Retry-After outranks it.
    await _advance(hass, freezer, FAST_INTERVAL)
    assert mock_api.count(ROOMS_PATH) == 0

    await _advance(hass, freezer, 300)
    assert mock_api.count(ROOMS_PATH) == 1
    assert coordinator.last_update_success


async def test_repeated_failures_back_off_without_changing_the_interval(
    hass: HomeAssistant,
    mock_api: MockKaloApi,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Backoff grows past the poll interval, but the interval itself stays."""
    await setup_with_mode(hass, config_entry, FAST_MODE)
    coordinator = config_entry.runtime_data

    # The client retries 5xx once itself, so queue generously.
    mock_api.fail_next(502, count=30, path_contains=ROOMS_PATH)
    for _ in range(4):
        await _advance(hass, freezer, FAST_INTERVAL)

    assert coordinator.consecutive_failures >= 3
    # 60 * 2**(n-1) exceeds 300 s from the fourth failure onwards.
    assert coordinator._backoff_seconds() > FAST_INTERVAL
    # The configured cadence is never rewritten by a transient failure.
    assert coordinator.update_interval == timedelta(seconds=FAST_INTERVAL)


async def test_backoff_stays_quiet_while_the_normal_cycle_is_slower(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """One failure does not shorten the wait below the configured interval."""
    coordinator = init_integration.runtime_data
    coordinator._consecutive_failures = 1
    assert coordinator._backoff_seconds() is None


async def test_on_demand_mode_has_nothing_to_back_off(
    hass: HomeAssistant, mock_api: MockKaloApi, config_entry: MockConfigEntry
) -> None:
    """With no schedule there is no next attempt to postpone."""
    await setup_with_mode(hass, config_entry, MODE_ON_DEMAND)
    coordinator = config_entry.runtime_data

    coordinator._consecutive_failures = 5
    assert coordinator._backoff_seconds() is None
    assert coordinator._backoff_seconds(600) is None


async def test_unauthorized_triggers_reauth(
    hass: HomeAssistant,
    mock_api: MockKaloApi,
    init_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A 401 that survives a token refresh means the credentials are gone."""
    mock_api.fail_next(401, count=5, path_contains=ROOMS_PATH)
    await _advance(hass, freezer, DEFAULT_INTERVAL)

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["step_id"] == "reauth_confirm"


async def test_expired_access_token_is_refreshed_not_re_logged_in(
    hass: HomeAssistant,
    mock_api: MockKaloApi,
    init_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The ~5-minute token is renewed with the refresh token."""
    mock_api.reset_calls()
    await _advance(hass, freezer, DEFAULT_INTERVAL)

    assert "InitiateAuth:REFRESH_TOKEN_AUTH" in mock_api.cognito_calls
    assert "RespondToAuthChallenge" not in mock_api.cognito_calls
    assert init_integration.runtime_data.last_update_success


# ---------------------------------------------------------------------------
# Account topology
# ---------------------------------------------------------------------------
async def test_room_without_a_device_is_supported(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The device-less room gets room entities and no thermostat entities."""
    coordinator = init_integration.runtime_data
    corridor = coordinator.data.room(payloads.CORRIDOR_ID)

    assert corridor is not None
    assert corridor.devices == []
    assert hass.states.get("climate.corridor") is not None
    assert hass.states.get("switch.corridor_schedule") is not None
    # No physical device means no child lock.
    assert hass.states.get("switch.corridor_child_lock") is None


async def test_multiple_devices_in_one_room(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Two thermostats share one climate entity and get one child lock each."""
    coordinator = init_integration.runtime_data
    bedroom = coordinator.data.room(payloads.BEDROOM_ID)

    assert bedroom is not None
    assert len(bedroom.thermostats) == 2
    assert hass.states.get("climate.bedroom") is not None
    assert hass.states.get(f"switch.{payloads.BEDROOM_SERIAL_A.lower()}_child_lock")
    assert hass.states.get(f"switch.{payloads.BEDROOM_SERIAL_B.lower()}_child_lock")
