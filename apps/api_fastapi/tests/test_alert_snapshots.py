from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.core.alert_snapshots import AlertForecastSnapshots, AlertProviderBudgetExhausted, AlertSnapshotUnavailable
from test_alert_policy import subject, account, alert


def test_reuse_has_no_extra_loader_call_and_returns_isolated_copies():
    cache = AlertForecastSnapshots(8)
    calls = []
    def load():
        calls.append(1)
        return SimpleNamespace(spot_id="a", values=[1])
    first = cache.forecast("a", load)
    first.values.append(999)
    second = cache.forecast("a", load)
    assert second.values == [1] and calls == [1]
    assert cache.reserved == 4 and cache.remaining == 4 and cache.reused == 1


def test_cold_spots_and_tide_days_share_one_hard_operation_budget():
    cache = AlertForecastSnapshots(8)
    cache.forecast("a", lambda: SimpleNamespace(spot_id="a"))
    cache.tides("a", date(2030, 1, 1), lambda: SimpleNamespace(spot_id="a"))
    with pytest.raises(AlertProviderBudgetExhausted):
        cache.tides("a", date(2030, 1, 2), lambda: pytest.fail("must not call provider"))
    with pytest.raises(AlertProviderBudgetExhausted):
        cache.forecast("b", lambda: pytest.fail("must not call provider"))
    assert cache.reserved == 8 and cache.remaining == 0


def test_provider_failure_is_bounded_and_not_retried_for_every_user():
    cache = AlertForecastSnapshots(8)
    def failed():
        raise ValueError("synthetic failure")
    with pytest.raises(ValueError):
        cache.forecast("a", failed)
    with pytest.raises(AlertSnapshotUnavailable):
        cache.forecast("a", lambda: pytest.fail("must not retry per user"))
    assert cache.reserved == 4 and cache.spot_ids == {"a"}


def test_mismatched_spot_data_never_enters_cache():
    cache = AlertForecastSnapshots(8)
    with pytest.raises(AlertSnapshotUnavailable):
        cache.forecast("a", lambda: SimpleNamespace(spot_id="b"))
    assert not cache._values and cache.reserved == 4


def test_snapshot_lifetime_is_one_run():
    first = AlertForecastSnapshots(8)
    first.forecast("a", lambda: SimpleNamespace(spot_id="a"))
    second = AlertForecastSnapshots(8)
    assert second.spot_ids == set() and second.reserved == 0


def test_warm_snapshot_does_not_grant_another_accounts_spot_access(subject):
    cache = AlertForecastSnapshots(8)
    spot = subject.spots[0].id
    assert subject.get_detailed_forecast(spot, snapshots=cache).available
    account(subject, id="other", email="other@example.com", free_live_spot_id=subject.spots[1].id)
    assert not subject.get_detailed_forecast(spot, snapshots=cache).available
    assert cache.reused == 0 and len(subject.calls) == 1


def test_each_alert_applies_its_own_threshold_to_the_shared_snapshot(subject):
    cache = AlertForecastSnapshots(8)
    first, second = alert(subject, "first"), alert(subject, "second")
    second.min_wave_height_m = 99
    subject._evaluate_alert(first, snapshots=cache)
    subject._evaluate_alert(second, snapshots=cache)
    assert first.status == "triggered" and second.status == "watching"
    assert len(subject.calls) == 1 and cache.reused == 1


def test_shared_snapshot_still_runs_current_hour_freshness_checks(subject):
    cache = AlertForecastSnapshots(8)
    spot = subject.spots[0]
    detail = subject.weather_provider.fetch_spot_detail(spot)
    detail.fetched_at = datetime.now(timezone.utc) - timedelta(days=3)
    cache.forecast(spot.id, lambda: detail)
    candidate = alert(subject)
    subject._evaluate_alert(candidate, snapshots=cache)
    assert candidate.status == "waiting" and candidate.last_triggered_at is None
