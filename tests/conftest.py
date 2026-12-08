"""Fixtures for the So Energy integration tests.

All data is synthetic. The client library is mocked at the class level, so no
test ever reaches the real API (where failed logins count toward a lockout).
"""

from __future__ import annotations

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from so_energy import Account, Agreement, Customer, Meter, PaymentScheduleDetails

from custom_components.so_energy.const import CONF_ACCOUNT_ID, DOMAIN, NAME

EMAIL = "user@example.com"
PASSWORD = "not-a-real-password"
ACCOUNT_ID = 200002
ACCOUNT_NUMBER = "S0000000"
MPAN = "0000000000013"
MPRN = "0000000017"

ENTRY_DATA: dict[str, Any] = {"email": EMAIL, "password": PASSWORD, CONF_ACCOUNT_ID: ACCOUNT_ID}

CUSTOMER = Customer.from_json(
    {
        "customerID": 100001,
        "accountIDs": [200001, ACCOUNT_ID],
        "accountIDLastVisited": ACCOUNT_ID,
        "firstName": "Alex",
        "lastName": "Example",
        "email": EMAIL,
    }
)
ACCOUNT = Account.from_json(
    {
        "accountID": ACCOUNT_ID,
        "accountNumber": ACCOUNT_NUMBER,
        "balance": -12.34,
        "startDate": "2026-01-01",
        "closeDate": None,
        "isOnSupply": True,
        "isClosed": False,
        "isTerminating": False,
    }
)


def _agreement(fuel: str, mpxn: str, rates: list[dict[str, Any]], standing: float, **extra: Any) -> dict[str, Any]:
    return {
        "agreementID": 300001 if fuel == "Electricity" else 300002,
        "meterpointID": 400001 if fuel == "Electricity" else 400002,
        "meterpointIdentifier": mpxn,
        "fuelType": fuel,
        "displayName": "Example Fixed 12m",
        "isActive": True,
        "startsInFuture": False,
        "startDate": "2026-01-01T00:00:00Z",
        "endDate": "2027-01-01T00:00:00Z",
        "vatRate": 0.05,
        "tariffStandingRateInPence": standing,
        "tariffRates": rates,
        **extra,
    }


ELECTRICITY = _agreement("Electricity", MPAN, [{"name": "standard", "rateInPence": 25.0}], 50.0)
GAS = _agreement("Gas", MPRN, [{"name": "standard", "rateInPence": 6.0}], 30.0)
AGREEMENTS = [Agreement.from_json(ELECTRICITY), Agreement.from_json(GAS)]

SCHEDULE = PaymentScheduleDetails.from_json(
    {
        "currentSchedule": {
            "startDate": "2026-01-01",
            "endDate": None,
            "isSeasonal": False,
            "paymentDayOfTheMonth": 1,
            "nextPaymentAmountInPounds": 100.0,
            "nextPaymentDate": "2026-02-01",
        },
        "futureSchedule": None,
    }
)


def meter_json(gas: bool, reading: float | None = 1234.5, unit: str | None = None, **extra: Any) -> dict[str, Any]:
    read = None if reading is None else {"readingDate": "2026-01-02T00:00:00Z", "submittedDate": None, "value": reading}
    return {
        "meterpointID": 400002 if gas else 400001,
        "meterpointIdentifier": MPRN if gas else MPAN,
        "serialNumber": "G0000000000000" if gas else "00X0000000",
        "isElectricity": not gas,
        "isGas": gas,
        "isSmartMeter": True,
        "isExportMeter": False,
        "readFrequency": "HALF_HOURLY",
        "unit": unit or ("m3" if gas else "kWh"),
        "supplyStartDate": "2026-01-01",
        "registers": [
            {"registerID": 1, "rateName": "standard", "lastSmartReading": read, "lastNonEstimatedReading": read}
        ],
        **extra,
    }


METERS = [Meter.from_json(meter_json(gas=False, reading=2345.6)), Meter.from_json(meter_json(gas=True))]


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_mock: Any, enable_custom_integrations: Any) -> Any:
    """Load integrations from ``custom_components/``, with a real (in-memory) recorder for statistics."""
    yield


def _make_client() -> MagicMock:
    client = MagicMock()
    client.logged_in = False
    client.can_refresh = False

    async def _login() -> None:
        client.logged_in = True
        client.can_refresh = True

    async def _logout() -> None:
        client.logged_in = False
        client.can_refresh = False

    client.login = AsyncMock(side_effect=_login)
    client.logout = AsyncMock(side_effect=_logout)
    client.customer = AsyncMock(return_value=CUSTOMER)
    client.account = AsyncMock(return_value=ACCOUNT)
    client.agreements = AsyncMock(return_value=AGREEMENTS)
    client.payment_schedule = AsyncMock(return_value=SCHEDULE)
    client.meters = AsyncMock(return_value=METERS)
    client.energy_usage = AsyncMock(return_value=[])
    return client


@pytest.fixture
def mock_client() -> Generator[MagicMock]:
    """One mock client, used by both setup and the config flow."""
    client = _make_client()
    with (
        patch("custom_components.so_energy.SoEnergyClient", return_value=client) as setup_cls,
        patch("custom_components.so_energy.config_flow.SoEnergyClient", return_value=client) as flow_cls,
    ):
        client.setup_cls, client.flow_cls = setup_cls, flow_cls
        yield client


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """A configured So Energy account."""
    return MockConfigEntry(domain=DOMAIN, title=NAME, data=dict(ENTRY_DATA), unique_id=str(ACCOUNT_ID))
