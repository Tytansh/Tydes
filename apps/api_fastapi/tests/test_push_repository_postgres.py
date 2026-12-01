"""Real PostgreSQL push isolation/lease/lifecycle regressions; isolated CI only.

Never reads DATABASE_URL or provider credentials and never performs network
delivery. TYDES_TEST_POSTGRES_URL is the same disposable CI service used by the
existing SQL integration checks. Every run uses and removes its own schema.
"""
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import os
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.core.models import Alert, User
from app.core.postgres_planning import PostgresPlanningRepository
from app.core.push_repository import PushRepository
from app.core.push_transport import PushResult


@pytest.fixture
def pg_push(monkeypatch):
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "public")
    url = os.getenv("TYDES_TEST_POSTGRES_URL", "").strip()
    if not url:
        pytest.skip("Requires the isolated CI PostgreSQL service")
    import psycopg
    from psycopg import sql
    from psycopg.rows import dict_row
    from psycopg.types.json import Jsonb

    schema = "push_test_" + uuid4().hex
    with psycopg.connect(url, autocommit=True) as control:
        control.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            @contextmanager
            def connect():
                with psycopg.connect(url, autocommit=False, row_factory=dict_row) as connection:
                    connection.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
                    yield connection

            with connect() as c:
                c.execute("CREATE TABLE auth_accounts(email TEXT PRIMARY KEY,user_payload JSONB NOT NULL)")
                c.execute("""CREATE TABLE auth_session_tokens(token_hash TEXT PRIMARY KEY,
                    email TEXT NOT NULL REFERENCES auth_accounts(email) ON DELETE CASCADE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""")
            planning = object.__new__(PostgresPlanningRepository)
            planning._connect = connect
            planning._ensure_schema()
            repository = object.__new__(PushRepository)
            repository._connect = connect
            repository._ensure_schema()
            owner = User(id="usr_owner", email="owner@example.com", display_name="Owner",
                         handle="owner", home_region="", locale="en", email_verified=True,
                         premium=True, free_live_spot_id="spot_one")
            other = owner.model_copy(update={"id": "usr_other", "email": "other@example.com", "handle": "other"})
            with connect() as c:
                for user, session in ((owner, "session_owner"), (other, "session_other")):
                    c.execute("INSERT INTO auth_accounts(email,user_payload) VALUES(%s,%s)", (user.email, Jsonb(user.model_dump(mode="json"))))
                    c.execute("INSERT INTO auth_session_tokens(token_hash,email) VALUES(%s,%s)", (session, user.email))
            yield SimpleNamespace(repo=repository, planning=planning, connect=connect, owner=owner, other=other, jsonb=Jsonb)
        finally:
            # Explicit validated test-only schema, never a database/workspace.
            control.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def register(env, *, user=None, session="session_owner", device="a", generation="generation_00000001"):
    user = user or env.owner
    return env.repo.register(user_id=user.id, session_hash=session, platform="apns", fingerprint="fingerprint_" + device,
        installation_id="installation_000" + device, generation=generation, payload={"token": device * 64, "environment": "production"})


def register_web(env, *, user=None, session="session_owner", device="a", generation="generation_00000001"):
    user = user or env.owner
    return env.repo.register(user_id=user.id, session_hash=session, platform="web", fingerprint="web_fingerprint_" + device,
        installation_id="web_installation_000" + device, generation=generation,
        payload={"endpoint": "https://web.push.apple.com/test-only-" + device,
                 "keys": {"p256dh": "test-only-not-for-provider", "auth": "test-only-not-for-provider"}})


def one(env, query, values=()):
    with env.connect() as c:
        return c.execute(query, values).fetchone()


def execute(env, query, values=()):
    with env.connect() as c:
        c.execute(query, values)


def account_update(env, **values):
    user = env.owner.model_copy(update=values)
    execute(env, "UPDATE auth_accounts SET user_payload=%s WHERE email=%s", (env.jsonb(user.model_dump(mode="json")), user.email))


