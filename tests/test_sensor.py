"""Tests for the sensor platform."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry
from so_energy import Account, Agreement, Meter, PaymentScheduleDetails

from custom_components.so_energy.const import DOMAIN
from custom_components.so_energy.sensor import _tariff_attributes

from .conftest import ACCOUNT_ID, ACCOUNT_NUMBER, ELECTRICITY, GAS, MPAN, MPRN, _agreement, meter_json


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("entity_id", "state", "unit"),
    [
        ("sensor.so_energy_account_balance", "12.34", "GBP"),
        ("sensor.so_energy_next_payment", "100.0", "GBP"),
        ("sensor.so_energy_next_payment_date", "2026-02-01", None),
        ("sensor.so_energy_electricity_unit_rate", "0.25", "GBP/kWh"),
        ("sensor.so_energy_electricity_standing_charge", "0.5", "GBP/d"),
        ("sensor.so_energy_gas_unit_rate", "0.06", "GBP/kWh"),
        ("sensor.so_energy_gas_standing_charge", "0.3", "GBP/d"),
        ("sensor.so_energy_electricity_meter_reading", "2345.6", "kWh"),
        ("sensor.so_energy_gas_meter_reading", "1234.5", "m³"),
    ],
)
async def test_sensor_states(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    state: str,
    unit: str | None,
) -> None:
    await _setup(hass, mock_config_entry)
    entity = hass.states.get(entity_id)
    assert entity is not None
    assert entity.state == state
    assert entity.attributes.get("unit_of_measurement") == unit


async def test_unit_rate_attributes(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    await _setup(hass, mock_config_entry)
    attrs = hass.states.get("sensor.so_energy_electricity_unit_rate").attributes
    assert attrs["tariff"] == "Example Fixed 12m"
    assert attrs["active"] is True
    assert attrs["start_date"] == "2026-01-01T00:00:00+00:00"
    assert attrs["vat_rate"] == 0.05
    assert attrs["rates"] == [{"name": "standard", "rate": 0.25, "start_hour": None, "end_hour": None}]


@pytest.mark.parametrize(("balance", "state"), [(-12.34, "12.34"), (5.5, "-5.5"), (0.0, "0.0")])
async def test_balance_shows_credit_as_positive(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry, balance: float, state: str
) -> None:
    mock_client.account.return_value = Account.from_json({"accountID": ACCOUNT_ID, "balance": balance})
    await _setup(hass, mock_config_entry)
    assert hass.states.get("sensor.so_energy_account_balance").state == state


async def test_upcoming_tariff_is_used_before_supply_starts(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    later = _agreement(
        "Electricity", MPAN, [{"name": "standard", "rateInPence": 30.0}], 60.0,
        isActive=False, startsInFuture=True, startDate="2026-06-01T00:00:00Z",
    )  # fmt: skip
    sooner = {**later, "tariffRates": [{"name": "standard", "rateInPence": 20.0}], "startDate": "2026-03-01T00:00:00Z"}
    mock_client.agreements.return_value = [Agreement.from_json(later), Agreement.from_json(sooner)]
    await _setup(hass, mock_config_entry)

    state = hass.states.get("sensor.so_energy_electricity_unit_rate")
    assert state.state == "0.2"
    assert state.attributes["active"] is False
    # No gas agreement, so no gas sensors.
    assert hass.states.get("sensor.so_energy_gas_unit_rate") is None


async def test_ended_agreement_leaves_tariff_unavailable(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    ended = {**ELECTRICITY, "isActive": False, "startsInFuture": False}
    mock_client.agreements.return_value = [Agreement.from_json(ended)]
    await _setup(hass, mock_config_entry)

    assert hass.states.get("sensor.so_energy_electricity_unit_rate").state == STATE_UNAVAILABLE
    assert hass.states.get("sensor.so_energy_electricity_standing_charge").state == STATE_UNAVAILABLE


async def test_multi_rate_tariff_leaves_unit_rate_unavailable(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    rates = [
        {"name": "day", "rateInPence": 30.0, "startHour": 7, "endHour": 24},
        {"name": "night", "rateInPence": 10.0, "startHour": 0, "endHour": 7},
    ]
    mock_client.agreements.return_value = [
        Agreement.from_json({**ELECTRICITY, "tariffRates": rates}),
        Agreement.from_json(GAS),
    ]
    await _setup(hass, mock_config_entry)

    state = hass.states.get("sensor.so_energy_electricity_unit_rate")
    assert state.state == STATE_UNAVAILABLE
    # The standing charge doesn't depend on the rate split.
    assert hass.states.get("sensor.so_energy_electricity_standing_charge").state == "0.5"


async def test_no_direct_debit(hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry) -> None:
    mock_client.payment_schedule.return_value = PaymentScheduleDetails.from_json({"currentSchedule": None})
    await _setup(hass, mock_config_entry)
    assert hass.states.get("sensor.so_energy_next_payment").state == "unknown"
    assert hass.states.get("sensor.so_energy_next_payment_date").state == "unknown"


async def test_no_identifiers_in_entities_or_device(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    await _setup(hass, mock_config_entry)
    secrets = (ACCOUNT_NUMBER, MPAN, MPRN, "Alex", "example.com", "G0000000000000", "00X0000000")

    for state in hass.states.async_all("sensor"):
        dumped = f"{state.entity_id} {state.name} {state.attributes}"
        assert not any(s in dumped for s in secrets), state.entity_id

    devices = dr.async_entries_for_config_entry(dr.async_get(hass), mock_config_entry.entry_id)
    assert [(d.name, d.identifiers) for d in devices] == [("So Energy", {(DOMAIN, str(ACCOUNT_ID))})]
    entries = er.async_entries_for_config_entry(er.async_get(hass), mock_config_entry.entry_id)
    assert {e.unique_id for e in entries} >= {f"{ACCOUNT_ID}_balance", f"{ACCOUNT_ID}_electricity_unit_rate"}


def test_tariff_attributes_without_agreement() -> None:
    assert _tariff_attributes(None) == {}


async def test_meter_reading_attributes_and_class(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    await _setup(hass, mock_config_entry)
    state = hass.states.get("sensor.so_energy_gas_meter_reading")
    assert state.attributes["reading_date"] == "2026-01-02T00:00:00+00:00"
    assert state.attributes["device_class"] == "gas"
    assert state.attributes["state_class"] == "total_increasing"


async def test_newest_reading_wins(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    gas = meter_json(gas=True)
    gas["registers"][0]["lastNonEstimatedReading"] = {"readingDate": "2026-01-03T00:00:00Z", "value": 1240.0}
    mock_client.meters.return_value = [Meter.from_json(gas)]
    await _setup(hass, mock_config_entry)
    assert hass.states.get("sensor.so_energy_gas_meter_reading").state == "1240.0"
    # No electricity meter, so no electricity meter sensor.
    assert hass.states.get("sensor.so_energy_electricity_meter_reading") is None


@pytest.mark.parametrize(
    "meter",
    [
        meter_json(gas=True, reading=None),
        meter_json(gas=True, unit="ft3"),
        meter_json(gas=True, registers=[{"registerID": 1, "rateName": "day"}, {"registerID": 2, "rateName": "night"}]),
    ],
    ids=["no-reading", "unexpected-unit", "two-registers"],
)
async def test_meter_reading_unavailable(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry, meter: dict[str, Any]
) -> None:
    mock_client.meters.return_value = [Meter.from_json(meter)]
    await _setup(hass, mock_config_entry)
    assert hass.states.get("sensor.so_energy_gas_meter_reading").state == STATE_UNAVAILABLE


async def test_export_meter_is_not_the_reading(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    mock_client.meters.return_value = [Meter.from_json(meter_json(gas=False, isExportMeter=True))]
    await _setup(hass, mock_config_entry)
    assert hass.states.get("sensor.so_energy_electricity_meter_reading") is None
