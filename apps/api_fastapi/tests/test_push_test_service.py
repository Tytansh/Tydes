"""Truthful canary test messages, with mocked budgets and no provider traffic."""
import asyncio
from copy import deepcopy
from threading import Event, Lock
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from app.core import push_test_service as service
from app.core.push_transport import PushResult


class Repository:
    database_url = "test-only-database"

    def __init__(self):
        self.claimed = False
        self.claim_calls = self.snapshot_calls = 0
        self.finished = []
        self.state = "claimed"
        self.claim_error = self.snapshot_error = self.finish_error = None
        self.on_snapshot = None
        self.lock = Lock()
        self.value = {
            "registration_id": "push_test_only", "revision": 1, "platform": "web",
            "installation_id": "installation_test_only_123", "generation": "generation_test_only_12345",
            "secret_payload": {"endpoint": "test-only-never-sent", "keys": {}},
            "event": {"id": "push_test_event_only", "recipient_user_id": "usr_owner"},
        }

    def claim_test(self, *, registration_id, user_id, session_hash):
        self.claim_calls += 1
        if self.claim_error: raise self.claim_error
        if registration_id != "push_test_only" or user_id != "usr_owner" or session_hash != "test-only-session":
            return None
        with self.lock:
            if self.claimed: return None
            self.claimed = True
            return {"registration_id": "push_test_only", "revision": 1, "event_id": "push_test_event_only"}

    def test_snapshot(self, claim, *, user_id, session_hash):
        assert user_id == "usr_owner" and session_hash == "test-only-session"
        self.snapshot_calls += 1
        if self.snapshot_error: raise self.snapshot_error
        if self.on_snapshot: return self.on_snapshot()
        return deepcopy(self.value)

    def finish_test(self, claim, status):
        if self.finish_error: raise self.finish_error
        self.finished.append(status)
        if self.state == "claimed": self.state = status


class Limiter:
    database_url = "test-only-database"
    def __init__(self): self.calls, self.error, self.on_enforce = [], None, None
    def enforce(self, *rules):
        self.calls.append(rules)
        if self.on_enforce: self.on_enforce()
        if self.error: raise self.error


@pytest.fixture
def runtime(monkeypatch):
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "canary")
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", "usr_owner")
    monkeypatch.setenv("PUSH_TEST_ENABLED", "true")
    monkeypatch.setenv("PUSH_DELIVERY_ENABLED", "true")
    monkeypatch.setenv("ALERT_EVALUATION_ENABLED", "true")
    monkeypatch.setattr(service, "web_configuration", lambda: (True, "test-only-public-key"))
    repository, limiter = Repository(), Limiter()
    calls = []
    def provider(subscription, payload, **kwargs):
        calls.append((subscription, payload, kwargs))
        return PushResult("accepted")
    async def no_delay(seconds):
        assert seconds == 10
    def run(**kwargs):
        return asyncio.run(service.send_test_notification(SimpleNamespace(), registration_id=kwargs.pop("registration_id", "push_test_only"),
            user_id=kwargs.pop("user_id", "usr_owner"), session_hash=kwargs.pop("session_hash", "test-only-session"),
            repository=repository, limiter=limiter, web_sender=kwargs.pop("web_sender", provider), sleep=no_delay, **kwargs))
    async def run_async(sleep):
        return await service.send_test_notification(SimpleNamespace(), registration_id="push_test_only", user_id="usr_owner",
            session_hash="test-only-session", repository=repository, limiter=limiter, web_sender=provider, sleep=sleep)
    return SimpleNamespace(repository=repository, limiter=limiter, calls=calls, run=run, run_async=run_async)


@pytest.mark.parametrize("flag", ["PUSH_TEST_ENABLED", "PUSH_DELIVERY_ENABLED", "ALERT_EVALUATION_ENABLED"])
def test_every_operator_flag_is_required_before_claim_or_io(runtime, monkeypatch, flag):
    monkeypatch.delenv(flag, raising=False)
    with pytest.raises(HTTPException) as error: runtime.run()
    assert error.value.status_code == 503
    assert runtime.repository.claim_calls == 0 and runtime.calls == runtime.limiter.calls == []


@pytest.mark.parametrize("mode,identifiers", [("public", "usr_owner"), ("disabled", "usr_owner"), ("canary", "usr_other"), ("canary", ""), ("canary", "usr_owner,")])
def test_operator_test_is_canary_only_not_public(runtime, monkeypatch, mode, identifiers):
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", mode)
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", identifiers)
    with pytest.raises(HTTPException) as error: runtime.run()
    assert error.value.status_code == 503
    assert runtime.repository.claim_calls == 0 and runtime.calls == []


