"""Usage import into long-term statistics, against a real (in-memory) recorder."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.recorder.statistics import list_statistic_ids, statistics_during_period
from homeassistant.core import HomeAssistant
from homeassistant.helpers.recorder import get_instance
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import async_wait_recording_done
from so_energy import ApiError, Granularity, NotLoggedInError, UsageSeries

from custom_components.so_energy.statistics import BACKFILL_DAYS, async_import_usage, statistic_id

from .conftest import ACCOUNT_ID

# 09:00 on 5 Jan 2026: UK time is UTC in winter, so days start at 00:00Z.
NOW = datetime(2026, 1, 5, 9, tzinfo=UTC)
DAY = timedelta(days=1)
ELEC = statistic_id(ACCOUNT_ID, "electricity", "consumption")
ELEC_COST = statistic_id(ACCOUNT_ID, "electricity", "cost")
GAS = statistic_id(ACCOUNT_ID, "gas", "consumption")
GAS_COST = statistic_id(ACCOUNT_ID, "gas", "cost")


def _series(fuel: str, values: list[tuple[datetime, timedelta, float | None, float | None]]) -> UsageSeries:
    return UsageSeries.from_json(
        {
            "fuelType": fuel,
            "rateName": "Standard",
            "meterpointId": 1,
            "registerId": 1,
            "values": [
                {
                    "startDate": start.isoformat(),
                    "endDate": (start + length).isoformat(),
                    "kwh": kwh,
                    "cost": cost,
                }
                for start, length, kwh, cost in values
            ],
        }
    )


class FakeUsage:
    """Answers energy_usage from per-day half-hourly slots and daily totals, like the API."""

    def __init__(self) -> None:
        # (fuel, slot start) -> (kWh, pence) for half-hourly; (fuel, day start) for daily.
        self.hh: dict[tuple[str, datetime], tuple[float, float]] = {}
        self.daily: dict[tuple[str, datetime], tuple[float, float]] = {}
        self.calls: list[tuple[datetime, datetime, Granularity]] = []

    async def __call__(self, account_id: int, start: datetime, end: datetime, granularity: Granularity) -> list[Any]:
        assert account_id == ACCOUNT_ID
        self.calls.append((start, end, granularity))
        if granularity is Granularity.HH:
            assert end - start <= DAY  # what the gateway accepts
            step, table = timedelta(minutes=30), self.hh
        else:
            step, table = DAY, self.daily
        out = []
        for fuel in ("GAS", "ELECTRICITY"):
            values = []
            slot = start
            while slot < end:
                kwh, pence = table.get((fuel, slot.astimezone(UTC)), (None, None))
                values.append((slot, step, kwh, pence))
                slot += step
            out.append(_series(fuel, values))
        return out


async def _stats(hass: HomeAssistant, *ids: str) -> dict[str, list[dict[str, Any]]]:
    await async_wait_recording_done(hass)
    return await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        NOW - timedelta(days=90),
        None,
        set(ids),
        "hour",
        None,
        {"state", "sum"},
    )


def _by_hour(rows: list[dict[str, Any]]) -> dict[datetime, tuple[float, float]]:
    return {datetime.fromtimestamp(r["start"], UTC): (round(r["state"], 6), round(r["sum"], 6)) for r in rows}


@pytest.fixture
def usage() -> FakeUsage:
    return FakeUsage()


@pytest.fixture
def client(usage: FakeUsage) -> MagicMock:
    client = MagicMock()
    client.energy_usage = usage
    return client


def _day(n: int) -> datetime:
    """Midnight n days before NOW's day."""
    return datetime(2026, 1, 5, tzinfo=UTC) - n * DAY


