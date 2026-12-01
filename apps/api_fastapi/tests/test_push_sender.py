"""Closed-app sender checks without databases, recipients, keys or providers."""
from copy import deepcopy
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from app.core import push_sender as sender
from app.core.push_transport import PushResult


def snapshot(platform="web"):
    return {
        "registration_id": "push_test_only", "revision": 1, "platform": platform,
        "installation_id": "installation_test_only_123", "generation": "generation_test_only_12345",
        "secret_payload": ({"endpoint": "test-only-never-sent", "keys": {}} if platform == "web" else
                           {"token": "a" * 64, "environment": "production"}),
        "event": {"id": "event_test_only", "recipient_user_id": "user_test_only",
                  "alert_id": "alert_test_only", "spot_id": "spot_test_only"}, "ttl": 1200,
    }


class Repository:
    database_url = "test-only-database"

    def __init__(self, count=1, *, platform="web"):
        self.jobs = [{"id": f"delivery_{index}", "lease_token": f"test-only-{index}"} for index in range(count)]
        self.states = {job["id"]: "pending" for job in self.jobs}
        self.attempts = {job["id"]: 0 for job in self.jobs}
        self.finished, self.released, self.snapshots = [], [], []
        self.materialized = self.pruned = 0
        self.snapshot_value = snapshot(platform)
        self.snapshot_error = self.materialize_error = self.finish_error = False
        self.on_snapshot = None

    def materialize(self, *, limit):
        assert limit <= 20
        self.materialized += 1
        if self.materialize_error: raise RuntimeError("private synthetic metadata")
        return len(self.jobs)

    def claim(self, *, limit):
        assert 1 <= limit <= 5
        eligible = [job for job in self.jobs if self.states[job["id"]] == "pending" and self.attempts[job["id"]] < 3][:limit]
        for job in eligible: self.attempts[job["id"]] += 1
        return deepcopy(eligible)

    def delivery_snapshot(self, claim, *, spot_ids, email_override):
        assert spot_ids == {"spot_test_only"}
        assert email_override("test-only@tydes.example") is False
        self.snapshots.append(claim["id"])
        if self.snapshot_error: raise RuntimeError("private synthetic metadata")
        if self.on_snapshot is not None: return self.on_snapshot(claim)
        return deepcopy(self.snapshot_value)

    def finish(self, claim, result, value):
        if self.finish_error: raise RuntimeError("private synthetic metadata")
        self.finished.append((claim, result, value))
        self.states[claim["id"]] = "cancelled" if value is None else "pending" if result.status in {"retry", "unavailable"} else result.status

    def release_unsent(self, claim, *, retry_seconds=60):
        self.released.append((claim, retry_seconds))
        self.attempts[claim["id"]] = max(0, self.attempts[claim["id"]] - 1)

    def prune(self): self.pruned += 1


class Limiter:
    database_url = "test-only-database"

    def __init__(self): self.calls, self.error, self.on_enforce = [], None, None
    def enforce(self, *rules):
        self.calls.append(rules)
        if self.on_enforce: self.on_enforce()
        if self.error: raise self.error


@pytest.fixture
def runtime(monkeypatch):
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "public")
    monkeypatch.setattr(sender, "delivery_enabled", lambda: True)
    monkeypatch.setattr(sender, "evaluation_enabled", lambda: True)
    monkeypatch.setattr(sender, "web_configuration", lambda: (True, "test-only-public-key"))
    monkeypatch.setattr(sender, "apns_configuration", lambda: True)
    store = SimpleNamespace(spots=[SimpleNamespace(id="spot_test_only")], _email_has_premium_override=lambda email: False)
    repository, limiter = Repository(), Limiter()
    calls = []

    def provider(*args, **kwargs):
        calls.append((args, kwargs))
        return PushResult("accepted")

    def run(**kwargs):
        return sender.run_push_deliveries(store, repository=repository, limiter=limiter,
                                         web_sender=provider, apns_sender=provider, **kwargs)

    return SimpleNamespace(store=store, repository=repository, limiter=limiter, calls=calls, run=run)


@pytest.mark.parametrize("flag", ["delivery_enabled", "evaluation_enabled"])
def test_both_operator_flags_required_before_any_durable_work(runtime, monkeypatch, flag):
    monkeypatch.setattr(sender, flag, lambda: False)
    result = runtime.run()
    assert result.claimed == result.accepted == 0
    assert runtime.repository.materialized == 0
    assert runtime.calls == []


