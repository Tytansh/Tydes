"""Characterize the extracted recommender; no live forecast/provider calls."""
from datetime import date, datetime, timedelta, timezone
import json
import os
import subprocess
import sys
from threading import Barrier, Lock
from types import SimpleNamespace

import pytest

from app.core.models import ForecastEntry, NextSwellRecommendation, Spot
from app.core.next_swell import CACHE_MAX_AGE, CURATED_SPOT_IDS, RETRY_MAX_AGE, recommend_next_swell, score_forecast

NOW = datetime(2026,12,24,12,tzinfo=timezone.utc)


def spot(identifier='fixture'):
    return Spot(id=identifier,name='Fixture break',country='Indonesia',region='Bali',area='Uluwatu',
        latitude=-8.8,longitude=115.1,difficulty='advanced',best_months=['Dec'],
        wave_height_m=1,water_temp_c=28,image_url='',summary='Synthetic only')


def forecast(**changes):
    fields = dict(id='fixture_forecast',spot_id='fixture',day=date(2026,12,26),
        wave_height_m=2.4,swell_wave_height_m=2.1,period_s=14,wind_kts=8,
        quality='epic',source='synthetic',confidence='live')
    return ForecastEntry(**dict(fields,**changes))


@pytest.mark.parametrize('change',[
    {'confidence':'estimated'}, {'quality':'poor'}, {'quality':'fair'},
    {'wave_height_m':1.19}, {'swell_wave_height_m':0.89}, {'period_s':9},
    {'wind_kts':22.1}, {'wind_kts':None}, {'period_s':None},
    {'wave_height_m':None,'swell_wave_height_m':None},
])
def test_existing_qualification_thresholds_are_preserved(change):
    assert score_forecast(spot(),forecast(**change),NOW) is None


def test_scoring_weights_season_and_boundary_values_are_preserved():
    assert score_forecast(spot(),forecast(),NOW) == 9.27
    assert score_forecast(spot(),forecast(quality='good'),NOW) == 8.27
    assert score_forecast(spot(),forecast(),NOW.replace(month=1)) == 8.87
    boundary = forecast(wave_height_m=1.2,swell_wave_height_m=0.9,period_s=10,wind_kts=22,quality='good')
    assert score_forecast(spot(),boundary,NOW) == 4.55
    assert score_forecast(spot(),forecast(wind_kts=0),NOW) is not None


def test_existing_missing_height_fallbacks_and_scoring_caps_are_preserved():
    assert score_forecast(spot(),forecast(wave_height_m=None),NOW) == score_forecast(
        spot(),forecast(wave_height_m=2.1),NOW)
    assert score_forecast(spot(),forecast(swell_wave_height_m=None),NOW) == score_forecast(
        spot(),forecast(swell_wave_height_m=2.4),NOW)
    assert score_forecast(spot(),forecast(period_s=18),NOW) == score_forecast(
        spot(),forecast(period_s=30),NOW)
    assert round(score_forecast(spot(),forecast(wave_height_m=4),NOW)
        -score_forecast(spot(),forecast(wave_height_m=5),NOW),3) == 0.8


def test_recommendation_payload_keeps_best_destination_and_disclaimer():
    first, best = spot('first'), spot('best')
    checked = []
    def load(candidate,*,max_cache_age):
        checked.append((candidate.id,max_cache_age))
        return [forecast(spot_id=candidate.id,quality='epic' if candidate.id=='best' else 'good')]
    result = recommend_next_swell([first,best],load,now=NOW)
    assert result.model_dump(mode='json',exclude={'picks'}) == NextSwellRecommendation(
        available=True,spot_id='best',spot_name='Fixture break',destination='Uluwatu, Indonesia',
        country='Indonesia',region='Bali',area='Uluwatu',best_day=date(2026,12,26),
        wave_height_m=2.4,swell_height_m=2.1,period_s=14,wind_kts=8,quality='epic',
        source='synthetic',confidence='live',updated_at=NOW,
        watch_group='bali',summary='Long-period swell with lighter wind.',
    ).model_dump(mode='json',exclude={'picks'})
    assert len(result.picks) == 2
    assert sorted(checked) == [('best',CACHE_MAX_AGE),('first',CACHE_MAX_AGE)]


def test_provider_failure_does_not_hide_other_spots_or_log_exception_contents(caplog):
    def load(candidate,*,max_cache_age):
        if candidate.id == 'failed':
            raise RuntimeError('PRIVATE_PROVIDER_VALUE_MUST_NOT_LOG')
        return [forecast(spot_id=candidate.id)]
    result = recommend_next_swell([spot('failed'),spot('working')],load,now=NOW)
    assert result.available and result.spot_id == 'working'
    assert 'RuntimeError' in caplog.text
    assert 'PRIVATE_PROVIDER_VALUE' not in caplog.text


@pytest.mark.parametrize('kind',['empty','estimated','weak','failed'])
def test_no_qualified_data_returns_existing_unavailable_payload(kind):
    def load(candidate,*,max_cache_age):
        if kind == 'failed': raise RuntimeError('Synthetic outage')
        return [] if kind == 'empty' else [forecast(
            confidence='estimated' if kind=='estimated' else 'live',
            quality='fair' if kind=='weak' else 'epic')]
    result = recommend_next_swell([spot()],load,now=NOW)
    assert not result.available and result.updated_at == NOW
    assert result.spot_id is None
    assert result.summary == 'No travel-worthy swell stands out in the next five days.'


