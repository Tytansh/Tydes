"""Select current model data, never a daily maximum or a future surf window."""
from __future__ import annotations

from datetime import date, datetime, timedelta

from app.core.models import DetailedForecastHour, DetailedSpotForecast


def current_alert_hour(
    forecast: DetailedSpotForecast,
    *,
    spot_id: str,
    local_day: date,
    now: datetime,
    max_snapshot_age: timedelta,
) -> DetailedForecastHour | None:
    if (not isinstance(forecast, DetailedSpotForecast) or not forecast.available
            or forecast.spot_id != spot_id or forecast.source != "open-meteo"
            or forecast.local_date != local_day or forecast.fetched_at is None
            or forecast.fetched_at.utcoffset() is None or now.utcoffset() is None
            or not -timedelta(minutes=1) <= now - forecast.fetched_at <= max_snapshot_age):
        return None
    candidates = [hour for hour in forecast.hours
                  if hour.time.utcoffset() is not None and hour.local_date == local_day
                  and timedelta(0) <= now - hour.time < timedelta(hours=1)]
    # Duplicate/conflicting current rows are not evidence of current conditions.
    # In particular, do not combine a wave value from one hour with wind from
    # another merely because both appear somewhere in today's model.
    return candidates[0] if len(candidates) == 1 else None