@pytest.mark.parametrize("mode,identifiers", [("disabled", "user_test_only"), ("unknown", "user_test_only"), ("canary", ""), ("canary", "user_test_only,")])
def test_invalid_or_disabled_rollout_stops_before_database_and_budget_work(runtime, monkeypatch, mode, identifiers):
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", mode)
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", identifiers)
    result = runtime.run()
    assert result.claimed == result.accepted == 0
    assert runtime.repository.materialized == runtime.repository.pruned == 0
    assert runtime.limiter.calls == runtime.calls == []


def test_canary_can_send_only_for_exact_snapshot_owner(runtime, monkeypatch):
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "canary")
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", "user_test_only_other")
    # Defense in depth even if a repository returns a forbidden old job.
    result = runtime.run()
    assert result.cancelled == 1 and runtime.calls == runtime.limiter.calls == []
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", "user_test_only")
    runtime.repository.states["delivery_0"] = "pending"
    assert runtime.run().accepted == 1


def test_canary_removal_during_budget_wait_prevents_provider_io(runtime, monkeypatch):
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "canary")
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", "user_test_only")
    runtime.limiter.on_enforce = lambda: monkeypatch.setenv("PUSH_CANARY_USER_IDS", "other_user")
    result = runtime.run()
    assert result.cancelled == 1
    assert len(runtime.repository.snapshots) == 2
    assert runtime.calls == []


@pytest.mark.parametrize("database_url", [None, "different-test-database"])
def test_process_local_or_other_database_budget_cannot_authorize_sending(runtime, database_url):
    runtime.limiter.database_url = database_url
    assert runtime.run().claimed == 0
    assert runtime.calls == []


def test_unconfigured_transports_do_not_claim_or_call_providers(runtime, monkeypatch):
    monkeypatch.setattr(sender, "web_configuration", lambda: (False, None))
    monkeypatch.setattr(sender, "apns_configuration", lambda: False)
    assert runtime.run().claimed == 0
    assert runtime.repository.materialized == 0


def test_success_revalidates_after_persistent_budget_and_records_only_acceptance(runtime):
    result = runtime.run()
    assert result.accepted == 1 and not hasattr(result, "delivered")
    assert len(runtime.repository.snapshots) == 2
    assert len(runtime.limiter.calls) == 1 and len(runtime.calls) == 1
    scopes = [rule.scope for rule in runtime.limiter.calls[0]]
    assert scopes == ["push:send:global:minute", "push:send:global:day", "push:send:user:hour", "push:send:user:day", "push:send:device:hour"]
    args, kwargs = runtime.calls[0]
    assert args[1]["title"] == "TYDES surf alert"
    assert kwargs == {"ttl": 1200}
    assert runtime.repository.states["delivery_0"] == "accepted"
    assert runtime.repository.pruned == 1


def test_no_provider_call_when_latest_account_or_alert_is_ineligible(runtime):
    runtime.repository.snapshot_value = None
    result = runtime.run()
    assert result.cancelled == 1 and result.accepted == 0
    assert runtime.calls == [] and runtime.limiter.calls == []


def test_logout_plan_change_or_edit_during_budget_wait_prevents_send(runtime):
    runtime.limiter.on_enforce = lambda: setattr(runtime.repository, "snapshot_value", None)
    result = runtime.run()
    assert result.cancelled == 1
    assert len(runtime.repository.snapshots) == 2
    assert runtime.calls == []


@pytest.mark.parametrize("status", [429, 503])
def test_shared_budget_denial_releases_all_unsent_jobs_without_consuming_wire_attempts(runtime, status):
    runtime.repository.jobs = [{"id": f"delivery_{index}", "lease_token": f"test-only-{index}"} for index in range(5)]
    runtime.repository.states = {job["id"]: "pending" for job in runtime.repository.jobs}
    runtime.repository.attempts = {job["id"]: 0 for job in runtime.repository.jobs}
    runtime.limiter.error = HTTPException(status, "private synthetic metadata")
    for _ in range(3):
        result = runtime.run()
        assert result.limited == 1 and result.skipped == 4
    assert len(runtime.repository.released) == 15
    assert all(attempts == 0 for attempts in runtime.repository.attempts.values())
    assert runtime.repository.finished == []
    assert runtime.calls == []


