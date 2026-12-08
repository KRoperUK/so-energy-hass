"""Diagnostics must never leak credentials or account identifiers."""

from __future__ import annotations

import json
import threading
from unittest.mock import MagicMock, patch

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.so_energy.diagnostics import async_get_config_entry_diagnostics

from .conftest import ACCOUNT_ID, ACCOUNT_NUMBER, EMAIL, MPAN, MPRN, PASSWORD


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_diagnostics_are_allowlisted(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    await _setup(hass, mock_config_entry)
    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)
    dumped = json.dumps(result)

    for secret in (EMAIL, PASSWORD, str(ACCOUNT_ID), ACCOUNT_NUMBER, MPAN, MPRN, "12.34", "Example Fixed"):
        assert secret not in dumped
    assert result["has_data"] is True
    assert result["account"]["is_on_supply"] is True
    assert [a["fuel_type"] for a in result["agreements"]] == ["Electricity", "Gas"]
    assert result["agreements"][0]["rates"] == [{"name": "standard", "has_rate": True, "has_hours": False}]
    assert result["payment_schedule"] == {"has_current": True, "has_future": False, "is_seasonal": False}
    assert [m["fuel"] for m in result["meters"]] == ["electricity", "gas"]
    assert result["meters"][1]["unit"] == "m3"
    assert result["usage_import"]["last_success"] is not None
    for secret in ("G0000000000000", "00X0000000", "1234.5", "2345.6"):
        assert secret not in dumped


async def test_library_version_is_read_off_the_event_loop(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Reading package metadata touches the disk, so it must run in the executor."""
    await _setup(hass, mock_config_entry)
    threads: list[threading.Thread] = []

    def fake_version(name: str) -> str:
        threads.append(threading.current_thread())
        return "9.9.9"

    with patch("custom_components.so_energy.diagnostics.version", fake_version):
        result = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    assert result["library_version"] == "9.9.9"
    assert threads and threads[0] is not threading.main_thread()
