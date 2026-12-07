"""Social push needs an explicit rollout and the existing durable budgets."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from app.core import social_push_sender as sender
from app.core.push_transport import PushResult


def snapshot(platform="web"):
    return {"registration_id": "push_test_only", "revision": 1, "platform": platform,
            "installation_id": "installation_test_only_123", "generation": "generation_test_only_12345",
            "secret_payload": {"endpoint": "synthetic-not-sent"} if platform == "web" else
                {"token": "a" * 64, "environment": "production"},
            "event": {"id": "social_test_only", "recipient_user_id": "user_test_only", "activity": "like"}, "ttl": 600}


class Repository:
    database_url = "test-only-database"

    def __init__(self, count=1):
        self.jobs = [{"id": f"delivery_{i}", "lease_token": f"lease_{i}"} for i in range(count)]
        self.states = {item["id"]: "pending" for item in self.jobs}
        self.attempts = {item["id"]: 0 for item in self.jobs}
        self.finished, self.released, self.snapshots = [], [], []
        self.materialized = self.pruned = 0
        self.value = snapshot()
        self.snapshot_error = self.finish_error = False

    def materialize(self, *, limit):
        assert limit <= 20
        self.materialized += 1
        return len(self.jobs)

    def claim(self, *, limit):
        assert 1 <= limit <= 5
        jobs = [job for job in self.jobs if self.states[job["id"]] == "pending" and self.attempts[job["id"]] < 3][:limit]
        for job in jobs: self.attempts[job["id"]] += 1
        return deepcopy(jobs)

    def delivery_snapshot(self, claim):
        self.snapshots.append(claim["id"])
        if self.snapshot_error: raise RuntimeError("private synthetic metadata")
        return deepcopy(self.value)

    def finish(self, claim, result, value):
        if self.finish_error: raise RuntimeError("private synthetic metadata")
        self.finished.append((claim, result, value))
        self.states[claim["id"]] = "cancelled" if value is None else "pending" if result.status == "retry" else result.status

    def release_unsent(self, claim, *, retry_seconds=60):
        self.released.append((claim, retry_seconds))
        self.attempts[claim["id"]] = max(0, self.attempts[claim["id"]] - 1)

    def prune(self): self.pruned += 1


class Limiter:
    database_url = "test-only-database"

    def __init__(self): self.calls, self.error, self.callback = [], None, None

    def enforce(self, *rules):
        self.calls.append(rules)
        if self.callback: self.callback()
        if self.error: raise self.error


@pytest.fixture
def runtime(monkeypatch):
    monkeypatch.delenv("SOCIAL_PUSH_NOT_BEFORE", raising=False)
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "canary")
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", "user_test_only")
    monkeypatch.setenv("SOCIAL_PUSH_ENABLED", "true")
    monkeypatch.setattr(sender, "delivery_enabled", lambda: True)
    monkeypatch.setattr(sender, "evaluation_enabled", lambda: True)
    monkeypatch.setattr(sender, "web_configuration", lambda: (True, "synthetic-public-key"))
    monkeypatch.setattr(sender, "apns_configuration", lambda: True)
    repository, limiter, calls = Repository(), Limiter(), []

    def provider(*args, **kwargs):
        calls.append((args, kwargs))
        return PushResult("accepted")

    def run(**kwargs):
        return sender.run_social_push_deliveries(SimpleNamespace(), repository=repository,
            limiter=limiter, web_sender=provider, apns_sender=provider, **kwargs)

    return SimpleNamespace(repository=repository, limiter=limiter, calls=calls, run=run)


@pytest.mark.parametrize("value", [None, "false", "unknown", "1"])
def test_new_category_remains_default_off(runtime, monkeypatch, value):
    if value is None: monkeypatch.delenv("SOCIAL_PUSH_ENABLED")
    else: monkeypatch.setenv("SOCIAL_PUSH_ENABLED", value)
    assert runtime.run().claimed == 0
    assert runtime.repository.materialized == 0 and runtime.calls == []


@pytest.mark.parametrize("mode,ids", [("disabled", "user_test_only"), ("public", "user_test_only"),
    ("canary", ""), ("canary", "user_test_only,")])
def test_public_without_activation_or_invalid_scope_cannot_implicitly_enable_social_push(runtime, monkeypatch, mode, ids):
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", mode)
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", ids)
    assert runtime.run().claimed == 0
    assert runtime.repository.materialized == 0 and runtime.calls == []


@pytest.mark.parametrize("activity", ["like", "repost", "event", "follow", "comment", "reply"])
def test_explicit_public_activation_uses_same_private_payload_and_budgets_for_opted_in_recipient(runtime, monkeypatch, activity):
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "public")
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", "different_operator")
    monkeypatch.setenv("SOCIAL_PUSH_NOT_BEFORE", (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat())
    runtime.repository.value["event"]["activity"] = activity
    assert runtime.run().accepted == 1
    assert len(runtime.limiter.calls) == 1 and len(runtime.repository.snapshots) == 2
    payload = runtime.calls[0][0][1]
    assert payload["data"]["activity"] == activity
    assert set(payload["data"]) == {"type", "activity", "user_id", "event_id", "installation_id", "generation"}


@pytest.mark.parametrize("change", ["cutoff", "scope", "category"])
def test_public_activation_rechecked_after_shared_budget_lock(runtime, monkeypatch, change):
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "public")
    monkeypatch.setenv("SOCIAL_PUSH_NOT_BEFORE", (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat())
    def revoke():
        if change == "cutoff": monkeypatch.setenv("SOCIAL_PUSH_NOT_BEFORE", "invalid")
        elif change == "scope": monkeypatch.setenv("PUSH_ROLLOUT_MODE", "disabled")
        else: monkeypatch.setenv("SOCIAL_PUSH_ENABLED", "false")
    runtime.limiter.callback = revoke
    assert runtime.run().cancelled == 1
    assert runtime.calls == []


@pytest.mark.parametrize("flag", ["delivery_enabled", "evaluation_enabled"])
def test_existing_operator_flags_still_required(runtime, monkeypatch, flag):
    monkeypatch.setattr(sender, flag, lambda: False)
    assert runtime.run().claimed == 0 and runtime.calls == []


@pytest.mark.parametrize("database_url", [None, "other-database"])
def test_in_memory_or_unrelated_budgets_never_authorize_social_delivery(runtime, database_url):
    runtime.limiter.database_url = database_url
    assert runtime.run().claimed == 0 and runtime.calls == []


def test_unconfigured_transports_stop_before_claim(runtime, monkeypatch):
    monkeypatch.setattr(sender, "web_configuration", lambda: (False, None))
    monkeypatch.setattr(sender, "apns_configuration", lambda: False)
    assert runtime.run().claimed == 0
    assert runtime.repository.materialized == 0


def test_foreign_recipient_from_a_stale_repository_is_still_rejected(runtime):
    runtime.repository.value["event"]["recipient_user_id"] = "user_other"
    assert runtime.run().cancelled == 1
    assert runtime.calls == runtime.limiter.calls == []


def test_success_uses_same_shared_spend_budgets_and_rechecks_before_provider_io(runtime):
    result = runtime.run()
    assert result.accepted == 1 and not hasattr(result, "delivered")
    assert len(runtime.repository.snapshots) == 2 and len(runtime.calls) == 1
    assert [rule.scope for rule in runtime.limiter.calls[0]] == [
        "push:send:global:minute", "push:send:global:day", "push:send:user:hour", "push:send:user:day", "push:send:device:hour"]
    assert runtime.calls[0][1] == {"ttl": 600}
    assert runtime.calls[0][0][1]["data"]["type"] == "social_activity"


@pytest.mark.parametrize("change", ["source", "scope", "category", "delivery", "evaluation"])
def test_changes_while_waiting_for_budget_locks_block_send(runtime, monkeypatch, change):
    def mutate():
        if change == "source": runtime.repository.value = None
        elif change == "scope": monkeypatch.setenv("PUSH_CANARY_USER_IDS", "user_other")
        elif change == "category": monkeypatch.setenv("SOCIAL_PUSH_ENABLED", "false")
        else: monkeypatch.setattr(sender, change + "_enabled", lambda: False)
    runtime.limiter.callback = mutate
    assert runtime.run().cancelled == 1
    assert len(runtime.repository.snapshots) == 2 and runtime.calls == []


@pytest.mark.parametrize("code", [429, 503])
def test_budget_denial_refunds_only_unsent_claims(runtime, code):
    runtime.repository = Repository(5)
    # Closure resolves the replaced repository on each call.
    runtime.limiter.error = HTTPException(code, "private synthetic metadata")
    result = sender.run_social_push_deliveries(SimpleNamespace(), repository=runtime.repository,
        limiter=runtime.limiter, web_sender=lambda *_args, **_kwargs: pytest.fail("must not send"))
    assert result.limited == 1 and result.skipped == 4
    assert len(runtime.repository.released) == 5
    assert all(attempt == 0 for attempt in runtime.repository.attempts.values())


@pytest.mark.parametrize("times", [[0, 31], [0, 0, 31]])
def test_deadline_never_permits_late_io(runtime, times):
    iterator = iter(times)
    assert runtime.run(monotonic=lambda: next(iterator, 31)).skipped == 1
    assert runtime.calls == [] and runtime.repository.attempts["delivery_0"] == 0


def test_apns_uses_matching_transport_only(runtime):
    runtime.repository.value = snapshot("apns")
    assert runtime.run().accepted == 1
    args, _ = runtime.calls[0]
    assert args[0] == "a" * 64 and args[1] == "production"
    assert args[2]["data"]["type"] == "social_activity"


def test_ambiguous_sends_reuse_one_collapse_identity_and_stop_after_three_attempts(runtime):
    identities = []
    def provider(_subscription, payload, **_kwargs):
        identities.append(payload["tag"])
        raise RuntimeError("private metadata must not be logged")
    for _ in range(3):
        result = sender.run_social_push_deliveries(SimpleNamespace(), repository=runtime.repository,
            limiter=runtime.limiter, web_sender=provider)
        assert result.retried == 1
    assert identities == ["social_test_only"] * 3
    assert runtime.run().claimed == 0


def test_database_failure_is_sanitized_and_does_not_spend_a_wire_attempt(runtime, caplog):
    runtime.repository.snapshot_error = True
    assert runtime.run().failed == 1
    assert runtime.calls == [] and runtime.repository.attempts["delivery_0"] == 0
    assert "private" not in caplog.text


def test_unknown_finish_after_acceptance_is_not_refunded(runtime):
    runtime.repository.finish_error = True
    assert runtime.run().failed == 1 and len(runtime.calls) == 1
    assert runtime.repository.released == []
