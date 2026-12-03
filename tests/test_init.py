"""Tests for setup, polling, auth handling and unload."""

from __future__ import annotations

from unittest.mock import MagicMock

import aiohttp
import pytest
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from so_energy import AccountLockedError, ApiError, AuthError, NotLoggedInError

from custom_components.so_energy.const import CONF_AUTH_FAILED

from .conftest import ACCOUNT, ACCOUNT_ID, EMAIL, ENTRY_DATA, PASSWORD


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _reauth_flows(hass: HomeAssistant) -> list[object]:
    return [f for f in hass.config_entries.flow.async_progress() if f["context"]["source"] == SOURCE_REAUTH]


async def test_setup_and_unload(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    await _setup(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_client.login.assert_awaited_once()
    mock_client.account.assert_awaited_once_with(ACCOUNT_ID)

    # The client gets credentials and the integration's session, which has no cookie jar.
    args, kwargs = mock_client.setup_cls.call_args
    assert args == (EMAIL, PASSWORD)
    assert isinstance(kwargs["session"].cookie_jar, aiohttp.DummyCookieJar)

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    mock_client.logout.assert_awaited_once()


async def test_entries_share_one_session(hass: HomeAssistant, mock_client: MagicMock) -> None:
    for account_id in (1, 2):
        entry = MockConfigEntry(
            domain="so_energy", data={**ENTRY_DATA, "account_id": account_id}, unique_id=str(account_id)
        )
        await _setup(hass, entry)
    first, second = (c.kwargs["session"] for c in mock_client.setup_cls.call_args_list)
    assert first is second


@pytest.mark.parametrize(
    ("exc", "key"),
    [(AuthError("bad password"), "auth_rejected"), (AccountLockedError("locked"), "account_locked")],
)
async def test_rejected_login_opens_reauth_and_sets_flag(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry, exc: Exception, key: str
) -> None:
    mock_client.login.side_effect = exc
    await _setup(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.data[CONF_AUTH_FAILED] is True
    assert _reauth_flows(hass)
    assert mock_client.login.await_count == 1
    assert mock_config_entry.error_reason_translation_key == key


async def test_flag_skips_login_entirely(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """A restart must not spend another failed login on credentials known to be wrong."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, data={**ENTRY_DATA, CONF_AUTH_FAILED: True})
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert _reauth_flows(hass)
    mock_client.login.assert_not_awaited()
    assert mock_config_entry.error_reason_translation_key == "auth_previously_rejected"


async def test_connection_error_retries_later(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    mock_client.account.side_effect = ApiError("boom", code="500")
    await _setup(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert CONF_AUTH_FAILED not in mock_config_entry.data
    assert mock_config_entry.reason == "Error communicating with So Energy: boom"


async def test_timeout_without_message_names_the_error(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    mock_client.account.side_effect = TimeoutError()
    await _setup(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.reason == "Error communicating with So Energy: TimeoutError"


async def test_refreshable_session_is_reused_without_login(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    await _setup(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data

    # The access token expired between polls, but the client can refresh it itself.
    mock_client.logged_in = False
    await coordinator.async_refresh()

    assert coordinator.last_update_success
    assert mock_client.login.await_count == 1


async def test_lost_session_relogs_in_once(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    await _setup(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data

    # Next poll: the refresh is rejected once, then the fresh login works.
    mock_client.account.side_effect = [NotLoggedInError("expired"), ACCOUNT]
    await coordinator.async_refresh()

    assert coordinator.last_update_success
    assert mock_client.login.await_count == 2


async def test_login_rejected_on_relogin_stops_polling(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    await _setup(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data

    mock_client.account.side_effect = NotLoggedInError("expired")
    mock_client.login.side_effect = AuthError("password changed")
    await coordinator.async_refresh()

    assert not coordinator.last_update_success
    assert mock_config_entry.data[CONF_AUTH_FAILED] is True
    assert _reauth_flows(hass)
    assert mock_client.login.await_count == 2  # setup + the single relogin attempt


async def test_session_lost_twice_in_one_poll_is_not_a_loop(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    await _setup(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data

    mock_client.account.side_effect = NotLoggedInError("rejected")
    await coordinator.async_refresh()

    assert not coordinator.last_update_success
    assert CONF_AUTH_FAILED not in mock_config_entry.data
    assert mock_client.login.await_count == 2


async def test_unload_survives_failed_logout(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    await _setup(hass, mock_config_entry)
    mock_client.logout.side_effect = ApiError("boom", code="500")

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
