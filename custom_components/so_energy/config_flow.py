"""Config flow for the So Energy integration."""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType
from so_energy import AccountLockedError, AuthError, SoEnergyClient, SoEnergyError

from . import get_session
from .const import CONF_ACCOUNT_ID, CONF_AUTH_FAILED, DOMAIN, NAME

_LOGGER = logging.getLogger(__name__)

_EMAIL_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username"))
_PASSWORD_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password"))


def _schema(suggested: Mapping[str, Any] | None) -> Any:
    """Form schema, pre-filled with the ``suggested`` email (never the password).

    Typed ``Any`` on purpose: HA 2026.9+ swaps voluptuous for probatio (aliased as
    ``voluptuous`` at runtime), so the stubs disagree with ``async_show_form``'s
    signature, while HA 2026.8 (our floor) still ships real voluptuous.
    """
    email = (suggested or {}).get(CONF_EMAIL)
    return vol.Schema(
        {
            vol.Required(CONF_EMAIL, description={"suggested_value": email}): _EMAIL_SELECTOR,
            vol.Required(CONF_PASSWORD): _PASSWORD_SELECTOR,
        }
    )


class _FormError(Exception):
    """Validation failed in a way the form can explain."""

    def __init__(self, field: str, error: str) -> None:
        super().__init__(error)
        self.errors = {field: error}


class SoEnergyConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle setup, reauthentication and reconfiguration for a So Energy login."""

    VERSION = 1

    async def _validate(self, email: str, password: str) -> list[int]:
        """Log in once and return the login's account IDs. Nothing here is retried."""
        client = SoEnergyClient(email, password, session=get_session(self.hass))
        try:
            await client.login()
        except AccountLockedError as err:
            raise _FormError("base", "account_locked") from err
        except AuthError as err:
            raise _FormError("base", "invalid_auth") from err
        try:
            customer = await client.customer()
        finally:
            with contextlib.suppress(SoEnergyError, TimeoutError):
                await client.logout()
        account_id = customer.default_account_id
        if account_id is None:
            raise _FormError("base", "no_account")
        # The default account first; it's the one a new entry uses.
        return [account_id, *(a for a in customer.account_ids if a != account_id)]

    async def _try_validate(self, email: str, password: str) -> tuple[list[int] | None, dict[str, str]]:
        """Run validation and map failures onto form errors."""
        try:
            return await self._validate(email, password), {}
        except _FormError as err:
            return None, err.errors
        except SoEnergyError, TimeoutError:
            return None, {"base": "cannot_connect"}
        except Exception:  # noqa: BLE001 - a flow must never show a traceback
            _LOGGER.exception("Unexpected error validating So Energy credentials")
            return None, {"base": "unknown"}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Collect the email and password."""
        errors: dict[str, str] = {}
        if user_input is not None:
            email = user_input[CONF_EMAIL].strip()
            password = user_input[CONF_PASSWORD]
            account_ids, errors = await self._try_validate(email, password)
            if account_ids is not None:
                await self.async_set_unique_id(str(account_ids[0]))
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=NAME,
                    data={CONF_EMAIL: email, CONF_PASSWORD: password, CONF_ACCOUNT_ID: account_ids[0]},
                )

        return self.async_show_form(step_id="user", data_schema=_schema(user_input), errors=errors)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Start reauthentication after the login was rejected."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Collect the current password after the stored one was rejected."""
        return await self._async_step_credentials("reauth_confirm", self._get_reauth_entry(), user_input)

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Change the email or password without removing the account."""
        return await self._async_step_credentials("reconfigure", self._get_reconfigure_entry(), user_input)

    async def _async_step_credentials(
        self, step_id: str, entry: ConfigEntry, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        """Collect credentials for the existing account; they must still reach that account."""
        errors: dict[str, str] = {}
        if user_input is not None:
            email = user_input[CONF_EMAIL].strip()
            password = user_input[CONF_PASSWORD]
            account_ids, errors = await self._try_validate(email, password)
            if account_ids is not None:
                if entry.data[CONF_ACCOUNT_ID] not in account_ids:
                    errors = {"base": "wrong_account"}
                else:
                    data = {k: v for k, v in entry.data.items() if k != CONF_AUTH_FAILED}
                    data.update({CONF_EMAIL: email, CONF_PASSWORD: password})
                    return self.async_update_reload_and_abort(entry, data=data)

        return self.async_show_form(
            step_id=step_id,
            data_schema=_schema(user_input or {CONF_EMAIL: entry.data[CONF_EMAIL]}),
            errors=errors,
        )