def event(env, *, identifier="alert_event_one", alert_id="alert_one", episode=1, created_at=None, user=None):
    user = user or env.owner
    now = datetime.now(timezone.utc)
    alert = Alert(id=alert_id, user_id=user.id, spot_id="spot_one", status="triggered",
                  last_evaluated_at=now, last_triggered_at=now, next_check_at=now + timedelta(hours=1))
    env.planning.save_alert(alert)
    execute(env, "UPDATE alert_evaluation_jobs SET episode=%s WHERE alert_id=%s", (episode, alert_id))
    payload = {"id": identifier, "recipient_user_id": user.id, "alert_id": alert_id, "spot_id": alert.spot_id, "type": "surf_alert"}
    execute(env, """INSERT INTO alert_notification_outbox(id,alert_id,recipient_user_id,episode,payload,created_at)
        VALUES(%s,%s,%s,%s,%s,%s)""", (identifier, alert_id, user.id, episode, env.jsonb(payload), created_at or now))
    return alert


def snapshot(env, claim):
    return env.repo.delivery_snapshot(claim, spot_ids={"spot_one", "spot_two"}, email_override=lambda _: False)


def test_registration_bound_to_fresh_verified_owner_and_session(pg_push):
    env = pg_push
    with pytest.raises(PermissionError):
        register(env, user=env.other)
    account_update(env, email_verified=False)
    with pytest.raises(PermissionError):
        register(env)
    account_update(env, banned=True)
    with pytest.raises(PermissionError):
        register(env)
    account_update(env)
    execute(env, "UPDATE auth_session_tokens SET created_at=%s", (datetime.now(timezone.utc) - timedelta(days=181),))
    with pytest.raises(PermissionError):
        register(env)


def test_registration_idempotent_retry_does_not_advance_activation_or_revision(pg_push):
    env = pg_push
    identifier = register(env)
    original = one(env, "SELECT revision,updated_at FROM push_registrations WHERE id=%s", (identifier,))
    assert register(env) == identifier
    assert one(env, "SELECT revision,updated_at FROM push_registrations WHERE id=%s", (identifier,)) == original


def test_active_other_account_endpoint_cannot_be_stolen(pg_push):
    env = pg_push
    identifier = register(env)
    with pytest.raises(ValueError):
        register(env, user=env.other, session="session_other")
    assert one(env, "SELECT user_id FROM push_registrations WHERE id=%s", (identifier,))["user_id"] == env.owner.id
    execute(env, "UPDATE auth_session_tokens SET created_at=%s WHERE token_hash='session_owner'", (datetime.now(timezone.utc) - timedelta(days=181),))
    replacement = register(env, user=env.other, session="session_other")
    assert replacement != identifier
    assert one(env, "SELECT COUNT(*) AS count FROM push_registrations")["count"] == 1


def test_max_five_devices_and_same_installation_replacement(pg_push):
    env = pg_push
    identifiers = [register(env, device=letter) for letter in "abcde"]
    with pytest.raises(ValueError):
        register(env, device="f")
    replacement = env.repo.register(user_id=env.owner.id, session_hash="session_owner", platform="apns",
        fingerprint="replacement", installation_id="installation_000a", generation="generation_new_000",
        payload={"token": "f" * 64, "environment": "production"})
    assert replacement not in identifiers
    assert one(env, "SELECT COUNT(*) AS count FROM push_registrations")["count"] == 5


def test_revoke_foreign_owner_noop_and_old_session_conflict(pg_push):
    env = pg_push
    identifier = register(env)
    env.repo.revoke(identifier, env.other.id, "session_other")
    assert one(env, "SELECT id FROM push_registrations WHERE id=%s", (identifier,))
    with pytest.raises(ValueError):
        env.repo.revoke(identifier, env.owner.id, "some_old_session")
    env.repo.revoke(identifier, env.owner.id, "session_owner")
    env.repo.revoke(identifier, env.owner.id, "session_owner")
    assert one(env, "SELECT id FROM push_registrations WHERE id=%s", (identifier,)) is None


def test_end_to_end_materialization_acceptance_and_outbox_retirement(pg_push):
    env = pg_push
    identifier = register(env)
    event(env)
    assert env.repo.materialize() == 1
    assert env.repo.materialize() == 0
    claim = env.repo.claim()[0]
    ready = snapshot(env, claim)
    assert ready["registration_id"] == identifier
    assert ready["event"] == {"id": "alert_event_one", "recipient_user_id": env.owner.id, "alert_id": "alert_one", "spot_id": "spot_one"}
    env.repo.finish(claim, PushResult("accepted"), ready)
    env.repo.prune()
    row = one(env, "SELECT state,processed_at FROM alert_notification_outbox")
    assert row["state"] == "pending" and row["processed_at"] is not None  # Not falsely labelled device-delivered.
    assert env.repo.materialize() == 0 and env.repo.claim() == []


