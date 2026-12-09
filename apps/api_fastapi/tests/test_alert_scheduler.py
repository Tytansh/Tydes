"""Opt-in scheduling/outbox interleavings without real providers or recipients."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from threading import RLock

import pytest

from test_alert_policy import subject, account, alert
from app.core.alert_scheduler import alert_configuration, run_alert_evaluations
from app.core.models import Alert
from app.core.postgres_planning import PostgresPlanningRepository


class Rows:
    def __init__(self, rows=(), *, rowcount=0):
        self.rows = deepcopy(list(rows))
        self.rowcount = rowcount
    def fetchone(self): return self.rows[0] if self.rows else None
    def fetchall(self): return self.rows


class Database:
    def __init__(self):
        self.alerts, self.jobs, self.accounts, self.outbox = {}, {}, {}, {}
        self.checkpoint = {"last_alert_id": "", "completed": False}
        self.lock, self.active, self.queries = RLock(), False, []
        self.fail_outbox = False

    def connect(self):
        database = self
        class Connection:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            @contextmanager
            def transaction(self):
                with database.lock:
                    before = deepcopy((database.alerts, database.jobs, database.accounts, database.outbox, database.checkpoint))
                    database.active = True
                    try: yield
                    except BaseException:
                        database.alerts, database.jobs, database.accounts, database.outbox, database.checkpoint = before
                        raise
                    finally: database.active = False
            def execute(self, sql, params=()):
                with database.lock:
                    query = " ".join(sql.lower().split())
                    database.queries.append((query, deepcopy(params)))
                    return database.execute(query, params)
        return Connection()

    def execute(self, query, params):
        if "pg_advisory_xact_lock" in query: return Rows()
        if query.startswith("select last_alert_id"): return Rows([self.checkpoint])
        if query.startswith("update alert_scheduler_bootstrap"):
            self.checkpoint.update(last_alert_id=params[0], completed=params[1]); return Rows()
        if query.startswith("select payload from planning_alerts"):
            if "where id>" in query:
                return Rows([{"payload": row} for key, row in sorted(self.alerts.items()) if key > params[0]][:params[1]])
            return Rows({"payload": row} for row in self.alerts.values() if row["user_id"] == params[0])
        if query.startswith("insert into alert_evaluation_jobs"):
            identifier, owner, config, due = params
            previous = self.jobs.get(identifier)
            if previous is None or previous["configuration"] != config:
                self.jobs[identifier] = {"alert_id": identifier, "user_id": owner, "configuration": config,
                    "next_due_at": due, "lease_token": None, "leased_until": None, "baseline_at": None,
                    "last_status": None, "episode": previous["episode"] if previous else 0}
            return Rows()
        if query.startswith("select jobs.alert_id"):
            now, _, *rest = params
            position = 0
            allowed = None
            spots = None
            if "jobs.user_id=any(%s)" in query:
                allowed = set(rest[position]); position += 1
            if "alerts.payload->>'spot_id'=any(%s)" in query:
                spots = set(rest[position])
            limit = rest[-1]
            jobs = [row for row in self.jobs.values() if row["next_due_at"] <= now
                    and (allowed is None or row["user_id"] in allowed)
                    and (spots is None or self.alerts[row["alert_id"]]["spot_id"] in spots)
                    and (row["leased_until"] is None or row["leased_until"] <= now)
                    and self.alerts[row["alert_id"]]["enabled"]
                    and self.accounts.get(row["user_id"], {}).get("email_verified")
                    and not self.accounts[row["user_id"]]["banned"]]
            jobs.sort(key=lambda row: (row["next_due_at"], row["alert_id"]))
            return Rows(jobs[:limit])
        if query.startswith("select * from alert_evaluation_jobs"):
            identifier, owner, token, now = params
            row = self.jobs.get(identifier)
            return Rows([row] if row and row["user_id"] == owner and row["lease_token"] == token
                        and row["leased_until"] > now else [])
        if query.startswith("select user_payload from auth_accounts"):
            return Rows([{"user_payload": self.accounts[params[0]]}] if params[0] in self.accounts else [])
        if query.startswith("update alert_evaluation_jobs"):
            if query.startswith("update alert_evaluation_jobs set lease_token=%s"):
                token, until, identifier = params
                self.jobs[identifier].update(lease_token=token, leased_until=until)
            elif "baseline_at=coalesce" in query:
                due, now, status, episode, identifier, token = params
                row = self.jobs[identifier]
                if row["lease_token"] == token:
                    row.update(next_due_at=due, baseline_at=row["baseline_at"] or now, last_status=status,
                               episode=episode, lease_token=None, leased_until=None)
            else:
                due, identifier, owner, token = params
                row = self.jobs.get(identifier)
                if row and row["user_id"] == owner and row["lease_token"] == token:
                    row.update(next_due_at=due, lease_token=None, leased_until=None)
            return Rows()
        if query.startswith("update planning_alerts"):
            payload, identifier, owner = params
            if self.alerts.get(identifier, {}).get("user_id") == owner: self.alerts[identifier] = deepcopy(payload)
            return Rows()
        if query.startswith("insert into planning_alerts"):
            identifier, owner, payload = params
            self.alerts[identifier] = deepcopy(payload); return Rows([{"id": identifier}])
        if query.startswith("insert into alert_notification_outbox"):
            if self.fail_outbox: raise RuntimeError("synthetic outbox failure")
            identifier, alert_id, recipient, episode, payload, _ = params
            if sum(row["recipient_user_id"] == recipient and row["state"] == "pending" for row in self.outbox.values()) < 100:
                self.outbox.setdefault(identifier, {"id": identifier, "alert_id": alert_id,
                    "recipient_user_id": recipient, "episode": episode, "payload": deepcopy(payload),
                    "state": "pending", "created_at": datetime.now(timezone.utc)})
            return Rows()
        if query.startswith("update alert_notification_outbox"):
            for row in list(self.outbox.values())[:100]:
                if row["recipient_user_id"] == params[0] and row["state"] == "pending": row["state"] = "cancelled"
            return Rows()
        if query.startswith("delete from alert_notification_outbox"):
            cutoff, limit = params
            removed = []
            for identifier, row in self.outbox.items():
                user = self.accounts.get(row["recipient_user_id"])
                if row["created_at"] < cutoff or user is None or user["banned"] or not user["email_verified"]:
                    removed.append(identifier)
                    if len(removed) == limit: break
            for identifier in removed: del self.outbox[identifier]
            return Rows(rowcount=len(removed))
        raise AssertionError(f"Unexpected scheduler SQL: {query}")


@pytest.fixture
def scheduler(subject, monkeypatch):
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "public")
    database = Database()
    repository = object.__new__(PostgresPlanningRepository)
    repository._connect = database.connect
    repository._jsonb = lambda payload: payload
    subject.postgres_planning = repository
    owner = subject.user
    database.accounts[owner.id] = owner.model_dump(mode="json")
    row = alert(subject)
    database.alerts[row.id] = row.model_dump(mode="json")
    monkeypatch.delenv("ALERT_EVALUATION_ENABLED", raising=False)
    return subject, database, repository


def due(database):
    for row in database.jobs.values(): row["next_due_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)


def test_scheduler_off_by_default_and_json_never_fakes_delivery(scheduler):
    subject, database, _ = scheduler
    assert run_alert_evaluations(subject).claimed == 0
    assert database.queries == [] and subject.calls == []
    subject.postgres_planning = None
    assert run_alert_evaluations(subject, force=True).claimed == 0


def test_first_match_baseline_then_later_transition_enqueues_once(scheduler, monkeypatch):
    subject, database, _ = scheduler
    matches = {"value": True}
    original = subject.weather_provider.fetch_spot_forecast
    def forecast(*args, **kwargs):
        rows = original(*args, **kwargs)
        return rows if matches["value"] else [row.model_copy(update={"wave_height_m": 0}) for row in rows]
    monkeypatch.setattr(subject.weather_provider, "fetch_spot_forecast", forecast)
    assert run_alert_evaluations(subject, force=True).completed == 1
    assert database.jobs["a"]["last_status"] == "triggered" and database.outbox == {}
    due(database); run_alert_evaluations(subject, force=True)
    assert database.outbox == {}
    matches["value"] = False
    due(database); run_alert_evaluations(subject, force=True)
    assert database.jobs["a"]["last_status"] == "watching"
    matches["value"] = True
    due(database); run_alert_evaluations(subject, force=True)
    assert len(database.outbox) == 1
    event = next(iter(database.outbox.values()))
    assert event["recipient_user_id"] == subject.user.id and event["state"] == "pending"
    assert event["payload"]["type"] == "surf_alert" and database.jobs["a"]["episode"] == 1
    due(database); run_alert_evaluations(subject, force=True)
    assert len(database.outbox) == 1


def test_provider_io_has_no_database_locks_and_uses_existing_evaluator(scheduler, monkeypatch):
    subject, database, _ = scheduler
    original = subject.weather_provider.fetch_spot_forecast
    def checked(*args, **kwargs):
        assert not database.active
        return original(*args, **kwargs)
    monkeypatch.setattr(subject.weather_provider, "fetch_spot_forecast", checked)
    assert run_alert_evaluations(subject, force=True).completed == 1
    assert subject.calls == [("forecast", subject.spots[0].id)]


def test_missing_data_never_rearms_a_match_or_establishes_a_historical_baseline(scheduler, monkeypatch):
    subject, database, _ = scheduler
    missing = {"value": True}
    original = subject.weather_provider.fetch_spot_forecast
    def forecast(*args, **kwargs):
        rows = original(*args, **kwargs)
        return [row.model_copy(update={"confidence": "estimated", "source": "estimated"}) for row in rows] if missing["value"] else rows
    monkeypatch.setattr(subject.weather_provider, "fetch_spot_forecast", forecast)
    run_alert_evaluations(subject, force=True)
    assert database.jobs["a"]["baseline_at"] is None
    missing["value"] = False
    due(database); run_alert_evaluations(subject, force=True)
    assert database.jobs["a"]["last_status"] == "triggered" and database.outbox == {}
    missing["value"] = True
    due(database); run_alert_evaluations(subject, force=True)
    assert database.jobs["a"]["last_status"] == "triggered"
    missing["value"] = False
    due(database); run_alert_evaluations(subject, force=True)
    assert database.outbox == {}


def test_evaluation_does_not_rewrite_account_security_or_billing_fields(scheduler):
    subject, database, _ = scheduler
    before = deepcopy(database.accounts)
    run_alert_evaluations(subject, force=True)
    assert database.accounts == before
    assert not any(query.startswith("update auth_accounts") for query, _ in database.queries)


def test_configuration_change_invalidates_lease_and_requires_new_baseline(scheduler):
    subject, database, repository = scheduler
    run_alert_evaluations(subject, force=True)
    due(database)
    claim = repository.claim_due_alerts(limit=1)[0]
    with repository.alert_transaction(subject.user.id) as alerts:
        alerts[0].min_wave_height_m = 0.5
    assert database.jobs["a"]["lease_token"] is None and database.jobs["a"]["baseline_at"] is None
    candidate = Alert.model_validate(database.alerts["a"])
    subject._evaluate_alert(candidate)
    assert not repository.complete_alert_claim(claim, candidate, spot_ids={spot.id for spot in subject.spots}, email_override=False)
    due(database)
    assert run_alert_evaluations(subject, force=True).completed == 1
    assert database.outbox == {}


def test_replicas_cannot_claim_same_lease_and_expired_owner_cannot_commit(scheduler):
    subject, database, repository = scheduler
    repository.seed_alert_jobs()
    with ThreadPoolExecutor(max_workers=2) as pool:
        batches = list(pool.map(lambda _: repository.claim_due_alerts(limit=1), range(2)))
    assert sorted(map(len, batches)) == [0, 1]
    old = next(batch[0] for batch in batches if batch)
    database.jobs["a"]["leased_until"] = datetime.now(timezone.utc) - timedelta(seconds=1)
    new = repository.claim_due_alerts(limit=1)[0]
    assert old.token != new.token
    candidate = Alert.model_validate(database.alerts["a"])
    subject._evaluate_alert(candidate)
    options = {"spot_ids": {spot.id for spot in subject.spots}, "email_override": False}
    assert not repository.complete_alert_claim(old, candidate, **options)
    assert repository.complete_alert_claim(new, candidate, **options)
    assert database.outbox == {}


def test_completion_lock_order_matches_alert_deletion_and_never_takes_job_first(scheduler):
    subject, database, repository = scheduler
    repository.seed_alert_jobs()
    claim = repository.claim_due_alerts(limit=1)[0]
    candidate = Alert.model_validate(database.alerts["a"])
    subject._evaluate_alert(candidate)
    database.queries.clear()
    assert repository.complete_alert_claim(claim, candidate, spot_ids={spot.id for spot in subject.spots}, email_override=False)
    locks = [query for query, _ in database.queries if "for share" in query or "for update" in query]
    assert len(locks) == 3
    assert "from auth_accounts" in locks[0] and "for share" in locks[0]
    assert "from planning_alerts" in locks[1] and "for update" in locks[1]
    assert "from alert_evaluation_jobs" in locks[2] and "for update" in locks[2]


def test_bulk_account_planning_deletion_uses_owner_lock_before_any_cascade(scheduler):
    _subject, database, repository = scheduler
    calls = []
    connection = database.connect()
    original = connection.execute
    def execute(query, params=()):
        assert database.active
        calls.append((" ".join(query.lower().split()), params))
        if query.strip().lower().startswith("delete"):
            return Rows()
        return original(query, params)
    connection.execute = execute
    repository._connect = lambda: connection
    repository.delete_user_data("owner")
    assert "pg_advisory_xact_lock" in calls[0][0]
    assert calls[0][1] == ("tydes-alert-policy:owner",)
    assert calls[1][0].startswith("delete from planning_trips")
    assert calls[2][0].startswith("delete from planning_alerts")


@pytest.mark.parametrize("change", ["ban", "verification", "free-spot", "configuration", "delete"])
def test_mutation_during_io_cannot_enqueue_ineligible_or_changed_target(scheduler, monkeypatch, change):
    subject, database, _ = scheduler
    run_alert_evaluations(subject, force=True)
    database.jobs["a"]["last_status"] = "watching"
    due(database)
    original = subject.weather_provider.fetch_spot_forecast
    def changed(*args, **kwargs):
        if change == "ban": database.accounts[subject.user.id]["banned"] = True
        elif change == "verification": database.accounts[subject.user.id]["email_verified"] = False
        elif change == "free-spot": database.accounts[subject.user.id]["free_live_spot_id"] = subject.spots[1].id
        elif change == "configuration": database.alerts["a"]["min_wave_height_m"] = 4
        else: database.alerts.pop("a")
        return original(*args, **kwargs)
    monkeypatch.setattr(subject.weather_provider, "fetch_spot_forecast", changed)
    assert run_alert_evaluations(subject, force=True).completed == 0
    assert database.outbox == {}


@pytest.mark.parametrize("changes", [{"banned": True}, {"email_verified": False}, {"free_live_spot_id": None}])
def test_ineligible_owner_never_spends_provider_budget(scheduler, changes):
    subject, database, _ = scheduler
    user = account(subject, **changes)
    database.accounts[user.id] = user.model_dump(mode="json")
    run_alert_evaluations(subject, force=True)
    assert subject.calls == [] and database.outbox == {}


def test_worker_respects_premium_cap_and_per_run_operation_budget(scheduler, monkeypatch):
    subject, database, _ = scheduler
    user = account(subject, premium=True)
    database.accounts[user.id] = user.model_dump(mode="json")
    database.alerts = {f"a{index:02}": alert(subject, f"a{index:02}").model_dump(mode="json") for index in range(11)}
    monkeypatch.setenv("ALERT_EVALUATION_BATCH_SIZE", "5")
    result = run_alert_evaluations(subject, force=True)
    assert result.claimed == 5 and result.evaluated == 2 and result.skipped == 3
    assert sum(row["enabled"] for row in database.alerts.values()) == 10
    assert database.alerts["a10"]["pause_reason"] == "active_limit" and len(subject.calls) == 2


def test_shared_run_evaluates_ten_alerts_with_one_forecast_but_preserves_plan_cap(scheduler, monkeypatch):
    subject, database, _ = scheduler
    user = account(subject, premium=True)
    database.accounts[user.id] = user.model_dump(mode="json")
    database.alerts = {f"a{index:02}": alert(subject, f"a{index:02}").model_dump(mode="json") for index in range(11)}
    monkeypatch.setenv("ALERT_EVALUATION_SHARED_SNAPSHOTS_ENABLED", "true")
    result = run_alert_evaluations(subject, force=True)
    assert result.completed == 10 and result.failed == 0
    assert result.provider_operations_reserved == 4 and result.snapshots_reused == 9
    assert len(subject.calls) == 1 and database.outbox == {}
    assert database.alerts["a10"]["pause_reason"] == "active_limit"


def test_shared_run_job_cap_and_rollout_still_apply(scheduler, monkeypatch):
    subject, database, _ = scheduler
    user = account(subject, premium=True)
    database.accounts[user.id] = user.model_dump(mode="json")
    database.alerts = {f"a{index:02}": alert(subject, f"a{index:02}").model_dump(mode="json") for index in range(10)}
    monkeypatch.setenv("ALERT_EVALUATION_SHARED_SNAPSHOTS_ENABLED", "true")
    monkeypatch.setenv("ALERT_EVALUATION_MAX_JOBS_PER_RUN", "4")
    result = run_alert_evaluations(subject, force=True)
    assert result.claimed == result.completed == 4
    assert all(row["lease_token"] is None for row in database.jobs.values())
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "disabled")
    assert run_alert_evaluations(subject, force=True).claimed == 0


def test_shared_run_does_not_spend_more_on_distinct_cold_spots(scheduler, monkeypatch):
    subject, database, _ = scheduler
    user = account(subject, premium=True)
    database.accounts[user.id] = user.model_dump(mode="json")
    database.alerts = {f"a{index}": alert(subject, f"a{index}", spot=spot.id).model_dump(mode="json") for index, spot in enumerate(subject.spots)}
    monkeypatch.setenv("ALERT_EVALUATION_SHARED_SNAPSHOTS_ENABLED", "true")
    result = run_alert_evaluations(subject, force=True)
    assert result.completed == 2 and result.provider_operations_reserved == 8
    assert len(subject.calls) == 2 and result.claimed == 2
    assert database.jobs["a2"]["baseline_at"] is None


def test_shared_snapshots_do_not_bypass_revocation_during_provider_work(scheduler, monkeypatch):
    subject, database, _ = scheduler
    user = account(subject, premium=True)
    database.accounts[user.id] = user.model_dump(mode="json")
    database.alerts = {f"a{index:02}": alert(subject, f"a{index:02}").model_dump(mode="json") for index in range(3)}
    monkeypatch.setenv("ALERT_EVALUATION_SHARED_SNAPSHOTS_ENABLED", "true")
    original = subject.weather_provider.fetch_spot_detail
    def revoked(*args, **kwargs):
        data = original(*args, **kwargs)
        database.accounts[user.id]["banned"] = True
        return data
    monkeypatch.setattr(subject.weather_provider, "fetch_spot_detail", revoked)
    result = run_alert_evaluations(subject, force=True)
    assert result.completed == 0 and database.outbox == {}


def test_elapsed_budget_stops_starting_provider_work_and_releases_claims(scheduler):
    subject, database, _ = scheduler
    database.alerts = {f"a{index}": alert(subject, f"a{index}").model_dump(mode="json") for index in range(3)}
    ticks = iter([0, 31, 32, 33])
    result = run_alert_evaluations(subject, force=True, monotonic=lambda: next(ticks))
    assert result.claimed == 3 and result.skipped == 3 and result.evaluated == 0
    assert result.deferred_deadline == 3 and result.deferred_provider_budget == 0
    assert subject.calls == [] and all(row["lease_token"] is None for row in database.jobs.values())


def test_budget_diagnostics_do_not_log_private_account_or_alert_data(scheduler, caplog):
    subject, database, _ = scheduler
    user = account(subject, premium=True)
    database.accounts[user.id] = user.model_dump(mode="json")
    database.alerts = {f"private-alert-{index}": alert(subject, f"private-alert-{index}").model_dump(mode="json")
                       for index in range(3)}
    with caplog.at_level("INFO", logger="app.core.alert_scheduler"):
        result = run_alert_evaluations(subject, force=True)
    assert result.evaluated == 2 and result.deferred_provider_budget == 1
    assert result.deferred_deadline == 0
    assert "provider_budget_deferred=1" in caplog.text
    assert subject.user.id not in caplog.text and "private-alert" not in caplog.text


def test_outbox_failure_rolls_back_episode_and_keeps_lease_retryable(scheduler):
    subject, database, repository = scheduler
    run_alert_evaluations(subject, force=True)
    due(database); database.jobs["a"]["last_status"] = "watching"
    claim = repository.claim_due_alerts(limit=1)[0]
    candidate = Alert.model_validate(database.alerts["a"])
    subject._evaluate_alert(candidate)
    before = deepcopy((database.alerts, database.jobs))
    database.fail_outbox = True
    with pytest.raises(RuntimeError):
        repository.complete_alert_claim(claim, candidate, spot_ids={spot.id for spot in subject.spots}, email_override=False)
    assert (database.alerts, database.jobs) == before and database.outbox == {}


def test_legacy_walk_retention_and_due_claims_are_bounded(scheduler):
    subject, database, repository = scheduler
    database.alerts = {f"a{index:03}": alert(subject, f"a{index:03}").model_dump(mode="json") for index in range(205)}
    assert [repository.seed_alert_jobs(limit=500), repository.seed_alert_jobs(), repository.seed_alert_jobs(), repository.seed_alert_jobs()] == [100,100,5,0]
    repository.claim_due_alerts(limit=500)
    assert len([row for row in database.jobs.values() if row["lease_token"]]) == 5
    query = next(query for query, _ in database.queries if query.startswith("select jobs.alert_id"))
    assert "for update of jobs skip locked" in query and "limit %s" in query
    assert "email_verified" in query and "banned" in query
    for index in range(150):
        database.outbox[str(index)] = {"recipient_user_id": "missing-user", "created_at": datetime.now(timezone.utc)}
    assert repository.prune_alert_outbox(limit=500) == 100 and len(database.outbox) == 50


@pytest.mark.parametrize("mode,identifiers", [(None, None), ("canary", ""), ("canary", "invalid,id!"), ("disabled", "test")])
def test_rollout_disabled_or_invalid_never_starts_database_or_provider_work(scheduler, monkeypatch, mode, identifiers):
    subject, database, repository = scheduler
    if mode is None:
        monkeypatch.delenv("PUSH_ROLLOUT_MODE", raising=False)
    else:
        monkeypatch.setenv("PUSH_ROLLOUT_MODE", mode)
    if identifiers is not None:
        monkeypatch.setenv("PUSH_CANARY_USER_IDS", identifiers)
    assert run_alert_evaluations(subject, force=True).claimed == 0
    assert repository.claim_due_alerts() == []
    assert database.queries == [] and subject.calls == []


def test_canary_filter_precedes_limit_so_foreign_due_jobs_cannot_starve_owner(scheduler, monkeypatch):
    subject, database, _ = scheduler
    owner = subject.user
    other = owner.model_copy(update={"id": "usr_other", "email": "other@example.com"})
    database.accounts[other.id] = other.model_dump(mode="json")
    original = Alert.model_validate(database.alerts["a"])
    for index in range(10):
        foreign = original.model_copy(update={"id": f"0_foreign_{index}", "user_id": other.id})
        database.alerts[foreign.id] = foreign.model_dump(mode="json")
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "canary")
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", owner.id)
    result = run_alert_evaluations(subject, force=True)
    assert result.claimed == result.completed == 1
    assert len(subject.calls) == 1
    query, params = next((query, params) for query, params in database.queries if query.startswith("select jobs.alert_id"))
    assert query.index("jobs.user_id=any(%s)") < query.index("limit %s")
    assert params[-2] == [owner.id]
    assert all(row["baseline_at"] is None for row in database.jobs.values() if row["user_id"] != owner.id)


def test_canary_removed_after_claim_stops_before_provider_work(scheduler, monkeypatch):
    subject, database, _ = scheduler
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "canary")
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", subject.user.id)
    original_scope = subject._alert_scope

    @contextmanager
    def removed_during_snapshot(identifier):
        with original_scope(identifier) as result:
            monkeypatch.setenv("PUSH_CANARY_USER_IDS", "usr_other")
            yield result

    monkeypatch.setattr(subject, "_alert_scope", removed_during_snapshot)
    result = run_alert_evaluations(subject, force=True)
    assert result.claimed == result.skipped == 1 and result.evaluated == 0
    assert subject.calls == [] and database.outbox == {}


def test_canary_removed_during_forecast_cannot_commit_or_enqueue(scheduler, monkeypatch):
    subject, database, _ = scheduler
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "canary")
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", subject.user.id)
    original = subject.weather_provider.fetch_spot_forecast

    def remove_during_provider(*args, **kwargs):
        monkeypatch.setenv("PUSH_CANARY_USER_IDS", "usr_other")
        return original(*args, **kwargs)

    monkeypatch.setattr(subject.weather_provider, "fetch_spot_forecast", remove_during_provider)
    result = run_alert_evaluations(subject, force=True)
    assert result.evaluated == 1 and result.completed == 0 and result.skipped == 1
    assert database.outbox == {} and database.jobs["a"]["baseline_at"] is None
