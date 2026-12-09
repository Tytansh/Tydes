"""Isolated real-Postgres workload; synthetic providers, no network push.

Not a production capacity certification. Runs only against the disposable
TYDES_TEST_POSTGRES_URL service, using the existing private-schema fixture.
"""
from datetime import datetime, timedelta, timezone
import json
import time
from zoneinfo import ZoneInfo

from app.core.alert_scheduler import run_alert_evaluations, alert_configuration
from app.core.models import Alert, User, TideForecast, TideEvent
from app.integrations.weather_providers.open_meteo import spot_timezone_name
from test_alert_policy import subject, alert
from test_push_repository_postgres import pg_push


def test_one_thousand_independent_accounts_share_provider_snapshots(pg_push, subject, monkeypatch, record_property):
    env = pg_push
    spot = subject.spots[0].model_copy(update={"id": "spot_one"})
    subject.spots = [spot]
    subject.postgres_planning = env.planning
    users, alerts = [], []
    for index in range(1000):
        user = User.model_validate(env.owner.model_dump() | {
            "id": f"load_owner_{index:04}", "email": f"load{index}@example.com", "premium": False})
        users.append(user)
        row = alert(subject, f"load_alert_{index:04}", spot=spot.id, owner=user.id)
        row.tide_enabled, row.tide_type, row.tide_offset_hours = True, "high", 0
        alerts.append(row)
    with env.connect() as c:
        c.execute("CREATE INDEX load_auth_owner_idx ON auth_accounts ((user_payload->>'id'))")
        c.cursor().executemany("INSERT INTO auth_accounts(email,user_payload) VALUES(%s,%s)",
                              [(u.email, env.jsonb(u.model_dump(mode="json"))) for u in users])
        c.cursor().executemany("INSERT INTO planning_alerts(id,user_id,payload) VALUES(%s,%s,%s)",
                              [(a.id, a.user_id, env.jsonb(a.model_dump(mode="json"))) for a in alerts])
        c.cursor().executemany("INSERT INTO alert_evaluation_jobs(alert_id,user_id,configuration,next_due_at) VALUES(%s,%s,%s,%s)",
                              [(a.id, a.user_id, alert_configuration(a), datetime.now(timezone.utc) - timedelta(minutes=1)) for a in alerts])
        c.execute("UPDATE alert_scheduler_bootstrap SET completed=TRUE")

    def current_user(identifier):
        with env.connect() as c:
            row = c.execute("SELECT user_payload FROM auth_accounts WHERE user_payload->>'id'=%s", (identifier,)).fetchone()
        return User.model_validate(row["user_payload"]) if row else None
    monkeypatch.setattr(subject, "get_auth_user_by_id", current_user)
    # Fail with an explicit isolated traceback if the harness is missing any
    # production account/transaction setup, before the worker sanitizes errors.
    with subject._alert_scope(users[0].id) as (owned_alerts, current):
        assert current.id == users[0].id and len(owned_alerts) == 1
    original = subject.weather_provider.fetch_spot_detail
    provider_calls = []
    def forecast(*args, **kwargs):
        provider_calls.append("forecast")
        time.sleep(.01)  # Deliberate synthetic latency, not a real provider.
        result = original(*args, **kwargs)
        base = result.hours[0]
        result.hours = [base.model_copy(update={
            "time": base.time + timedelta(hours=index),
            "local_date": (base.time + timedelta(hours=index)).astimezone(ZoneInfo(spot_timezone_name(spot))).date(),
        }) for index in range(120)]
        return result
    def tides(spot, day, **kwargs):
        provider_calls.append("tides")
        time.sleep(.01)
        now = datetime.now(timezone.utc)
        return TideForecast(spot_id=spot.id, available=True, source="synthetic-load-fixture", events=[
            TideEvent(type="high", time=now, height_m=1.0, local_date=day, local_time="12:00"),
        ])
    monkeypatch.setattr(subject.weather_provider, "fetch_spot_detail", forecast)
    monkeypatch.setattr(subject.tide_provider, "fetch_spot_tides", tides)
    monkeypatch.setenv("ALERT_EVALUATION_SHARED_SNAPSHOTS_ENABLED", "false")
    baseline = run_alert_evaluations(subject, force=True)
    assert baseline.completed == 1 and baseline.provider_operations_reserved == 8
    with env.connect() as c:
        c.execute("UPDATE alert_evaluation_jobs SET next_due_at=NOW()-INTERVAL '1 minute',baseline_at=NULL,last_status=NULL")
    provider_calls.clear()
    monkeypatch.setenv("ALERT_EVALUATION_SHARED_SNAPSHOTS_ENABLED", "true")
    monkeypatch.setenv("ALERT_EVALUATION_MAX_JOBS_PER_RUN", "200")
    runs = []
    started = time.perf_counter()
    for _ in range(20):
        run = run_alert_evaluations(subject, force=True)
        runs.append(run)
        assert run.claimed <= 200 and run.provider_operations_reserved <= 8 and run.failed == 0
        if sum(item.completed for item in runs) == 1000:
            break
    elapsed = time.perf_counter() - started
    assert sum(item.completed for item in runs) == 1000
    assert provider_calls.count("forecast") == provider_calls.count("tides") == len(runs)
    with env.connect() as c:
        baseline_count = c.execute("SELECT COUNT(*) AS count FROM alert_evaluation_jobs WHERE baseline_at IS NOT NULL").fetchone()["count"]
        assert c.execute("SELECT COUNT(*) AS count FROM planning_alerts WHERE payload->>'last_evaluated_at' IS NOT NULL").fetchone()["count"] == 1000
        assert c.execute("SELECT COUNT(*) AS count FROM alert_evaluation_jobs WHERE lease_token IS NOT NULL").fetchone()["count"] == 0
        assert c.execute("SELECT COUNT(*) AS count FROM alert_notification_outbox").fetchone()["count"] == 0
    metrics = {"accounts": 1000, "spots": 1,
        "synthetic_provider_latency_ms": 10, "forecast_hours_per_snapshot": 120,
        "baseline_completed_first_run": baseline.completed,
        "shared_runs": len(runs), "shared_first_run_completed": runs[0].completed,
        "provider_loader_calls": len(provider_calls), "elapsed_seconds_without_loop_sleeps": round(elapsed, 3),
        "reserved_operations": sum(item.provider_operations_reserved for item in runs),
        "usable_baselines": baseline_count, "real_provider_calls": 0, "pushes_sent": 0}
    record_property("alert_shared_workload", json.dumps(metrics))
    print("ALERT_SHARED_WORKLOAD=" + json.dumps(metrics, sort_keys=True))


def test_shared_spot_filter_keeps_canary_scope_before_limit(pg_push, monkeypatch):
    env = pg_push
    for index, user in enumerate([env.other, env.other, env.owner]):
        row = Alert(id=f"filtered_{index}", user_id=user.id, spot_id="spot_one", next_check_at=datetime.now(timezone.utc)-timedelta(minutes=1))
        env.planning.save_alert(row)
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "canary")
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", env.owner.id)
    claims = env.planning.claim_due_alerts(limit=1, spot_ids={"spot_one"})
    assert len(claims) == 1 and claims[0].user_id == env.owner.id
    assert env.planning.claim_due_alerts(spot_ids=set()) == []
    with env.connect() as c:
        assert c.execute("SELECT COUNT(*) AS count FROM alert_evaluation_jobs WHERE user_id=%s AND lease_token IS NOT NULL", (env.other.id,)).fetchone()["count"] == 0