def test_empty_candidate_catalogue_needs_no_loader_or_executor(monkeypatch):
    import app.core.next_swell as component
    def forbidden(*_,**kw): pytest.fail('Empty catalogue cannot start workers or fetch')
    monkeypatch.setattr(component,'ThreadPoolExecutor',forbidden)
    assert not recommend_next_swell([],forbidden,now=NOW).available


def test_provider_concurrency_stays_bounded_at_five():
    lock, barrier = Lock(), Barrier(5,timeout=10)
    active, peak, calls = 0, 0, []
    def load(candidate,*,max_cache_age):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(active,peak)
            calls.append(candidate.id)
        try:
            barrier.wait()
            return [forecast(spot_id=candidate.id)]
        finally:
            with lock: active -= 1
    assert recommend_next_swell([spot(str(i)) for i in range(10)],load,now=NOW).available
    assert peak == 5 and active == 0 and len(set(calls)) == 10


@pytest.mark.parametrize(('available','age','cached'),[
    (True,timedelta(hours=6),True), (True,timedelta(hours=6,microseconds=1),False),
    (False,timedelta(minutes=30),True), (False,timedelta(minutes=30,microseconds=1),False),
])
def test_store_adapter_preserves_positive_and_negative_cache_windows(monkeypatch,available,age,cached):
    import app.core.store as store_module
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None): return NOW
    monkeypatch.setattr(store_module,'datetime',Clock)
    store = object.__new__(store_module.DemoStore)
    previous = NextSwellRecommendation(available=available,updated_at=NOW-age)
    store._next_swell_cache = (NOW-age,previous)
    calls = []
    store.get_spot = lambda identifier: spot(identifier) if identifier==CURATED_SPOT_IDS[0] else None
    def load(candidate,*,max_cache_age):
        calls.append((candidate.id,max_cache_age))
        return [forecast(spot_id=candidate.id)]
    store.weather_provider = SimpleNamespace(fetch_spot_forecast=load)
    result = store.get_next_swell()
    assert (result is previous) is cached
    assert len(calls) == (0 if cached else 1)
    assert store._next_swell_cache[1] is result
    assert store_module.NEXT_SWELL_CACHE_MAX_AGE == CACHE_MAX_AGE
    assert store_module.NEXT_SWELL_RETRY_MAX_AGE == RETRY_MAX_AGE
    assert store_module._next_swell_score is score_forecast


def test_component_import_cannot_initialize_global_store_or_provider_clients():
    code = """import json,sys
import app.core.next_swell
print(json.dumps({name: name in sys.modules for name in (
    'app.core.store', 'app.core.postgres_auth', 'psycopg',
    'app.integrations.weather_providers.open_meteo')}))
"""
    env = dict(os.environ,DATABASE_URL='postgresql://never-connect.invalid/unused')
    result = subprocess.run([sys.executable,'-c',code],env=env,capture_output=True,text=True,timeout=10)
    assert result.returncode == 0
    assert not any(json.loads(result.stdout).values())


def test_store_adapter_caches_unavailable_when_no_curated_spot_exists():
    from app.core.store import DemoStore
    store = object.__new__(DemoStore)
    store._next_swell_cache = None
    store.get_spot = lambda _: None
    def forbidden(*_,**kw): pytest.fail('No spot means no provider fetch')
    store.weather_provider = SimpleNamespace(fetch_spot_forecast=forbidden)
    result = store.get_next_swell()
    assert not result.available
    assert store._next_swell_cache[1] is result


def test_watched_pool_has_three_per_group_without_more_than_nine_loads():
    from app.core.models import build_seed
    catalogue = {candidate.id:candidate for candidate in build_seed()['spots']}
    candidates = [catalogue[identifier] for identifier in CURATED_SPOT_IDS]
    calls = []
    def load(candidate,*,max_cache_age):
        calls.append(candidate.id)
        return [forecast(spot_id=candidate.id)]
    result = recommend_next_swell(candidates,load,now=NOW)
    assert len(calls) == len(set(calls)) == 9
    assert {group:sum(p.watch_group==group for p in result.picks)
        for group in ('bali','australia','elsewhere')} == {'bali':3,'australia':3,'elsewhere':3}
    assert result.spot_id == result.picks[0].spot_id  # old client still works


def test_one_best_day_per_spot_and_ties_do_not_depend_on_thread_completion():
    def load(candidate,*,max_cache_age):
        return [forecast(spot_id=candidate.id,day=date(2026,12,27)),
                forecast(spot_id=candidate.id,day=date(2026,12,26)),
                forecast(spot_id=candidate.id,confidence='estimated',quality='epic')]
    result = recommend_next_swell([spot('b'),spot('a')],load,now=NOW)
    assert [p.spot_id for p in result.picks] == ['a','b']
    assert all(p.best_day == date(2026,12,26) for p in result.picks)


def test_openapi_documents_bounded_watch_picks_for_release_verification():
    from app.main import app
    schemas = app.openapi()['components']['schemas']
    assert schemas['NextSwellRecommendation']['properties']['picks']['maxItems'] == 9
    assert set(schemas['SwellWatchPick']['properties']['watch_group']['anyOf'][0]['enum']) == {'bali','australia','elsewhere'}
