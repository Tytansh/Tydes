from datetime import date, datetime, timedelta, timezone

import pytest

from app.core.alert_current_hour import current_alert_hour
from app.core.models import DetailedForecastHour, DetailedSpotForecast


NOW = datetime(2026, 12, 1, 3, 30, tzinfo=timezone.utc)
DAY = date(2026, 12, 1)


def sample(**changes):
    hour = DetailedForecastHour(time=NOW.replace(minute=0), local_date=DAY,
        local_time="11:00", wave_height_m=1.2, wind_kts=5)
    return DetailedSpotForecast(spot_id="break", available=True, local_date=DAY,
        fetched_at=NOW - timedelta(hours=1), hours=[hour]).model_copy(update=changes)


def select(forecast):
    return current_alert_hour(forecast, spot_id="break", local_day=DAY, now=NOW,
                              max_snapshot_age=timedelta(hours=3))


def test_selects_only_containing_model_hour_from_full_five_day_chart():
    forecast = sample()
    current = forecast.hours[0]
    before = current.model_copy(update={"time": current.time - timedelta(hours=1), "wave_height_m": 6})
    after = current.model_copy(update={"time": current.time + timedelta(hours=1), "wind_kts": 0})
    assert select(forecast.model_copy(update={"hours": [before, current, after]})) == current


@pytest.mark.parametrize("changes", [
    {"available": False}, {"spot_id": "other"}, {"source": "seed"},
    {"local_date": DAY - timedelta(days=1)}, {"fetched_at": None},
    {"fetched_at": NOW.replace(tzinfo=None)},
    {"fetched_at": NOW - timedelta(hours=3, seconds=1)},
    {"fetched_at": NOW + timedelta(minutes=2)}, {"hours": []},
])
def test_untrusted_or_stale_model_snapshot_has_no_current_hour(changes):
    assert select(sample(**changes)) is None


@pytest.mark.parametrize("changes", [
    {"time": NOW.replace(tzinfo=None)}, {"time": NOW + timedelta(seconds=1)},
    {"time": NOW - timedelta(hours=1)}, {"local_date": DAY + timedelta(days=1)},
])
def test_future_expired_naive_and_mismatched_hours_are_rejected(changes):
    forecast = sample()
    assert select(forecast.model_copy(update={"hours": [forecast.hours[0].model_copy(update=changes)]})) is None


def test_conflicting_duplicate_current_hours_are_not_combined():
    forecast = sample()
    assert select(forecast.model_copy(update={"hours": forecast.hours * 2})) is None


def test_absolute_model_time_is_correct_with_half_hour_timezone_offset():
    forecast = sample()
    hour = forecast.hours[0].model_copy(update={"time": forecast.hours[0].time.astimezone(timezone(timedelta(hours=10, minutes=30)))})
    assert select(forecast.model_copy(update={"hours": [hour]})) == hour
