"""Characterization tests: synthetic forecasts only, no provider/network access."""
from datetime import date
import subprocess
import sys

import pytest

from app.core.forecast_preview import locked_free_forecast_estimate
from app.core.models import ForecastEntry


def entry(**changes):
    values = dict(id="fixture", spot_id="synthetic", day=date(2026, 12, 24),
                  quality="good", source="cached-fixture", confidence="live",
                  period_s=12, wind_kts=8, wind_kts_min=6, wind_kts_max=10,
                  swell_wave_height_m=1.5, wind_wave_height_m=0.4,
                  sea_surface_temperature_c=27, wave_direction_deg=180,
                  swell_wave_direction_deg=190)
    return ForecastEntry(**(values | changes))


@pytest.mark.parametrize("changes,bounds", [
    ({"wave_height_m": 2.0, "wave_height_min_m": 1, "wave_height_max_m": 3}, (1.9, 2.1)),
    ({"wave_height_min_m": 1, "wave_height_max_m": 3}, (1.9, 2.1)),
    ({"wave_height_max_m": 1}, (0.9, 1.1)),
    ({"wave_height_min_m": 1}, (0.9, 1.1)),
    ({"wave_height_m": 0}, (0, 0.1)),
    ({}, (0, 0.1)),
])
def test_height_fallbacks_rounding_and_zero_are_unchanged(changes, bounds):
    result = locked_free_forecast_estimate(entry(**changes))
    assert (result.wave_height_min_m, result.wave_height_max_m) == bounds


def test_preview_removes_existing_restricted_fields_without_mutating_cache():
    original = entry(wave_height_m=2)
    before = original.model_dump()
    result = locked_free_forecast_estimate(original)
    assert result is not original and original.model_dump() == before
    cleared = {"wave_height_m", "period_s", "wind_kts", "wind_kts_min", "wind_kts_max",
               "swell_wave_height_m", "wind_wave_height_m", "sea_surface_temperature_c"}
    assert all(getattr(result, field) is None for field in cleared)
    assert result.confidence == "estimated"
    assert result.confidence_note == (
        "Estimated from cached marine forecast data. "
        "Premium unlocks fresher live wave, wind, period, tide, and water data."
    )
    changed = cleared | {"wave_height_min_m", "wave_height_max_m", "confidence", "confidence_note"}
    for field, value in before.items():
        if field not in changed:
            assert getattr(result, field) == value


def test_import_does_not_initialize_store_or_providers():
    subprocess.run([sys.executable, "-c", """
import sys
import app.core.forecast_preview
assert 'app.core.store' not in sys.modules
assert not any(k.startswith('app.integrations.') for k in sys.modules)
"""], check=True, timeout=15)
