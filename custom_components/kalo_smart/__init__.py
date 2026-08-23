"""The KALO Smart integration.

Unofficial.  Talks to the undocumented KALO / beyonnex "Homer" tenant cloud
API; see ``README.md``.
"""

from __future__ import annotations

import logging

from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady

from .api import AuthenticationError, ChallengeRequired, KaloError
from .connection import create_client
from .const import COGNITO_AUTH_FAILURE_CODES, DOMAIN, resolve_update_interval
from .coordinator import KaloConfigEntry, KaloDataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.CLIMATE,
    Platform.SENSOR,
    Platform.SWITCH,
]


async def async_setup_entry(hass: HomeAssistant, entry: KaloConfigEntry) -> bool:
    """Set up KALO Smart from a config entry."""
    client = create_client(hass, entry.data[CONF_EMAIL], entry.data[CONF_PASSWORD])

    try:
        await client.async_login()
    except ChallengeRequired as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="challenge_required",
            translation_placeholders={"challenge": err.challenge_name},
        ) from err
    except AuthenticationError as err:
        if err.code in COGNITO_AUTH_FAILURE_CODES:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        raise ConfigEntryNotReady(
            f"Cognito authentication is unavailable: {err.code or 'unknown error'}"
        ) from err
    except KaloError as err:
        raise ConfigEntryNotReady(f"Cannot reach the KALO cloud: {err}") from err

    coordinator = KaloDataUpdateCoordinator(
        hass,
        entry,
        client,
        update_interval=resolve_update_interval(entry.options),
    )
    await coordinator.async_load_usage_type_labels()
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    # The options flow reloads the entry itself (OptionsFlowWithReload), so no
    # update listener is registered here.
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: KaloConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        coordinator = entry.runtime_data
        coordinator.async_shutdown_convergence()
        await coordinator.client.aclose()
    return unload_ok