def test_unconfigured_web_transport_cannot_claim_a_test(runtime, monkeypatch):
    monkeypatch.setattr(service, "web_configuration", lambda: (False, None))
    with pytest.raises(HTTPException): runtime.run()
    assert runtime.repository.claim_calls == 0 and runtime.calls == []


@pytest.mark.parametrize("database_url", [None, "wrong-test-only-database"])
def test_budget_must_use_same_durable_database(runtime, database_url):
    runtime.limiter.database_url = database_url
    with pytest.raises(HTTPException) as error: runtime.run()
    assert error.value.status_code == 503
    assert runtime.repository.claim_calls == 0 and runtime.calls == []


def test_acceptance_is_truthful_fixed_presentation_and_shared_atomic_budget(runtime):
    assert runtime.run() == {"status": "accepted", "message": "The push service accepted the test. Delivery has not been confirmed."}
    assert runtime.repository.state == "accepted" and runtime.repository.snapshot_calls == 2
    assert len(runtime.calls) == len(runtime.limiter.calls) == 1
    subscription, payload, kwargs = runtime.calls[0]
    assert subscription == runtime.repository.value["secret_payload"] and kwargs == {"ttl": 120}
    assert payload == {
        "title": "TYDES notification test", "body": "This is a test notification. No surf conditions were evaluated.",
        "tag": "push_test_event_only", "data": {"type": "push_test", "user_id": "usr_owner",
            "event_id": "push_test_event_only", "installation_id": "installation_test_only_123", "generation": "generation_test_only_12345"},
    }
    rules = runtime.limiter.calls[0]
    assert [(rule.scope, rule.limit, rule.window_seconds) for rule in rules[-2:]] == [
        ("push:test:user:hour", 1, 3600), ("push:test:user:day", 5, 86400)]
    assert [rule.scope for rule in rules[:5]] == ["push:send:global:minute", "push:send:global:day",
        "push:send:user:hour", "push:send:user:day", "push:send:device:hour"]
    assert not any("delivered" in key for key in payload)


def test_test_revision_is_consumed_once_without_automatic_or_manual_retry(runtime):
    runtime.run()
    for _ in range(3):
        with pytest.raises(HTTPException) as error: runtime.run()
        assert error.value.status_code == 409
    assert len(runtime.calls) == len(runtime.limiter.calls) == 1


@pytest.mark.parametrize("kwargs", [{"registration_id": "push_other"}, {"session_hash": "other-test-only-session"}])
def test_foreign_or_different_session_registration_is_opaque(runtime, kwargs):
    with pytest.raises(HTTPException) as error: runtime.run(**kwargs)
    assert error.value.status_code == 409
    assert runtime.calls == runtime.limiter.calls == []


@pytest.mark.parametrize("change", ["missing", "owner", "revision", "platform", "event", "installation"])
def test_invalid_snapshot_never_authorizes_provider_io(runtime, change):
    if change == "missing": runtime.repository.value = None
    elif change == "owner": runtime.repository.value["event"]["recipient_user_id"] = "usr_other"
    elif change == "revision": runtime.repository.value["revision"] = 2
    elif change == "platform": runtime.repository.value["platform"] = "apns"
    elif change == "event": runtime.repository.value["event"]["id"] = "other_event"
    elif change == "installation": runtime.repository.value["installation_id"] = "invalid"
    with pytest.raises(HTTPException) as error: runtime.run()
    assert error.value.status_code in {409, 503}
    assert runtime.calls == []


@pytest.mark.parametrize("change", ["logout", "rollout", "flag", "revision"])
def test_fresh_recheck_after_budget_wait_blocks_changed_identity_or_gate(runtime, monkeypatch, change):
    def changed():
        if change == "logout": runtime.repository.value = None
        elif change == "rollout": monkeypatch.setenv("PUSH_CANARY_USER_IDS", "usr_other")
        elif change == "flag": monkeypatch.setenv("PUSH_TEST_ENABLED", "false")
        else: runtime.repository.value["revision"] = 2
    runtime.limiter.on_enforce = changed
    with pytest.raises(HTTPException) as error: runtime.run()
    assert error.value.status_code == 409
    assert runtime.repository.snapshot_calls == 2 and runtime.calls == []


@pytest.mark.parametrize("status", ["retry", "rejected", "gone", "unavailable"])
def test_provider_non_acceptance_never_claims_delivery_or_retries(runtime, status):
    calls = []
    def provider(*args, **kwargs): calls.append(1); return PushResult(status)
    with pytest.raises(HTTPException) as error: runtime.run(web_sender=provider)
    assert error.value.status_code == 503 and "not confirmed" in error.value.detail
    with pytest.raises(HTTPException) as duplicate: runtime.run(web_sender=provider)
    assert duplicate.value.status_code == 409 and calls == [1]
    assert runtime.repository.state == ("unknown" if status in {"retry", "unavailable"} else "rejected")


