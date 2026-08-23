"""Config, reauth and options flows (task §35)."""

from __future__ import annotations

import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.kalo_smart.const import (
    CONF_UPDATE_MODE,
    DEFAULT_UPDATE_MODE,
    DOMAIN,
    LEGACY_CONF_UPDATE_INTERVAL,
    MIN_PERIODIC_INTERVAL,
    MODE_ON_DEMAND,
    UPDATE_MODE_OPTIONS,
)

from .conftest import EMAIL, PASSWORD, MockKaloApi


async def _start(hass: HomeAssistant) -> str:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    return result["flow_id"]


async def test_user_flow_success(hass: HomeAssistant, mock_api: MockKaloApi) -> None:
    """Valid credentials create an entry and never store extra state."""
    flow_id = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_EMAIL: EMAIL, CONF_PASSWORD: PASSWORD}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == EMAIL
    assert result["data"] == {CONF_EMAIL: EMAIL, CONF_PASSWORD: PASSWORD}
    assert result["result"].unique_id == EMAIL
    # The flow proves the account has a home before creating the entry.
    assert mock_api.count("room-groups") >= 1


async def test_user_flow_invalid_auth_then_recovers(
    hass: HomeAssistant, mock_api: MockKaloApi
) -> None:
    """A rejected password shows an error and the form stays usable."""
    mock_api.auth_error = "NotAuthorizedException"
    flow_id = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_EMAIL: EMAIL, CONF_PASSWORD: "wrong"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}

    mock_api.auth_error = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_EMAIL: EMAIL, CONF_PASSWORD: PASSWORD}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("cognito_error", "expected"),
    [
        ("UserNotFoundException", "invalid_auth"),
        ("PasswordResetRequiredException", "invalid_auth"),
        # Cognito being unhealthy is not the user's password being wrong.
        ("InternalErrorException", "cannot_connect"),
        ("TooManyRequestsException", "cannot_connect"),
    ],
)
async def test_user_flow_cognito_errors(
    hass: HomeAssistant, mock_api: MockKaloApi, cognito_error: str, expected: str
) -> None:
    """Permanent and transient Cognito failures are told apart."""
    mock_api.auth_error = cognito_error
    flow_id = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_EMAIL: EMAIL, CONF_PASSWORD: PASSWORD}
    )
    assert result["errors"] == {"base": expected}


async def test_user_flow_cannot_connect(
    hass: HomeAssistant, mock_api: MockKaloApi
) -> None:
    """Login works but the REST API is down."""
    mock_api.fail_next(503, count=3, path_contains="room-groups")
    flow_id = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_EMAIL: EMAIL, CONF_PASSWORD: PASSWORD}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_user_flow_account_without_rooms(
    hass: HomeAssistant, mock_api: MockKaloApi
) -> None:
    """An account with no room group is rejected rather than set up empty."""
    mock_api.groups = []
    flow_id = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_EMAIL: EMAIL, CONF_PASSWORD: PASSWORD}
    )
    assert result["errors"] == {"base": "no_room_groups"}


async def test_user_flow_unknown_error(
    hass: HomeAssistant, mock_api: MockKaloApi
) -> None:
    """Anything unexpected surfaces as "unknown" instead of a traceback."""
    flow_id = await _start(hass)
    mock_api.groups = object()  # type: ignore[assignment]
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_EMAIL: EMAIL, CONF_PASSWORD: PASSWORD}
    )
    assert result["errors"] == {"base": "unknown"}


async def test_user_flow_already_configured(
    hass: HomeAssistant, mock_api: MockKaloApi, config_entry: MockConfigEntry
) -> None:
    """The same account cannot be added twice."""
    config_entry.add_to_hass(hass)
    flow_id = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_EMAIL: EMAIL.upper(), CONF_PASSWORD: PASSWORD}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth_updates_the_password(
    hass: HomeAssistant, mock_api: MockKaloApi, init_integration: MockConfigEntry
) -> None:
    """Reauth verifies the new password and rewrites only that field."""
    result = await init_integration.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"

    mock_api.auth_error = "NotAuthorizedException"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "still-wrong"}
    )
    assert result["errors"] == {"base": "invalid_auth"}

    mock_api.auth_error = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "new-password"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert init_integration.data == {
        CONF_EMAIL: EMAIL,
        CONF_PASSWORD: "new-password",
    }


@pytest.mark.parametrize(
    ("mode", "expected_interval"),
    [
        (MODE_ON_DEMAND, None),
        ("300", 300),
        ("900", 900),
        ("1800", 1800),
        ("3600", 3600),
    ],
)
async def test_options_flow_sets_the_update_mode(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mode: str,
    expected_interval: int | None,
) -> None:
    """Picking a mode stores the internal value and reloads the coordinator."""
    result = await hass.config_entries.options.async_init(init_integration.entry_id)
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_UPDATE_MODE: mode}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    # The stored value is the stable internal one, never a translated label.
    assert init_integration.options == {CONF_UPDATE_MODE: mode}

    coordinator = init_integration.runtime_data
    if expected_interval is None:
        assert coordinator.update_interval is None
    else:
        assert coordinator.update_interval.total_seconds() == expected_interval


async def test_options_flow_preselects_the_current_mode(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Reopening the form offers the mode the entry is already using."""
    result = await hass.config_entries.options.async_init(init_integration.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_UPDATE_MODE: "3600"}
    )
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(init_integration.entry_id)
    assert result["data_schema"]({})[CONF_UPDATE_MODE] == "3600"


async def test_pre_0_2_0_entry_keeps_polling_no_faster_than_before(
    hass: HomeAssistant, mock_api: MockKaloApi, config_entry: MockConfigEntry
) -> None:
    """A legacy 60-second entry rounds up to the slowest safe mode, not down."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, options={LEGACY_CONF_UPDATE_INTERVAL: 60}
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert (
        config_entry.runtime_data.update_interval.total_seconds()
        == MIN_PERIODIC_INTERVAL
    )

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["data_schema"]({})[CONF_UPDATE_MODE] == str(MIN_PERIODIC_INTERVAL)


async def test_offered_modes_never_poll_faster_than_five_minutes() -> None:
    """No periodic option below 5 minutes is on offer."""
    periodic = [m for m in UPDATE_MODE_OPTIONS if m != MODE_ON_DEMAND]
    assert min(int(value) for value in periodic) == MIN_PERIODIC_INTERVAL
    assert MODE_ON_DEMAND in UPDATE_MODE_OPTIONS
    assert DEFAULT_UPDATE_MODE == "1800"
