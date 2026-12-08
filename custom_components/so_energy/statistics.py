"""Import So Energy smart-meter usage into Home Assistant's long-term statistics.

Usage goes in as external statistics, timestamped by the hour it was used, not as
a sensor state: settled data arrives a day or more late, and a "previous day"
sensor would book it onto the day it arrived.

Each import rewrites a recent window, from a known sum just before it, so late
and partial data heals itself. Every hour in the window is written, including
hours with no use, so no stale row from an earlier import is left behind. Within
the last ``HH_DAYS`` days, half-hourly values are used. A day without them (gas
can lag, or the meter is on daily reads) is booked as its daily total in the
day's first hour, and is replaced once half-hourly values arrive.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from homeassistant.components.recorder.models import StatisticData, StatisticMeanType, StatisticMetaData
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
    statistics_during_period,
)
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers.recorder import get_instance
from homeassistant.util.unit_conversion import EnergyConverter
from so_energy import Granularity, SoEnergyClient, UsageSeries

from .const import DOMAIN, NAME

_LOGGER = logging.getLogger(__name__)

# So Energy's days are UK days.
UK = ZoneInfo("Europe/London")
# Days re-fetched half-hourly on every import, to pick up late data. One request per day.
HH_DAYS = 7
# How far the first import back-fills. The API accepts DAY ranges of about 60 days.
# shortcut: older history isn't imported; page DAY requests if long-standing accounts want it.
BACKFILL_DAYS = 59

# The usage API's fuel types, and the key used in statistic IDs.
USAGE_FUELS: dict[str, str] = {"ELECTRICITY": "electricity", "GAS": "gas"}


def statistic_id(account_id: int, fuel: str, kind: str) -> str:
    """``so_energy:<account>_<fuel>_<consumption|cost>``. The account ID is So Energy's internal one."""
    return f"{DOMAIN}:{account_id}_{fuel}_{kind}"


def _metadata(account_id: int, fuel: str, kind: str) -> StatisticMetaData:
    consumption = kind == "consumption"
    return StatisticMetaData(
        mean_type=StatisticMeanType.NONE,
        has_sum=True,
        name=f"{NAME} {fuel} {kind}",
        source=DOMAIN,
        statistic_id=statistic_id(account_id, fuel, kind),
        unit_class=EnergyConverter.UNIT_CLASS if consumption else None,
        unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR if consumption else "GBP",
    )


def _uk_midnight(day: date) -> datetime:
    return datetime.combine(day, time(), UK)


def _hour(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def _hourly(
    fuel_type: str, days: list[date], hh: dict[date, list[UsageSeries]], daily: list[UsageSeries]
) -> dict[datetime, tuple[float, float]]:
    """Per-hour (kWh, £) for one fuel: half-hourly where there is any, else the day's total."""
    totals: dict[datetime, list[float]] = defaultdict(lambda: [0.0, 0.0])
    day_totals: dict[date, list[tuple[datetime, float, float]]] = defaultdict(list)
    for series in daily:
        if series.fuel_type == fuel_type:
            for v in series.values:
                if v.kwh is not None:
                    day_totals[v.start.astimezone(UK).date()].append((v.start, v.kwh, v.cost_pence or 0.0))

    for day in days:
        slots = [
            (v.start, v.kwh, v.cost_pence or 0.0)
            for s in hh.get(day, [])
            if s.fuel_type == fuel_type
            for v in s.values
            if v.kwh is not None
        ]
        for start, kwh, pence in slots or day_totals[day]:
            bucket = totals[_hour(start)]
            bucket[0] += kwh
            bucket[1] += pence / 100
    return {hour: (kwh, gbp) for hour, (kwh, gbp) in totals.items()}


async def async_import_usage(
    hass: HomeAssistant, client: SoEnergyClient, account_id: int, supply_start: date | None, now: datetime
) -> None:
    """Fetch recent usage and write it as hourly consumption and cost statistics per fuel."""
    recorder = get_instance(hass)
    today = now.astimezone(UK).date()
    first_day = today - timedelta(days=BACKFILL_DAYS)
    if supply_start is not None:
        first_day = max(first_day, supply_start)

    ids = {
        (fuel, kind): statistic_id(account_id, fuel, kind)
        for fuel in USAGE_FUELS.values()
        for kind in ("consumption", "cost")
    }
    last_starts: list[datetime] = []
    start_day = first_day
    for fuel in USAGE_FUELS.values():
        consumption_id = ids[(fuel, "consumption")]
        last = await recorder.async_add_executor_job(get_last_statistics, hass, 1, consumption_id, True, set())
        if not last:
            break  # a stream without statistics needs the full back-fill
        last_start = datetime.fromtimestamp(last[consumption_id][0]["start"], UTC)
        last_starts.append(last_start)
    else:
        start_day = max(
            first_day, min(min(s.astimezone(UK).date() for s in last_starts), today - timedelta(days=HH_DAYS))
        )

    days = [start_day + timedelta(days=n) for n in range((today - start_day).days + 1)]
    daily = await client.energy_usage(
        account_id, _uk_midnight(start_day), _uk_midnight(today + timedelta(days=1)), Granularity.DAY
    )
    hh: dict[date, list[UsageSeries]] = {}
    for day in days[-(HH_DAYS + 1) :]:
        hh[day] = await client.energy_usage(
            account_id, _uk_midnight(day), _uk_midnight(day + timedelta(days=1)), Granularity.HH
        )

    window_start = _uk_midnight(start_day).astimezone(UTC)
    base = await _sums_before(hass, window_start, last_starts, set(ids.values()))

    for fuel_type, fuel in USAGE_FUELS.items():
        hourly = _hourly(fuel_type, days, hh, daily)
        if not hourly:
            continue
        rows: dict[str, list[StatisticData]] = {"consumption": [], "cost": []}
        sums = {kind: base.get(ids[(fuel, kind)], 0.0) for kind in rows}
        hour, last_hour = window_start, max(hourly)
        while hour <= last_hour:
            kwh, gbp = hourly.get(hour, (0.0, 0.0))
            for kind, delta in (("consumption", kwh), ("cost", gbp)):
                sums[kind] += delta
                rows[kind].append(StatisticData(start=hour, state=round(delta, 6), sum=round(sums[kind], 6)))
            hour += timedelta(hours=1)
        for kind, data in rows.items():
            async_add_external_statistics(hass, _metadata(account_id, fuel, kind), data)
        _LOGGER.debug("Imported %s %s hours of %s usage from %s", len(rows["consumption"]), fuel, NAME, start_day)


async def _sums_before(
    hass: HomeAssistant, window_start: datetime, last_starts: list[datetime], ids: set[str]
) -> dict[str, float]:
    """Each statistic's sum at the last hour before the window, or nothing if it has none.

    Every import writes contiguous hours, so the row just before the window exists
    unless the statistic starts inside it, or Home Assistant missed more than the
    back-fill period, in which case the last row is older than the window.
    """
    lookback = min([window_start, *last_starts]) - timedelta(hours=1)
    stats: dict[str, list[Any]] = await get_instance(hass).async_add_executor_job(
        statistics_during_period, hass, lookback, window_start, ids, "hour", None, {"sum"}
    )
    return {
        stat_id: float(rows[-1]["sum"]) for stat_id, rows in stats.items() if rows and rows[-1].get("sum") is not None
    }