@pytest.mark.parametrize("failure", [RuntimeError("private capability/key"), HTTPException(400, "private capability/key", headers={"private": "secret"})])
def test_ambiguous_provider_exception_is_static_without_retry_or_secret_logs(runtime, caplog, failure):
    calls = []
    def provider(*args, **kwargs): calls.append(1); raise failure
    with pytest.raises(HTTPException) as error: runtime.run(web_sender=provider)
    assert error.value.status_code == 503 and "private" not in error.value.detail and not error.value.headers
    assert runtime.repository.state == "unknown" and calls == [1]
    assert "private" not in caplog.text
    with pytest.raises(HTTPException) as duplicate: runtime.run(web_sender=provider)
    assert duplicate.value.status_code == 409 and calls == [1]


@pytest.mark.parametrize("status", [429, 503, 418])
def test_failed_persistent_budget_consumes_no_provider_io_and_never_reflects_detail(runtime, status):
    runtime.limiter.error = HTTPException(status, "private database URL", headers={"private": "secret"})
    with pytest.raises(HTTPException) as error: runtime.run()
    assert error.value.status_code == (429 if status == 429 else 503)
    assert "private" not in error.value.detail and "private" not in (error.value.headers or {})
    assert runtime.repository.state == "cancelled" and runtime.calls == []
    with pytest.raises(HTTPException) as duplicate: runtime.run()
    assert duplicate.value.status_code == 409


def test_database_failure_after_provider_acceptance_returns_unknown_not_fake_success(runtime):
    runtime.repository.finish_error = RuntimeError("private database URL")
    with pytest.raises(HTTPException) as error: runtime.run()
    assert error.value.status_code == 503 and len(runtime.calls) == 1
    assert "accepted" not in error.value.detail and "private" not in error.value.detail
    with pytest.raises(HTTPException) as duplicate: runtime.run()
    assert duplicate.value.status_code == 409 and len(runtime.calls) == 1


@pytest.mark.parametrize("change", ["logout", "rollout", "flag", "revision"])
def test_canary_delay_is_after_durable_claim_and_before_fresh_budget_and_provider(runtime, monkeypatch, change):
    async def delayed(seconds):
        assert seconds == 10
        assert runtime.repository.claimed and runtime.repository.snapshot_calls == 0
        assert runtime.limiter.calls == runtime.calls == []
        # This coroutine yields to the event loop; no database context remains.
        await asyncio.sleep(0)
        if change == "logout": runtime.repository.value = None
        elif change == "rollout": monkeypatch.setenv("PUSH_CANARY_USER_IDS", "usr_other")
        elif change == "flag": monkeypatch.setenv("PUSH_TEST_ENABLED", "false")
        else: runtime.repository.value["revision"] = 2
    with pytest.raises(HTTPException) as error:
        asyncio.run(runtime.run_async(delayed))
    assert error.value.status_code == 409
    assert runtime.limiter.calls == runtime.calls == []
    assert runtime.repository.state == "cancelled"


def test_explicit_task_cancellation_during_delay_has_no_orphan_send_or_retry(runtime):
    async def scenario():
        waiting = asyncio.Event()
        release = asyncio.Event()
        async def delayed(seconds):
            assert seconds == 10
            waiting.set()
            await release.wait()
        task = asyncio.create_task(runtime.run_async(delayed))
        await waiting.wait()
        assert runtime.repository.claimed
        task.cancel()
        with pytest.raises(asyncio.CancelledError): await task
        release.set()
        await asyncio.sleep(0)
        assert runtime.calls == runtime.limiter.calls == []
    asyncio.run(scenario())
    with pytest.raises(HTTPException) as duplicate: runtime.run()
    assert duplicate.value.status_code == 409 and runtime.calls == []


def test_explicit_task_cancellation_while_database_waits_blocks_later_provider_io(runtime):
    entered, release, finished = Event(), Event(), Event()
    original_snapshot = runtime.repository.test_snapshot
    def blocked(*args, **kwargs):
        entered.set()
        assert release.wait(timeout=2)
        try:
            return original_snapshot(*args, **kwargs)
        finally:
            finished.set()
    runtime.repository.test_snapshot = blocked
    async def scenario():
        async def no_delay(seconds): assert seconds == 10
        task = asyncio.create_task(runtime.run_async(no_delay))
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError): await task
        release.set()
        assert await asyncio.to_thread(finished.wait, 2)
    asyncio.run(scenario())
    assert runtime.calls == runtime.limiter.calls == []
    assert runtime.repository.state == "cancelled"
