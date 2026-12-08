"""Diagnostics for the So Energy integration.

Diagnostics get pasted into public issues, so this builds a summary from an
allowlist instead of dumping payloads: a redaction list fails open the moment a
reverse-engineered API adds a field.
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version
from typing import Any

from homeassistant.core import HomeAssistant

from .const import VERSION
from .coordinator import SoEnergyConfigEntry


def _library_version() -> str:
    """Read the library's installed version. Reads package metadata from disk, so run it in the executor."""
    try:
        return version("so-energy")
    except PackageNotFoundError:  # pragma: no cover - always installed at runtime
        return "unknown"


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: SoEnergyConfigEntry) -> dict[str, Any]:
    """Return a non-identifying summary of the entry and its last poll."""
    coordinator = entry.runtime_data
    data = coordinator.data
    summary: dict[str, Any] = {
        "integration_version": VERSION,
        "library_version": await hass.async_add_executor_job(_library_version),
        "last_update_success": coordinator.last_update_success,
        "logged_in": coordinator.client.logged_in,
        "can_refresh": coordinator.client.can_refresh,
        "has_data": data is not None,
    }
    if data is not None:
        summary["account"] = {
            "is_on_supply": data.account.is_on_supply,
            "is_closed": data.account.is_closed,
            "is_terminating": data.account.is_terminating,
            "has_balance": data.account.balance is not None,
        }
        # Shapes only: enough to debug a new tariff, no prices or dates tied to the household.
        summary["agreements"] = [
            {
                "fuel_type": a.fuel_type,
                "is_active": a.is_active,
                "starts_in_future": a.starts_in_future,
                "is_variable": a.is_variable,
                "has_end_date": a.end_date is not None,
                "has_standing_charge": a.standing_charge_pence is not None,
                "vat_rate": a.vat_rate,
                "rates": [
                    {"name": r.name, "has_rate": r.rate_pence is not None, "has_hours": r.start_hour is not None}
                    for r in a.rates
                ],
            }
            for a in data.agreements
        ]
        current = data.payment_schedule.current
        summary["payment_schedule"] = {
            "has_current": current is not None,
            "has_future": data.payment_schedule.future is not None,
            "is_seasonal": current.is_seasonal if current else None,
        }
        summary["meters"] = [
            {
                "fuel": "electricity" if m.is_electricity else "gas" if m.is_gas else None,
                "is_smart_meter": m.is_smart_meter,
                "is_export_meter": m.is_export_meter,
                "read_frequency": m.read_frequency,
                "unit": m.unit,
                "registers": [
                    {
                        "rate_name": r.rate_name,
                        "has_smart_reading": r.last_smart_reading is not None,
                        "has_reading": r.last_non_estimated_reading is not None,
                    }
                    for r in m.registers
                ],
            }
            for m in data.meters
        ]
    last_import = coordinator.last_usage_import
    summary["usage_import"] = {"last_success": last_import.isoformat() if last_import else None}
    return summary
