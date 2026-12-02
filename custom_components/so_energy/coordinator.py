"""Data update coordinator for the So Energy integration."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from so_energy import (
    Account,
    AccountLockedError,
    Agreement,
    AuthError,
    NotLoggedInError,
    PaymentScheduleDetails,
    SoEnergyClient,
    SoEnergyError,
)

from .const import CONF_ACCOUNT_ID, CONF_AUTH_FAILED, DOMAIN, SCAN_INTERVAL

_LOGGER = logging.getLogger(__name__)

type SoEnergyConfigEntry = ConfigEntry[SoEnergyCoordinator]

_NEVER = datetime.max.replace(tzinfo=UTC)


@dataclass(frozen=True)
class SoEnergyData:
    """One poll's worth of account data."""

    account: Account
    agreements: list[Agreement]
    payment_schedule: PaymentScheduleDetails

    def agreement(self, fuel_type: str) -> Agreement | None:
        """The fuel's current agreement, else the next one to start.

        Before the supply starts, every agreement reports ``isActive: false``,
        so the upcoming tariff is shown rather than nothing.
        """
        fuel = [a for a in self.agreements if a.fuel_type == fuel_type]
        active = [a for a in fuel if a.is_active]
        if active:
            return active[0]
        upcoming = [a for a in fuel if a.starts_in_future]
        return min(upcoming, key=lambda a: a.start_date or _NEVER) if upcoming else None


class SoEnergyCoordinator(DataUpdateCoordinator[SoEnergyData]):
    """Polls one So Energy account.

    The client keeps its session between polls and refreshes the short-lived
    access token itself. When the session can't be refreshed, one fresh login is
    allowed per poll. A rejected login stops polling and opens a reauth flow,
    because repeated failed logins lock the account.
    """

    config_entry: SoEnergyConfigEntry

    def __init__(self, hass: HomeAssistant, entry: SoEnergyConfigEntry, client: SoEnergyClient) -> None:
        """Set up the coordinator."""
        self.client = client
        self.account_id: int = entry.data[CONF_ACCOUNT_ID]
        super().__init__(hass, _LOGGER, config_entry=entry, name=DOMAIN, update_interval=SCAN_INTERVAL)

    async def _async_update_data(self) -> SoEnergyData:
        """Fetch account data, logging in when needed."""
        try:
            if not self.client.logged_in and not self.client.can_refresh:
                await self.client.login()
            try:
                return await self._fetch()
            except NotLoggedInError:
                # The session couldn't be refreshed: one fresh login, never a loop.
                await self.client.login()
                return await self._fetch()
        except AuthError as err:
            self._mark_auth_failed()
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="account_locked" if isinstance(err, AccountLockedError) else "auth_rejected",
            ) from err
        except (SoEnergyError, TimeoutError) as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": str(err) or type(err).__name__},
            ) from err

    async def _fetch(self) -> SoEnergyData:
        return SoEnergyData(
            account=await self.client.account(self.account_id),
            agreements=await self.client.agreements(self.account_id),
            payment_schedule=await self.client.payment_schedule(self.account_id),
        )

    def _mark_auth_failed(self) -> None:
        entry = self.config_entry
        if not entry.data.get(CONF_AUTH_FAILED):
            self.hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_AUTH_FAILED: True})