def test_partial_materialization_does_not_close_other_device_delivery(pg_push):
    env = pg_push
    register(env, device="a")
    register(env, device="b")
    event(env)
    assert env.repo.materialize(limit=1) == 1
    first = env.repo.claim()[0]
    env.repo.finish(first, PushResult("accepted"), snapshot(env, first))
    env.repo.prune()
    assert one(env, "SELECT processed_at FROM alert_notification_outbox")["processed_at"] is None
    assert env.repo.materialize(limit=1) == 1
    second = env.repo.claim()[0]
    assert snapshot(env, second)
    env.repo.finish(second, PushResult("accepted"), snapshot(env, second))
    env.repo.prune()
    assert one(env, "SELECT processed_at FROM alert_notification_outbox")["processed_at"] is not None


def test_new_generation_never_replays_old_event_and_stale_410_preserves_new_registration(pg_push):
    env = pg_push
    identifier = register(env)
    event(env)
    env.repo.materialize()
    claim = env.repo.claim()[0]
    old = snapshot(env, claim)
    assert register(env, generation="generation_new_0001") == identifier
    assert snapshot(env, claim) is None
    env.repo.finish(claim, PushResult("gone"), old)
    assert one(env, "SELECT id FROM push_registrations WHERE id=%s", (identifier,))
    assert env.repo.materialize() == 0
    env.repo.prune()
    assert env.repo.claim() == []


@pytest.mark.parametrize("change", ["logout", "reset", "account_delete", "expired", "banned", "unverified", "free_spot", "alert_off", "alert_edit", "episode", "stale", "tampered_event"])
def test_delivery_rechecks_every_revocation_and_entitlement_boundary(pg_push, change):
    env = pg_push
    register(env)
    alert = event(env)
    env.repo.materialize()
    claim = env.repo.claim()[0]
    assert snapshot(env, claim)
    if change in {"logout", "reset"}:
        execute(env, "DELETE FROM auth_session_tokens WHERE token_hash='session_owner'")
    elif change == "account_delete":
        execute(env, "DELETE FROM auth_accounts WHERE email=%s", (env.owner.email,))
    elif change == "expired":
        execute(env, "UPDATE auth_session_tokens SET created_at=%s WHERE token_hash='session_owner'", (datetime.now(timezone.utc) - timedelta(days=181),))
    elif change == "banned": account_update(env, banned=True)
    elif change == "unverified": account_update(env, email_verified=False)
    elif change == "free_spot": account_update(env, premium=False, subscription_active=False, free_live_spot_id="spot_two")
    elif change in {"alert_off", "alert_edit"}:
        env.planning.save_alert(alert.model_copy(update={"enabled": False} if change == "alert_off" else {"min_wave_height_m": 9}))
    elif change == "episode": execute(env, "UPDATE alert_evaluation_jobs SET episode=2")
    elif change == "stale": execute(env, "UPDATE alert_notification_outbox SET created_at=%s", (datetime.now(timezone.utc) - timedelta(minutes=31),))
    elif change == "tampered_event": execute(env, "UPDATE alert_notification_outbox SET payload=jsonb_set(payload,'{id}','\"other\"')")
    assert snapshot(env, claim) is None


def test_leases_are_single_owner_and_unsent_deferral_does_not_spend_attempts(pg_push):
    env = pg_push
    register(env)
    event(env)
    env.repo.materialize()
    for _ in range(4):
        claim = env.repo.claim()[0]
        assert env.repo.claim() == []
        env.repo.release_unsent({"id": claim["id"], "lease_token": "wrong"})
        assert one(env, "SELECT lease_token FROM push_deliveries")["lease_token"] == claim["lease_token"]
        env.repo.release_unsent(claim)
        assert one(env, "SELECT attempts FROM push_deliveries")["attempts"] == 0
        execute(env, "UPDATE push_deliveries SET next_due_at=NOW()-INTERVAL '1 second'")