async def test_first_import_backfills_hh_and_daily(hass: HomeAssistant, client: MagicMock, usage: FakeUsage) -> None:
    # Electricity half-hourly on 4 Jan; gas only as a daily total that day.
    usage.hh[("ELECTRICITY", _day(1) + timedelta(hours=1))] = (0.5, 12.5)
    usage.hh[("ELECTRICITY", _day(1) + timedelta(hours=1, minutes=30))] = (0.25, 6.25)
    usage.hh[("ELECTRICITY", _day(1) + timedelta(hours=3))] = (1.0, 25.0)
    usage.daily[("ELECTRICITY", _day(1))] = (1.75, 43.75)
    usage.daily[("GAS", _day(1))] = (10.0, 60.0)

    await async_import_usage(hass, client, ACCOUNT_ID, _day(3).date(), NOW)

    # One DAY request from the supply start, then one HH request per day.
    day_calls = [c for c in usage.calls if c[2] is Granularity.DAY]
    assert [(s.astimezone(UTC), e.astimezone(UTC)) for s, e, _ in day_calls] == [(_day(3), _day(-1))]
    assert len([c for c in usage.calls if c[2] is Granularity.HH]) == 4  # 2..5 Jan

    stats = await _stats(hass, ELEC, ELEC_COST, GAS, GAS_COST)
    elec = _by_hour(stats[ELEC])
    # Every hour from the window start is written, empty hours included.
    assert min(elec) == _day(3)
    assert elec[_day(1) + timedelta(hours=1)] == (0.75, 0.75)  # two half-hours in one hour
    assert elec[_day(1) + timedelta(hours=2)] == (0.0, 0.75)
    assert elec[_day(1) + timedelta(hours=3)] == (1.0, 1.75)
    assert max(elec) == _day(1) + timedelta(hours=3)  # nothing after the last data
    assert _by_hour(stats[ELEC_COST])[_day(1) + timedelta(hours=3)] == (0.25, 0.4375)  # pence -> GBP
    # Gas has no half-hourly values, so the daily total goes in the day's first hour.
    gas = _by_hour(stats[GAS])
    assert gas[_day(1)] == (10.0, 10.0)
    assert _by_hour(stats[GAS_COST])[_day(1)] == (0.6, 0.6)

    ids = {s["statistic_id"]: s for s in await get_instance(hass).async_add_executor_job(list_statistic_ids, hass)}
    assert ids[ELEC]["statistics_unit_of_measurement"] == "kWh"
    assert ids[ELEC_COST]["statistics_unit_of_measurement"] == "GBP"
    assert ids[GAS]["source"] == "so_energy"


async def test_reimport_heals_late_data_and_continues_sums(
    hass: HomeAssistant, client: MagicMock, usage: FakeUsage
) -> None:
    usage.daily[("GAS", _day(2))] = (10.0, 60.0)
    usage.hh[("ELECTRICITY", _day(2))] = (1.0, 25.0)
    usage.daily[("ELECTRICITY", _day(2))] = (1.0, 25.0)
    await async_import_usage(hass, client, ACCOUNT_ID, _day(2).date(), NOW)

    # A day later: gas's half-hourly values for 3 Jan have arrived, plus new data on 5 Jan.
    usage.hh[("GAS", _day(2) + timedelta(hours=6))] = (4.0, 24.0)
    usage.hh[("GAS", _day(2) + timedelta(hours=7))] = (6.0, 36.0)
    usage.hh[("ELECTRICITY", _day(0) + timedelta(hours=2))] = (2.0, 50.0)
    usage.calls.clear()
    await async_wait_recording_done(hass)
    await async_import_usage(hass, client, ACCOUNT_ID, _day(2).date(), NOW + DAY)

    stats = await _stats(hass, ELEC, GAS)
    gas = _by_hour(stats[GAS])
    # The daily lump at midnight is replaced by the real hours.
    assert gas[_day(2)] == (0.0, 0.0)
    assert gas[_day(2) + timedelta(hours=6)] == (4.0, 4.0)
    assert gas[_day(2) + timedelta(hours=7)] == (6.0, 10.0)
    elec = _by_hour(stats[ELEC])
    assert elec[_day(2)] == (1.0, 1.0)
    assert elec[_day(0) + timedelta(hours=2)] == (2.0, 3.0)
    # Sums never go backwards.
    sums = [total for _, (_, total) in sorted(elec.items())]
    assert sums == sorted(sums)


