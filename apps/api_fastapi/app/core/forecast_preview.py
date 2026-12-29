"""Pure cached forecast preview transformation; no access decisions or provider I/O."""

from app.core.models import ForecastEntry


def locked_free_forecast_estimate(forecast: ForecastEntry) -> ForecastEntry:
    """Preserve the existing estimate contract without mutating the cached entry."""
    wave_height = (
        forecast.wave_height_m
        if forecast.wave_height_m is not None
        else (
            (forecast.wave_height_min_m + forecast.wave_height_max_m) / 2
            if forecast.wave_height_min_m is not None
            and forecast.wave_height_max_m is not None
            else forecast.wave_height_max_m or forecast.wave_height_min_m or 0.0
        )
    )
    wave_min = max(0.0, round(wave_height - 0.1, 1))
    wave_max = round(wave_height + 0.1, 1)
    return forecast.model_copy(
        update={
            "wave_height_m": None,
            "wave_height_min_m": wave_min,
            "wave_height_max_m": wave_max,
            "period_s": None,
            "wind_kts": None,
            "wind_kts_min": None,
            "wind_kts_max": None,
            "swell_wave_height_m": None,
            "wind_wave_height_m": None,
            "sea_surface_temperature_c": None,
            "confidence": "estimated",
            "confidence_note": (
                "Estimated from cached marine forecast data. "
                "Premium unlocks fresher live wave, wind, period, tide, and water data."
            ),
        }
    )
