"""Travel-swell ranking, independent of account state, storage and live clients.

The caller supplies the candidate spots, forecast loader and current time. The
store owns its existing cache; this component neither persists state nor creates
provider clients. Keep thresholds and the bounded provider concurrency unchanged.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
import logging
from typing import Protocol

from app.core.models import ForecastEntry, NextSwellRecommendation, Spot

logger = logging.getLogger(__name__)

CACHE_MAX_AGE = timedelta(hours=6)
RETRY_MAX_AGE = timedelta(minutes=30)
CURATED_SPOT_IDS = (
    # Southeast Asia and Taiwan.
    "spot_uluwatu_peak", "spot_desert_point", "spot_siargao",
    "spot_jinzun_harbor", "spot_main_point",
    # Australia's strongest, most travel-relevant surf regions.
    "spot_snapper", "spot_lennox", "spot_bells", "spot_surfers_point",
)


class ForecastLoader(Protocol):
    def __call__(self, spot: Spot, *, max_cache_age: timedelta) -> list[ForecastEntry]: ...


def score_forecast(spot: Spot, forecast: ForecastEntry, now: datetime) -> float | None:
    wave_height = forecast.wave_height_m or forecast.swell_wave_height_m or 0.0
    swell_height = forecast.swell_wave_height_m or wave_height
    period = forecast.period_s or 0
    wind = forecast.wind_kts if forecast.wind_kts is not None else 99.0
    if (
        forecast.confidence != "live"
        or forecast.quality not in {"good", "epic"}
        or wave_height < 1.2
        or swell_height < 0.9
        or period < 10
        or wind > 22
    ):
        return None
    quality_score = 3.0 if forecast.quality == "epic" else 2.0
    wave_score = min(wave_height, 3.5) * 0.8
    swell_score = min(swell_height, 3.0) * 0.7
    period_score = min(max(period - 8, 0), 10) * 0.28
    wind_score = max(0.0, 18 - wind) * 0.08
    season_score = 0.4 if now.strftime("%b") in spot.best_months else 0.0
    oversized_penalty = max(0.0, wave_height - 4.0) * 0.8
    return round(quality_score + wave_score + swell_score + period_score
                 + wind_score + season_score - oversized_penalty, 3)


def recommend_next_swell(
    candidates: list[Spot], load_forecast: ForecastLoader, *, now: datetime,
) -> NextSwellRecommendation:
    ranked: list[tuple[float, Spot, ForecastEntry]] = []
    # A missing/filtered catalogue is an unavailable recommendation, not an
    # attempt to construct ThreadPoolExecutor(max_workers=0).
    if candidates:
        with ThreadPoolExecutor(max_workers=min(5, len(candidates))) as executor:
            futures = {
                executor.submit(load_forecast, spot, max_cache_age=CACHE_MAX_AGE): spot
                for spot in candidates
            }
            for future in as_completed(futures):
                spot = futures[future]
                try:
                    forecasts = future.result()
                except Exception as error:
                    logger.warning("Next-swell forecast unavailable for %s (%s)",
                                   spot.id, type(error).__name__)
                    continue
                for forecast in forecasts:
                    score = score_forecast(spot, forecast, now)
                    if score is not None:
                        ranked.append((score, spot, forecast))
    if not ranked:
        return NextSwellRecommendation(
            available=False, updated_at=now,
            summary="No travel-worthy swell stands out in the next five days.",
        )
    _, spot, forecast = max(ranked, key=lambda item: item[0])
    wave_height = forecast.wave_height_m or forecast.swell_wave_height_m or 0.0
    swell_height = forecast.swell_wave_height_m or wave_height
    period = forecast.period_s or 0
    wind = forecast.wind_kts or 0.0
    return NextSwellRecommendation(
        available=True, spot_id=spot.id, spot_name=spot.name,
        destination=f"{spot.area}, {spot.country}", country=spot.country,
        region=spot.region, area=spot.area, best_day=forecast.day,
        wave_height_m=round(wave_height, 1), swell_height_m=round(swell_height, 1),
        period_s=period, wind_kts=round(wind, 1), quality=forecast.quality,
        source=forecast.source, confidence=forecast.confidence, updated_at=now,
        summary=(f"{spot.name} has the strongest travel signal in the next five days: "
                 f"{swell_height:.1f}m swell at {period}s with {wind:.1f}kt wind."),
    )
