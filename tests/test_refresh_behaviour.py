"""How writes and refreshes interact (task §8, §9, §35).

The point of these tests is what the integration *does not* do: it must not
turn a write into a standing fast-poll loop against someone else's cloud.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
)
from homeassistant.components.climate import (
    SERVICE_SET_TEMPERATURE,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import ATTR_ENTITY_ID, ATTR_TEMPERATURE, SERVICE_TURN_ON
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.kalo_smart.const import MODE_ON_DEMAND

from .conftest import MockKaloApi, setup_with_mode

ROOMS_PATH = "/homer/v2/rooms"
LIVING_ROOM = "climate.living_room"


async def _advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float
) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def _write(hass: HomeAssistant, temperature: float = 21.0) -> None:
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: LIVING_ROOM, ATTR_TEMPERATURE: temperature},
        blocking=True,
    )
    await hass.async_block_till_done()


@pytest.mark.parametrize("mode", [MODE_ON_DEMAND, "300", "900", "1800", "3600"])
async def test_write_refreshes_immediately_in_every_mode(
    hass: HomeAssistant,
    mock_api: MockKaloApi,
    config_entry: MockConfigEntry,
    mode: str,
) -> None:
    """A write never waits for the next background poll — in any mode.

    That includes on-demand, where there is no next background poll at all.
    """
    await setup_with_mode(hass, config_entry, mode)
    mock_api.reset_calls()

    await _write(hass)

    assert mock_api.count(ROOMS_PATH) == 1


async def test_on_demand_mode_goes_quiet_again_after_a_write(
    hass: HomeAssistant,
    mock_api: MockKaloApi,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A write buys one refresh plus one follow-up, then silence.

    This is the case a permanent fast-poll loop would be most visible in: with
    no periodic cycle to hide behind, any traffic after the follow-up is
    traffic the integration invented.
    """
    await setup_with_mode(hass, config_entry, MODE_ON_DEMAND)
    mock_api.reset_calls()

    await _write(hass)
    assert mock_api.count(ROOMS_PATH) == 1

    mock_api.reset_calls()
    await _advance(hass, freezer, 60)
    assert mock_api.count(ROOMS_PATH) == 1

    mock_api.reset_calls()
    # An hour of clock time, walked a minute at a time.
    for _ in range(60):
        await _advance(hass, freezer, 60)
    assert mock_api.calls == []


async def test_write_schedules_exactly_one_convergence_refresh(
    hass: HomeAssistant,
    mock_api: MockKaloApi,
    init_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """One extra refresh a minute later, then back to the normal cadence."""
    await _write(hass)
    mock_api.reset_calls()

    await _advance(hass, freezer, 60)
    assert mock_api.count(ROOMS_PATH) == 1

    mock_api.reset_calls()
    # Four more minutes: the 60-second follow-up must not repeat.
    for _ in range(8):
        await _advance(hass, freezer, 30)
    assert mock_api.count(ROOMS_PATH) <= 1


async def test_repeated_writes_do_not_stack_timers(
    hass: HomeAssistant,
    mock_api: MockKaloApi,
    init_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Three writes leave one pending follow-up, not three."""
    for temperature in (20.0, 20.5, 21.0):
        await _write(hass, temperature)
    mock_api.reset_calls()

    await _advance(hass, freezer, 60)
    assert mock_api.count(ROOMS_PATH) == 1


async def test_switch_writes_refresh_too(
    hass: HomeAssistant, mock_api: MockKaloApi, init_integration: MockConfigEntry
) -> None:
    """Every state-changing operation refreshes, not just the climate ones."""
    mock_api.reset_calls()
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: "switch.living_room_schedule"},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert mock_api.count(ROOMS_PATH) == 1


async def test_unload_cancels_the_pending_refresh(
    hass: HomeAssistant,
    mock_api: MockKaloApi,
    init_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Nothing keeps polling after the entry is unloaded."""
    await _write(hass)
    assert await hass.config_entries.async_unload(init_integration.entry_id)
    await hass.async_block_till_done()
    mock_api.reset_calls()

    await _advance(hass, freezer, 120)
    assert mock_api.calls == []
