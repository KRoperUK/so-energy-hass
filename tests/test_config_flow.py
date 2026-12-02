"""Tests for the So Energy config flow."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import aiohttp
import pytest
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry
from so_energy import AccountLockedError, ApiError, AuthError, Customer

from custom_components.so_energy.const import CONF_AUTH_FAILED, DOMAIN, NAME

from .conftest import ACCOUNT_ID, EMAIL, ENTRY_DATA, PASSWORD

USER_INPUT = {"email": EMAIL, "password": PASSWORD}


async def _start(hass: HomeAssistant) -> Any:
    return await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})


async def _submit(hass: HomeAssistant, user_input: dict[str, str]) -> Any:
    result = await _start(hass)
    with patch("custom_components.so_energy.async_setup_entry", return_value=True):
        return await hass.config_entries.flow.async_configure(result["flow_id"], user_input=user_input)


async def test_form_is_shown(hass: HomeAssistant) -> None:
    result = await _start(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}


async def test_creates_entry_for_the_default_account(hass: HomeAssistant, mock_client: MagicMock) -> None:
    result = await _submit(hass, {**USER_INPUT, "email": f" {EMAIL} "})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == NAME
    assert result["data"] == ENTRY_DATA
    assert result["result"].unique_id == str(ACCOUNT_ID)
    mock_client.login.assert_awaited_once()  # never retried
    mock_client.logout.assert_awaited_once()
    # Validation uses the integration's jar-less session.
    session = mock_client.flow_cls.call_args.kwargs["session"]
    assert isinstance(session.cookie_jar, aiohttp.DummyCookieJar)


async def test_falls_back_to_the_first_account(hass: HomeAssistant, mock_client: MagicMock) -> None:
    mock_client.customer.return_value = Customer.from_json({"customerID": 1, "accountIDs": [7, 8]})
    result = await _submit(hass, USER_INPUT)
    assert result["result"].unique_id == "7"


@pytest.mark.parametrize(
    ("method", "exc", "errors"),
    [
        ("login", AuthError("bad password"), {"base": "invalid_auth"}),
        ("login", AccountLockedError("locked"), {"base": "account_locked"}),
        ("login", ApiError("boom", code="500"), {"base": "cannot_connect"}),
        ("login", TimeoutError(), {"base": "cannot_connect"}),
        ("login", RuntimeError("surprise"), {"base": "unknown"}),
        ("customer", ApiError("boom", code="500"), {"base": "cannot_connect"}),
    ],
)
async def test_errors_are_shown_and_login_not_retried(
    hass: HomeAssistant, mock_client: MagicMock, method: str, exc: Exception, errors: dict[str, str]
) -> None:
    getattr(mock_client, method).side_effect = exc
    result = await _submit(hass, USER_INPUT)

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == errors
    assert mock_client.login.await_count == 1


async def test_login_without_accounts_is_refused(hass: HomeAssistant, mock_client: MagicMock) -> None:
    mock_client.customer.return_value = Customer.from_json({"customerID": 1, "accountIDs": []})
    result = await _submit(hass, USER_INPUT)
    assert result["errors"] == {"base": "no_account"}


async def test_password_is_not_prefilled_after_an_error(hass: HomeAssistant, mock_client: MagicMock) -> None:
    mock_client.login.side_effect = AuthError("bad password")
    result = await _submit(hass, USER_INPUT)
    schema = result["data_schema"].schema
    suggested = {str(k): (k.description or {}).get("suggested_value") for k in schema}
    assert suggested == {"email": EMAIL, "password": None}


async def test_same_account_twice_aborts(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    mock_config_entry.add_to_hass(hass)
    result = await _submit(hass, USER_INPUT)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def _credentials_step(hass: HomeAssistant, entry: MockConfigEntry, source: str) -> Any:
    entry.add_to_hass(hass)
    if source == "reauth":
        return await entry.start_reauth_flow(hass)
    return await entry.start_reconfigure_flow(hass)


@pytest.mark.parametrize(("source", "step_id"), [("reauth", "reauth_confirm"), ("reconfigure", "reconfigure")])
async def test_credentials_update_clears_flag_and_reloads(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry, source: str, step_id: str
) -> None:
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, data={**ENTRY_DATA, CONF_AUTH_FAILED: True})
    result = await _credentials_step(hass, mock_config_entry, source)
    assert result["step_id"] == step_id
    # The stored email is offered; the password never is.
    suggested = {str(k): (k.description or {}).get("suggested_value") for k in result["data_schema"].schema}
    assert suggested == {"email": EMAIL, "password": None}

    with patch("custom_components.so_energy.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"email": "new@example.com", "password": "new-password"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == f"{source}_successful"
    assert mock_config_entry.data == {**ENTRY_DATA, "email": "new@example.com", "password": "new-password"}


@pytest.mark.parametrize("source", ["reauth", "reconfigure"])
async def test_credentials_for_another_account_are_refused(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry, source: str
) -> None:
    mock_client.customer.return_value = Customer.from_json({"customerID": 9, "accountIDs": [999]})
    result = await _credentials_step(hass, mock_config_entry, source)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], user_input=USER_INPUT)

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "wrong_account"}
    assert mock_config_entry.data == ENTRY_DATA


async def test_reauth_shows_login_errors(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    mock_client.login.side_effect = AuthError("bad password")
    result = await _credentials_step(hass, mock_config_entry, "reauth")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], user_input=USER_INPUT)

    assert result["errors"] == {"base": "invalid_auth"}
