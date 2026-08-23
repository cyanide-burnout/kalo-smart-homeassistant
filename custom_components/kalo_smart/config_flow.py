"""Config and options flow for KALO Smart.

UI only — there is no YAML configuration (task §4).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    ApiError,
    AuthenticationError,
    ChallengeRequired,
    KaloClient,
    KaloError,
)
from .connection import create_client
from .const import (
    COGNITO_AUTH_FAILURE_CODES,
    CONF_UPDATE_MODE,
    DEFAULT_UPDATE_MODE,
    DOMAIN,
    LEGACY_CONF_UPDATE_INTERVAL,
    MODE_ON_DEMAND,
    UPDATE_MODE_OPTIONS,
    resolve_update_interval,
)
from .coordinator import KaloConfigEntry

_LOGGER = logging.getLogger(__name__)

STEP_USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_EMAIL): TextSelector(
            TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username")
        ),
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(
                type=TextSelectorType.PASSWORD, autocomplete="current-password"
            )
        ),
    }
)

STEP_REAUTH_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(
                type=TextSelectorType.PASSWORD, autocomplete="current-password"
            )
        ),
    }
)


class KaloConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the KALO Smart config flow."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Collect credentials and verify them against Cognito."""
        errors: dict[str, str] = {}
        if user_input is not None:
            email = user_input[CONF_EMAIL].strip()
            await self.async_set_unique_id(email.lower())
            self._abort_if_unique_id_configured()

            errors = await self._async_validate(email, user_input[CONF_PASSWORD])
            if not errors:
                return self.async_create_entry(
                    title=email,
                    data={CONF_EMAIL: email, CONF_PASSWORD: user_input[CONF_PASSWORD]},
                )

        return self.async_show_form(
            step_id="user", data_schema=STEP_USER_SCHEMA, errors=errors
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start reauthentication after the stored credentials stopped working."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the password again and verify it."""
        entry = self._get_reauth_entry()
        email = entry.data[CONF_EMAIL]
        errors: dict[str, str] = {}

        if user_input is not None:
            errors = await self._async_validate(email, user_input[CONF_PASSWORD])
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_PASSWORD: user_input[CONF_PASSWORD]}
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=STEP_REAUTH_SCHEMA,
            description_placeholders={CONF_EMAIL: email},
            errors=errors,
        )

    async def _async_validate(  # noqa: PLR0911 - one branch per failure mode
        self, email: str, password: str
    ) -> dict[str, str]:
        """Log in and confirm the account actually has a KALO home.

        Returns the ``errors`` mapping for the form — empty means success.
        Nothing about the credentials or the resulting tokens is logged.
        """
        client: KaloClient = create_client(self.hass, email, password)
        try:
            await client.async_login()
            groups = await client.get_room_groups()
        except ChallengeRequired as err:
            _LOGGER.debug(
                "Cognito requires an unsupported challenge: %s", err.challenge_name
            )
            return {"base": "unsupported_challenge"}
        except AuthenticationError as err:
            if err.code in COGNITO_AUTH_FAILURE_CODES:
                return {"base": "invalid_auth"}
            _LOGGER.debug("Cognito unavailable during setup (%s)", err.code)
            return {"base": "cannot_connect"}
        except ApiError as err:
            if err.status_code in (401, 403):
                return {"base": "invalid_auth"}
            _LOGGER.debug("KALO API error during setup: HTTP %s", err.status_code)
            return {"base": "cannot_connect"}
        except KaloError as err:
            _LOGGER.debug("KALO client error during setup: %s", err)
            return {"base": "cannot_connect"}
        except Exception:
            _LOGGER.exception("Unexpected error validating KALO Smart credentials")
            return {"base": "unknown"}
        finally:
            await client.aclose()

        if not groups:
            return {"base": "no_room_groups"}
        return {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: KaloConfigEntry) -> KaloOptionsFlow:
        """Return the options flow."""
        return KaloOptionsFlow()


class KaloOptionsFlow(OptionsFlowWithReload):
    """Let the user choose how cloud state is kept fresh.

    Reloading the entry (which ``OptionsFlowWithReload`` does for us) is what
    applies the new mode: the coordinator is rebuilt with the new interval, or
    with none at all for on-demand.
    """

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show and store the update mode."""
        if user_input is not None:
            # Stored as the stable internal value, never a translated label.
            return self.async_create_entry(
                data={CONF_UPDATE_MODE: user_input[CONF_UPDATE_MODE]}
            )

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_UPDATE_MODE, default=self._current_mode()
                ): SelectSelector(
                    SelectSelectorConfig(
                        # Offering only these values is also how the five-minute
                        # floor on periodic polling is enforced.
                        options=list(UPDATE_MODE_OPTIONS),
                        mode=SelectSelectorMode.DROPDOWN,
                        translation_key="update_mode",
                    )
                )
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)

    def _current_mode(self) -> str:
        """Pre-select the entry's mode, translating a pre-0.2.0 option."""
        options = self.config_entry.options
        if (mode := options.get(CONF_UPDATE_MODE)) in UPDATE_MODE_OPTIONS:
            return mode
        if LEGACY_CONF_UPDATE_INTERVAL in options:
            interval = resolve_update_interval(options)
            return MODE_ON_DEMAND if interval is None else str(interval)
        return DEFAULT_UPDATE_MODE
