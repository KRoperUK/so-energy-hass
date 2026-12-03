"""The So Energy integration.

Read-only: exposes tariff rates, the account balance and the Direct Debit from
the So Energy customer API via the ``so-energy`` client library.
"""

from __future__ import annotations

import contextlib

import aiohttp
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.util.hass_dict import HassKey
from so_energy import SoEnergyClient, SoEnergyError

from .const import CONF_AUTH_FAILED, DOMAIN, PLATFORMS
from .coordinator import SoEnergyConfigEntry, SoEnergyCoordinator

_SESSION: HassKey[aiohttp.ClientSession] = HassKey(f"{DOMAIN}_session")


def get_session(hass: HomeAssistant) -> aiohttp.ClientSession:
    """The integration's own session, with no cookie jar. Home Assistant closes it on stop.

    The library sends each login's refresh cookie explicitly, so a jar would only
    leave cookies in a session that other code (or another login) shares.
    """
    if (session := hass.data.get(_SESSION)) is None:
        session = hass.data[_SESSION] = async_create_clientsession(hass, cookie_jar=aiohttp.DummyCookieJar())
    return session


async def async_setup_entry(hass: HomeAssistant, entry: SoEnergyConfigEntry) -> bool:
    """Set up So Energy from a config entry."""
    if entry.data.get(CONF_AUTH_FAILED):
        # Don't spend another failed login on credentials already known to be wrong.
        raise ConfigEntryAuthFailed(translation_domain=DOMAIN, translation_key="auth_previously_rejected")

    client = SoEnergyClient(entry.data[CONF_EMAIL], entry.data[CONF_PASSWORD], session=get_session(hass))
    coordinator = SoEnergyCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SoEnergyConfigEntry) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        # Best effort: the session expires on its own.
        with contextlib.suppress(SoEnergyError, TimeoutError):
            await entry.runtime_data.client.logout()
    return unloaded