async def test_later_import_starts_from_the_window_with_the_stored_sum(
    hass: HomeAssistant, client: MagicMock, usage: FakeUsage
) -> None:
    old = _day(20)
    usage.daily[("ELECTRICITY", old)] = (5.0, 125.0)
    usage.daily[("GAS", old)] = (7.0, 42.0)
    usage.hh[("ELECTRICITY", _day(0) + timedelta(hours=1))] = (1.0, 25.0)
    usage.hh[("GAS", _day(0) + timedelta(hours=1))] = (2.0, 12.0)
    await async_import_usage(hass, client, ACCOUNT_ID, old.date(), NOW)

    later = NOW + 2 * DAY
    await async_wait_recording_done(hass)  # imports are hours apart in practice
    usage.hh[("ELECTRICITY", _day(-1) + timedelta(hours=1))] = (1.0, 25.0)
    usage.hh[("GAS", _day(-1) + timedelta(hours=1))] = (2.0, 12.0)
    usage.calls.clear()
    await async_import_usage(hass, client, ACCOUNT_ID, old.date(), later)

    # Only the last week is re-fetched: one DAY request and 8 HH requests.
    (day_call,) = [c for c in usage.calls if c[2] is Granularity.DAY]
    assert day_call[0].astimezone(UTC) == _day(-2) - 7 * DAY
    assert len(usage.calls) == 9
    stats = await _stats(hass, ELEC, GAS)
    assert _by_hour(stats[ELEC])[_day(-1) + timedelta(hours=1)] == (1.0, 7.0)
    assert _by_hour(stats[GAS])[_day(-1) + timedelta(hours=1)] == (2.0, 11.0)


async def test_backfill_is_capped(hass: HomeAssistant, client: MagicMock, usage: FakeUsage) -> None:
    usage.daily[("ELECTRICITY", _day(1))] = (1.0, 25.0)
    await async_import_usage(hass, client, ACCOUNT_ID, None, NOW)
    (day_call,) = [c for c in usage.calls if c[2] is Granularity.DAY]
    assert day_call[0].astimezone(UTC) == _day(BACKFILL_DAYS)
    assert day_call[1] - day_call[0] <= timedelta(days=60)
    stats = await _stats(hass, ELEC, GAS)
    assert GAS not in stats  # no data, no statistic


async def test_long_gap_continues_from_the_last_sum(hass: HomeAssistant, client: MagicMock, usage: FakeUsage) -> None:
    usage.daily[("ELECTRICITY", _day(1))] = (3.0, 75.0)
    usage.daily[("GAS", _day(1))] = (1.0, 6.0)
    await async_import_usage(hass, client, ACCOUNT_ID, _day(1).date(), NOW)

    # Home Assistant was off for longer than the back-fill period (and it's still GMT).
    later = NOW + timedelta(days=70)
    await async_wait_recording_done(hass)
    new_day = _day(-70)
    usage.daily[("ELECTRICITY", new_day)] = (1.0, 25.0)
    usage.daily[("GAS", new_day)] = (1.0, 6.0)
    await async_import_usage(hass, client, ACCOUNT_ID, _day(1).date(), later)

    await async_wait_recording_done(hass)
    stats = await get_instance(hass).async_add_executor_job(
        statistics_during_period, hass, new_day - DAY, None, {ELEC}, "hour", None, {"state", "sum"}
    )
    assert _by_hour(stats[ELEC])[new_day] == (1.0, 4.0)


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_coordinator_imports_every_six_hours(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    first = mock_client.energy_usage.await_count
    assert first > 0
    assert coordinator.last_usage_import == NOW

    freezer.tick(timedelta(hours=1))
    await coordinator.async_refresh()
    assert mock_client.energy_usage.await_count == first  # not due yet

    freezer.tick(timedelta(hours=5))
    await coordinator.async_refresh()
    assert mock_client.energy_usage.await_count > first


async def test_usage_failure_doesnt_fail_the_poll(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    mock_client.energy_usage.side_effect = ApiError("boom", code="999")
    await _setup(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    assert coordinator.last_update_success
    assert coordinator.last_usage_import is None

    # Retried on the very next poll rather than in six hours.
    mock_client.energy_usage.side_effect = None
    mock_client.energy_usage.return_value = []
    freezer.tick(timedelta(hours=1))
    await coordinator.async_refresh()
    assert coordinator.last_usage_import == NOW + timedelta(hours=1)


async def test_lost_session_during_usage_relogs_in_once(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    mock_client.energy_usage.side_effect = [NotLoggedInError("expired"), *([[]] * 20)]
    await _setup(hass, mock_config_entry)
    assert mock_config_entry.runtime_data.last_update_success
    assert mock_client.login.await_count == 2