def test_run_deadline_releases_unsent_claims_without_wire_attempt(runtime):
    times = iter([0, 31])
    result = runtime.run(monotonic=lambda: next(times, 31))
    assert result.skipped == 1 and len(runtime.repository.released) == 1
    assert runtime.repository.attempts["delivery_0"] == 0
    assert runtime.calls == []


def test_deadline_after_fresh_database_snapshot_still_prevents_provider_io(runtime):
    times = iter([0, 0, 31])
    result = runtime.run(monotonic=lambda: next(times, 31))
    assert result.skipped == 1 and len(runtime.repository.snapshots) == 2
    assert runtime.repository.attempts["delivery_0"] == 0
    assert runtime.calls == []


def test_apns_routes_to_only_its_configured_transport(runtime):
    runtime.repository.snapshot_value = snapshot("apns")
    result = runtime.run()
    assert result.accepted == 1
    args, kwargs = runtime.calls[0]
    assert args[0] == "a" * 64 and args[1] == "production"
    assert args[2]["data"]["generation"] == "generation_test_only_12345"


def test_transport_configuration_loss_defers_without_consuming_wire_attempt(runtime, monkeypatch):
    monkeypatch.setattr(sender, "web_configuration", lambda: (False, None))
    result = runtime.run()
    assert result.deferred == 1 and runtime.calls == []
    assert runtime.repository.attempts["delivery_0"] == 0


def test_ambiguous_provider_failure_is_bounded_retry_with_same_event_identity(runtime):
    identities = []

    def ambiguous(subscription, payload, **kwargs):
        identities.append(payload["tag"])
        raise RuntimeError("private capability/key must not appear in logs")

    for _ in range(3):
        result = sender.run_push_deliveries(runtime.store, repository=runtime.repository,
            limiter=runtime.limiter, web_sender=ambiguous)
        assert result.retried == 1
    assert identities == ["event_test_only"] * 3
    assert runtime.repository.attempts["delivery_0"] == 3
    assert runtime.repository.released == []
    assert runtime.run().claimed == 0


def test_database_failure_before_io_releases_unsent_claim_and_never_logs_secret(runtime, caplog):
    runtime.repository.snapshot_error = True
    result = runtime.run()
    assert result.failed == 1 and runtime.calls == []
    assert runtime.repository.attempts["delivery_0"] == 0
    assert "private" not in caplog.text


def test_unknown_finish_after_provider_acceptance_does_not_reclassify_as_unsent(runtime):
    runtime.repository.finish_error = True
    result = runtime.run()
    assert result.failed == 1 and len(runtime.calls) == 1
    assert runtime.repository.released == []
    assert runtime.repository.attempts["delivery_0"] == 1


def test_repository_factory_requires_matching_durable_auth_and_planning(monkeypatch):
    monkeypatch.setattr(sender, "_repository_cache", None)
    calls = []
    monkeypatch.setattr(sender, "PushRepository", lambda dsn: calls.append(dsn) or SimpleNamespace(database_url=dsn))
    assert sender.get_push_repository(SimpleNamespace(postgres_auth=None, postgres_planning=None)) is None
    assert sender.get_push_repository(SimpleNamespace(postgres_auth=SimpleNamespace(database_url="one"), postgres_planning=SimpleNamespace(database_url="two"))) is None
    store = SimpleNamespace(postgres_auth=SimpleNamespace(database_url="test-only"), postgres_planning=SimpleNamespace(database_url="test-only"))
    first = sender.get_push_repository(store)
    assert sender.get_push_repository(store) is first and calls == ["test-only"]


def test_repository_factory_does_not_cache_failed_schema_initialization(monkeypatch):
    monkeypatch.setattr(sender, "_repository_cache", None)
    calls = []

    def create(dsn):
        calls.append(dsn)
        if len(calls) == 1: raise RuntimeError("synthetic unavailable database")
        return SimpleNamespace(database_url=dsn)

    monkeypatch.setattr(sender, "PushRepository", create)
    store = SimpleNamespace(postgres_auth=SimpleNamespace(database_url="test-only"), postgres_planning=SimpleNamespace(database_url="test-only"))
    with pytest.raises(RuntimeError): sender.get_push_repository(store)
    assert sender.get_push_repository(store).database_url == "test-only"
    assert len(calls) == 2