def test_provider_retries_are_capped_and_expired_outbox_does_not_exhaust_pending_cap(pg_push):
    env = pg_push
    register(env)
    event(env)
    env.repo.materialize()
    for attempt in range(3):
        claim = env.repo.claim()[0]
        env.repo.finish(claim, PushResult("retry"), snapshot(env, claim))
        execute(env, "UPDATE push_deliveries SET next_due_at=NOW()-INTERVAL '1 second'")
    assert env.repo.claim() == []
    assert one(env, "SELECT state FROM push_deliveries")["state"] == "rejected"
    env.repo.prune()
    assert one(env, "SELECT processed_at FROM alert_notification_outbox")["processed_at"]
    execute(env, "UPDATE alert_notification_outbox SET processed_at=NULL,created_at=NOW()-INTERVAL '31 minutes'")
    env.repo.prune()
    assert one(env, "SELECT processed_at FROM alert_notification_outbox")["processed_at"]


def test_schema_bootstrap_is_repeatable_and_session_deletion_cascades_private_data(pg_push):
    env = pg_push
    env.repo._ensure_schema()
    identifier = register(env)
    event(env)
    env.repo.materialize()
    execute(env, "DELETE FROM auth_session_tokens WHERE token_hash='session_owner'")
    assert one(env, "SELECT id FROM push_registrations WHERE id=%s", (identifier,)) is None
    assert one(env, "SELECT COUNT(*) AS count FROM push_deliveries")["count"] == 0


def test_canary_scope_filters_before_scheduler_materialization_and_delivery_limits(pg_push, monkeypatch):
    env = pg_push
    register(env, user=env.other, session="session_other", device="b")
    # More foreign rows than either one-row probe: their older due/creation
    # ordering must not consume the owner's bounded canary batch.
    for index in range(8):
        event(env, user=env.other, identifier=f"foreign_event_{index}", alert_id=f"foreign_alert_{index}")
    owner_registration = register(env)
    event(env, identifier="owner_event", alert_id="owner_alert")
    execute(env, "UPDATE alert_evaluation_jobs SET next_due_at=NOW()-INTERVAL '5 minutes' WHERE user_id=%s", (env.other.id,))
    execute(env, "UPDATE alert_evaluation_jobs SET next_due_at=NOW()-INTERVAL '1 minute' WHERE user_id=%s", (env.owner.id,))
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "canary")
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", env.owner.id)
    alerts = env.planning.claim_due_alerts(limit=1)
    assert len(alerts) == 1 and alerts[0].user_id == env.owner.id and alerts[0].alert_id == "owner_alert"
    assert one(env, "SELECT COUNT(*) AS count FROM alert_evaluation_jobs WHERE user_id=%s AND lease_token IS NOT NULL", (env.other.id,))["count"] == 0
    assert env.repo.materialize(limit=1) == 1
    assert one(env, "SELECT event_id,registration_id FROM push_deliveries") == {"event_id": "owner_event", "registration_id": owner_registration}
    # Seed older foreign delivery jobs as if they predated a public→canary
    # rollout change, then prove claim itself also scopes BEFORE its LIMIT.
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "public")
    assert env.repo.materialize(limit=20) == 8
    execute(env, """UPDATE push_deliveries AS delivery SET next_due_at=NOW()-INTERVAL '5 minutes'
        FROM alert_notification_outbox AS event WHERE event.id=delivery.event_id AND event.recipient_user_id=%s""", (env.other.id,))
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "canary")
    deliveries = env.repo.claim(limit=1)
    assert len(deliveries) == 1
    assert snapshot(env, deliveries[0])["event"]["recipient_user_id"] == env.owner.id
    assert one(env, """SELECT COUNT(*) AS count FROM push_deliveries AS delivery
        JOIN alert_notification_outbox AS event ON event.id=delivery.event_id
        WHERE event.recipient_user_id=%s AND (delivery.attempts<>0 OR delivery.lease_token IS NOT NULL)""", (env.other.id,))["count"] == 0


def test_disabled_rollout_blocks_registrations_snapshots_and_claims_but_preserves_revoke(pg_push, monkeypatch):
    env = pg_push
    identifier = register(env)
    event(env)
    env.repo.materialize()
    claim = env.repo.claim()[0]
    assert snapshot(env, claim)
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "disabled")
    with pytest.raises(PermissionError):
        register(env, device="b")
    assert snapshot(env, claim) is None
    assert env.repo.materialize() == 0 and env.repo.claim() == []
    assert env.planning.claim_due_alerts() == []
    env.repo.revoke(identifier, env.owner.id, "session_owner")
    assert one(env, "SELECT COUNT(*) AS count FROM push_registrations")["count"] == 0
    assert one(env, "SELECT COUNT(*) AS count FROM push_deliveries")["count"] == 0
    assert one(env, "SELECT COUNT(*) AS count FROM planning_alerts")["count"] == 1


