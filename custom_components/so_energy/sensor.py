"""Sensor platform for the So Energy integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import UnitOfEnergy, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from so_energy import Agreement, Meter, MeterReading

from .const import FUELS
from .coordinator import SoEnergyConfigEntry, SoEnergyCoordinator, SoEnergyData
from .entity import SoEnergyEntity

# Read-only entities fed by one coordinator; nothing to serialise.
PARALLEL_UPDATES = 0

CURRENCY = "GBP"
_NEVER_READ = datetime.min.replace(tzinfo=UTC)


@dataclass(frozen=True, kw_only=True)
class SoEnergySensorEntityDescription(SensorEntityDescription):
    """Describes a sensor and how to read its value from a poll."""

    value_fn: Callable[[SoEnergyData], float | date | None]
    attributes_fn: Callable[[SoEnergyData], dict[str, Any]] | None = None
    #: Extra availability check on top of the coordinator's.
    available_fn: Callable[[SoEnergyData], bool] | None = None


def _pounds(pence: float | None) -> float | None:
    # Rounded only to drop float noise (27.9 / 100 = 0.27899999999999997).
    return None if pence is None else round(pence / 100, 8)


def _single_rate_pence(agreement: Agreement | None) -> float | None:
    """The unit rate, when the tariff has exactly one.

    Multi-rate tariffs are left unavailable: which hours each rate covers isn't
    confirmed against the live API yet, and a wrong rate would misprice usage.
    """
    if agreement is None or len(agreement.rates) != 1:
        return None
    return agreement.rates[0].rate_pence


def _tariff_attributes(agreement: Agreement | None) -> dict[str, Any]:
    if agreement is None:
        return {}
    return {
        "tariff": agreement.display_name,
        "active": agreement.is_active,
        "start_date": agreement.start_date.isoformat() if agreement.start_date else None,
        "end_date": agreement.end_date.isoformat() if agreement.end_date else None,
        "vat_rate": agreement.vat_rate,
        "rates": [
            {"name": r.name, "rate": _pounds(r.rate_pence), "start_hour": r.start_hour, "end_hour": r.end_hour}
            for r in agreement.rates
        ],
    }


def _fuel_sensors(fuel_type: str, key: str) -> tuple[SoEnergySensorEntityDescription, ...]:
    def agreement(data: SoEnergyData) -> Agreement | None:
        return data.agreement(fuel_type)

    return (
        SoEnergySensorEntityDescription(
            key=f"{key}_unit_rate",
            translation_key=f"{key}_unit_rate",
            # Currency per kWh: what the Energy dashboard expects for a price entity.
            native_unit_of_measurement=f"{CURRENCY}/{UnitOfEnergy.KILO_WATT_HOUR}",
            suggested_display_precision=4,
            value_fn=lambda d: _pounds(_single_rate_pence(agreement(d))),
            attributes_fn=lambda d: _tariff_attributes(agreement(d)),
            available_fn=lambda d: _single_rate_pence(agreement(d)) is not None,
        ),
        SoEnergySensorEntityDescription(
            key=f"{key}_standing_charge",
            translation_key=f"{key}_standing_charge",
            native_unit_of_measurement=f"{CURRENCY}/d",
            suggested_display_precision=4,
            value_fn=lambda d: _pounds(a.standing_charge_pence) if (a := agreement(d)) else None,
            available_fn=lambda d: (a := agreement(d)) is not None and a.standing_charge_pence is not None,
        ),
    )


def _credit(data: SoEnergyData) -> float | None:
    """The balance with credit positive. The API reports credit as negative."""
    balance = data.account.balance
    return -balance if balance else balance


ACCOUNT_SENSORS: tuple[SoEnergySensorEntityDescription, ...] = (
    SoEnergySensorEntityDescription(
        key="balance",
        translation_key="balance",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=CURRENCY,
        suggested_display_precision=2,
        value_fn=_credit,
    ),
    SoEnergySensorEntityDescription(
        key="next_payment",
        translation_key="next_payment",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=CURRENCY,
        suggested_display_precision=2,
        value_fn=lambda d: s.next_payment_amount_pounds if (s := d.payment_schedule.current) else None,
    ),
    SoEnergySensorEntityDescription(
        key="next_payment_date",
        translation_key="next_payment_date",
        device_class=SensorDeviceClass.DATE,
        value_fn=lambda d: s.next_payment_date if (s := d.payment_schedule.current) else None,
    ),
)


def _latest_reading(meter: Meter | None) -> MeterReading | None:
    """The meter's newest reading, when it has exactly one register.

    Multi-register meters (Economy 7) are left unavailable, like the unit rate:
    summing registers would hide which rate each read belongs to.
    """
    if meter is None or len(meter.registers) != 1:
        return None
    register = meter.registers[0]
    readings = [
        r for r in (register.last_smart_reading, register.last_non_estimated_reading) if r and r.value is not None
    ]
    return max(readings, key=lambda r: r.reading_date or _NEVER_READ) if readings else None


def _meter_sensor(fuel_type: str, key: str) -> SoEnergySensorEntityDescription:
    gas = fuel_type == "Gas"
    unit, api_unit = (UnitOfVolume.CUBIC_METERS, "m3") if gas else (UnitOfEnergy.KILO_WATT_HOUR, "kWh")

    def reading(data: SoEnergyData) -> MeterReading | None:
        meter = data.meter(fuel_type)
        # A unit other than the one seen live would make the value meaningless here.
        return _latest_reading(meter) if meter is not None and meter.unit == api_unit else None

    return SoEnergySensorEntityDescription(
        key=f"{key}_meter_reading",
        translation_key=f"{key}_meter_reading",
        device_class=SensorDeviceClass.GAS if gas else SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=unit,
        suggested_display_precision=3,
        value_fn=lambda d: r.value if (r := reading(d)) else None,
        attributes_fn=lambda d: {
            "reading_date": r.reading_date.isoformat() if (r := reading(d)) and r.reading_date else None
        },
        available_fn=lambda d: reading(d) is not None,
    )


def sensor_descriptions(data: SoEnergyData) -> list[SoEnergySensorEntityDescription]:
    """The account sensors, plus tariff and meter sensors for each fuel the account has."""
    fuels = {a.fuel_type for a in data.agreements}
    descriptions = list(ACCOUNT_SENSORS)
    for fuel_type, key in FUELS.items():
        if fuel_type in fuels:
            descriptions.extend(_fuel_sensors(fuel_type, key))
        if data.meter(fuel_type) is not None:
            descriptions.append(_meter_sensor(fuel_type, key))
    return descriptions


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SoEnergyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up So Energy sensors."""
    coordinator = entry.runtime_data
    async_add_entities(SoEnergySensor(coordinator, d) for d in sensor_descriptions(coordinator.data))


class SoEnergySensor(SoEnergyEntity, SensorEntity):
    """A single value from the So Energy account."""

    entity_description: SoEnergySensorEntityDescription

    def __init__(self, coordinator: SoEnergyCoordinator, description: SoEnergySensorEntityDescription) -> None:
        """Initialise the sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        """Available when the last poll succeeded and this sensor's data is usable."""
        if not super().available:
            return False
        check = self.entity_description.available_fn
        return check is None or check(self.coordinator.data)

    @property
    def native_value(self) -> float | date | None:
        """Return the sensor value."""
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return extra attributes, if this sensor has any."""
        if self.entity_description.attributes_fn is None:
            return None
        return self.entity_description.attributes_fn(self.coordinator.data)