def test_diagnostic_claim_is_atomic_once_and_idempotent_put_cannot_reset_it(pg_push, monkeypatch):
    env = pg_push
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "canary")
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", env.owner.id)
    identifier = register_web(env)
    barrier = Barrier(2)

    def attempt():
        barrier.wait(timeout=5)
        return env.repo.claim_test(registration_id=identifier, user_id=env.owner.id, session_hash="session_owner")

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(attempt) for _ in range(2)]
        claims = [future.result(timeout=10) for future in futures]
    accepted = [claim for claim in claims if claim is not None]
    assert len(accepted) == 1 and claims.count(None) == 1
    assert one(env, "SELECT COUNT(*) AS count FROM push_test_attempts")["count"] == 1
    original = one(env, "SELECT revision,updated_at FROM push_registrations WHERE id=%s", (identifier,))
    assert register_web(env) == identifier
    assert one(env, "SELECT revision,updated_at FROM push_registrations WHERE id=%s", (identifier,)) == original
    assert env.repo.claim_test(registration_id=identifier, user_id=env.owner.id, session_hash="session_owner") is None
    assert env.repo.test_snapshot(accepted[0], user_id=env.owner.id, session_hash="session_owner")
    env.repo.finish_test(accepted[0], "unknown")
    assert env.repo.test_snapshot(accepted[0], user_id=env.owner.id, session_hash="session_owner") is None
    assert env.repo.claim_test(registration_id=identifier, user_id=env.owner.id, session_hash="session_owner") is None


def test_diagnostic_claim_requires_canary_web_and_exact_current_session(pg_push, monkeypatch):
    env = pg_push
    identifier = register_web(env)
    apns = register(env)
    # An explicit public rollout does not grant the diagnostic workflow.
    assert env.repo.claim_test(registration_id=identifier, user_id=env.owner.id, session_hash="session_owner") is None
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "canary")
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", f"{env.owner.id},{env.other.id}")
    execute(env, "INSERT INTO auth_session_tokens(token_hash,email) VALUES(%s,%s)", ("owner_other_session", env.owner.email))
    assert env.repo.claim_test(registration_id=identifier, user_id=env.owner.id, session_hash="owner_other_session") is None
    assert env.repo.claim_test(registration_id=identifier, user_id=env.other.id, session_hash="session_other") is None
    assert env.repo.claim_test(registration_id=apns, user_id=env.owner.id, session_hash="session_owner") is None
    assert one(env, "SELECT COUNT(*) AS count FROM push_test_attempts")["count"] == 0
    claim = env.repo.claim_test(registration_id=identifier, user_id=env.owner.id, session_hash="session_owner")
    assert claim and env.repo.test_snapshot(claim, user_id=env.owner.id, session_hash="session_owner")


@pytest.mark.parametrize("change", [
    "revision", "other_session", "foreign_owner", "rollout_disabled", "rollout_public", "rollout_retargeted",
    "unverified", "banned", "revoke", "logout", "account_delete", "expired_session", "stale_test", "future_test",
    "finished", "wrong_event", "wrong_revision",
])
def test_diagnostic_snapshot_rechecks_owner_session_revision_and_canary_boundaries(pg_push, monkeypatch, change):
    env = pg_push
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "canary")
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", f"{env.owner.id},{env.other.id}")
    identifier = register_web(env)
    claim = env.repo.claim_test(registration_id=identifier, user_id=env.owner.id, session_hash="session_owner")
    assert env.repo.test_snapshot(claim, user_id=env.owner.id, session_hash="session_owner")
    user_id, session_hash = env.owner.id, "session_owner"
    if change == "revision":
        assert register_web(env, generation="generation_new_0001") == identifier
    elif change == "other_session":
        execute(env, "INSERT INTO auth_session_tokens(token_hash,email) VALUES(%s,%s)", ("owner_other_session", env.owner.email))
        session_hash = "owner_other_session"
    elif change == "foreign_owner": user_id, session_hash = env.other.id, "session_other"
    elif change == "rollout_disabled": monkeypatch.setenv("PUSH_ROLLOUT_MODE", "disabled")
    elif change == "rollout_public": monkeypatch.setenv("PUSH_ROLLOUT_MODE", "public")
    elif change == "rollout_retargeted": monkeypatch.setenv("PUSH_CANARY_USER_IDS", env.other.id)
    elif change == "unverified": account_update(env, email_verified=False)
    elif change == "banned": account_update(env, banned=True)
    elif change == "revoke": env.repo.revoke(identifier, env.owner.id, "session_owner")
    elif change == "logout": execute(env, "DELETE FROM auth_session_tokens WHERE token_hash='session_owner'")
    elif change == "account_delete": execute(env, "DELETE FROM auth_accounts WHERE email=%s", (env.owner.email,))
    elif change == "expired_session": execute(env, "UPDATE auth_session_tokens SET created_at=NOW()-INTERVAL '181 days' WHERE token_hash='session_owner'")
    elif change == "stale_test": execute(env, "UPDATE push_test_attempts SET created_at=NOW()-INTERVAL '121 seconds'")
    elif change == "future_test": execute(env, "UPDATE push_test_attempts SET created_at=NOW()+INTERVAL '1 minute'")
    elif change == "finished": env.repo.finish_test(claim, "accepted")
    elif change == "wrong_event": claim = {**claim, "event_id": "another_event"}
    elif change == "wrong_revision": claim = {**claim, "revision": claim["revision"] + 1}
    assert env.repo.test_snapshot(claim, user_id=user_id, session_hash=session_hash) is None


def test_diagnostic_current_revision_marker_survives_pruning_and_session_delete_cascades(pg_push, monkeypatch):
    env = pg_push
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "canary")
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", env.owner.id)
    identifier = register_web(env)
    first = env.repo.claim_test(registration_id=identifier, user_id=env.owner.id, session_hash="session_owner")
    env.repo.finish_test(first, "unknown")
    assert register_web(env, generation="generation_new_0001") == identifier
    second = env.repo.claim_test(registration_id=identifier, user_id=env.owner.id, session_hash="session_owner")
    assert second["revision"] > first["revision"] and second["event_id"] != first["event_id"]
    execute(env, "UPDATE push_test_attempts SET created_at=NOW()-INTERVAL '3 days'")
    env.repo.prune()
    assert one(env, "SELECT revision FROM push_test_attempts WHERE registration_id=%s", (identifier,)) == {"revision": second["revision"]}
    assert env.repo.claim_test(registration_id=identifier, user_id=env.owner.id, session_hash="session_owner") is None
    # The surviving marker prevents replay even though its old claim expired.
    assert env.repo.test_snapshot(second, user_id=env.owner.id, session_hash="session_owner") is None
    execute(env, "DELETE FROM auth_session_tokens WHERE token_hash='session_owner'")
    assert one(env, "SELECT COUNT(*) AS count FROM push_registrations")["count"] == 0
    assert one(env, "SELECT COUNT(*) AS count FROM push_test_attempts")["count"] == 0


def test_diagnostic_reenrollment_to_new_session_invalidates_old_claim(pg_push, monkeypatch):
    env = pg_push
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "canary")
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", env.owner.id)
    identifier = register_web(env)
    first = env.repo.claim_test(registration_id=identifier, user_id=env.owner.id, session_hash="session_owner")
    execute(env, "INSERT INTO auth_session_tokens(token_hash,email) VALUES(%s,%s)", ("owner_new_session", env.owner.email))
    assert register_web(env, session="owner_new_session", generation="generation_new_0001") == identifier
    assert env.repo.test_snapshot(first, user_id=env.owner.id, session_hash="session_owner") is None
    assert env.repo.test_snapshot(first, user_id=env.owner.id, session_hash="owner_new_session") is None
    assert env.repo.claim_test(registration_id=identifier, user_id=env.owner.id, session_hash="session_owner") is None
    fresh = env.repo.claim_test(registration_id=identifier, user_id=env.owner.id, session_hash="owner_new_session")
    assert env.repo.test_snapshot(fresh, user_id=env.owner.id, session_hash="owner_new_session")
