"""Canary scope must not depend on credentials, handles or external accounts."""
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest

from app.core.models import User
from app.core.push_repository import PushRepository
from app.core.push_rollout import allowed_user_ids, allows_canary_user, allows_user


@pytest.fixture(autouse=True)
def isolated_rollout(monkeypatch):
    monkeypatch.delenv("PUSH_ROLLOUT_MODE", raising=False)
    monkeypatch.delenv("PUSH_CANARY_USER_IDS", raising=False)


def test_default_is_disabled_even_with_a_canary_list(monkeypatch):
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", "usr_owner")
    assert allowed_user_ids() == frozenset()
    assert not allows_user("usr_owner")


@pytest.mark.parametrize("mode", ["", "enabled", "true", "canery", "public,canary", "public\ncanary"])
def test_unknown_mode_never_means_public(monkeypatch, mode):
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", mode)
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", "usr_owner")
    assert allowed_user_ids() == frozenset()
    assert not allows_user("usr_owner")


def test_public_requires_explicit_mode_and_canary_ids_are_not_an_override(monkeypatch):
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "public")
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", "not-an-email@example.com")
    assert allowed_user_ids() is None
    assert allows_user("usr_owner") and allows_user("usr_other")
    assert not allows_canary_user("usr_owner")


def test_canary_uses_bounded_exact_case_sensitive_identifiers(monkeypatch):
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "canary")
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", " usr_owner,usr_Second-Account,usr_owner ")
    assert allowed_user_ids() == frozenset({"usr_owner", "usr_Second-Account"})
    assert allows_user("usr_owner") and allows_user("usr_Second-Account")
    assert allows_canary_user("usr_owner") and not allows_canary_user("usr_other")
    assert not allows_user("usr_owner_other") and not allows_user("USR_OWNER")
    assert not allows_user("usr_second-account")


@pytest.mark.parametrize("identifiers", [
    "", " ", ",", "usr_owner,", ",usr_owner", "usr_owner,,usr_other",
    "reviewer@tydes.io", "@reviewer", "usr owner", "usr_owner\nusr_other",
    "usr_owner;usr_other", "' OR TRUE --", "usr_💻", "u" * 161,
    ",".join("usr_" + str(index) for index in range(11)), "x" * 2049,
])
def test_bad_or_oversized_canary_configuration_denies_everyone(monkeypatch, identifiers):
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "canary")
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", identifiers)
    assert allowed_user_ids() == frozenset()
    assert not allows_user("usr_owner")


def test_ten_valid_canary_ids_are_accepted_and_environment_changes_are_not_cached(monkeypatch):
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "canary")
    identifiers = {"usr_" + str(index) for index in range(10)}
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", ",".join(sorted(identifiers)))
    assert allowed_user_ids() == frozenset(identifiers)
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", "usr_new")
    assert not allows_user("usr_0") and allows_user("usr_new")
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "disabled")
    assert not allows_user("usr_new")


@pytest.mark.parametrize("identifier", [None, 12, "", "user@example.com", "usr owner", "a" * 161])
def test_even_public_mode_rejects_invalid_owner_identifiers(monkeypatch, identifier):
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "public")
    assert not allows_user(identifier)


class Rows:
    def __init__(self, rows=()): self.rows = list(rows)
    def fetchall(self): return self.rows
    def fetchone(self): return self.rows[0] if self.rows else None


def repository_with_rows(rows=()):
    queries = []
    @contextmanager
    def connect():
        class Connection:
            def execute(self, query, params=()):
                queries.append((query, params))
                return Rows(rows)
        yield Connection()
    repository = object.__new__(PushRepository)
    repository._connect = connect
    return repository, queries


def test_disabled_repository_does_not_materialize_or_claim_any_rows():
    repository, queries = repository_with_rows()
    assert repository.materialize() == 0 and repository.claim() == []
    assert queries == []


@pytest.mark.parametrize("method", ["materialize", "claim"])
def test_repository_canary_filters_before_limit_with_bound_parameters(monkeypatch, method):
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "canary")
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", "usr_owner,usr_second")
    repository, queries = repository_with_rows()
    getattr(repository, method)(limit=1)
    assert len(queries) == 1
    query, params = queries[0]
    assert query.index("event.recipient_user_id=ANY(%s)") < query.index("LIMIT %s")
    assert params[-2] == ["usr_owner", "usr_second"] and params[-1] == 1
    assert "usr_owner" not in query and "usr_second" not in query
    assert query.count("%s") == len(params)


@pytest.mark.parametrize("method", ["materialize", "claim"])
def test_repository_explicit_public_query_has_no_canary_filter(monkeypatch, method):
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "public")
    repository, queries = repository_with_rows()
    getattr(repository, method)(limit=1)
    query, params = queries[0]
    assert "ANY(%s)" not in query and params[-1] == 1
    assert query.count("%s") == len(params)


def user():
    return User(id="usr_owner", email="owner@example.com", display_name="Owner", handle="owner",
                home_region="", locale="en", email_verified=True)


def test_registration_rechecks_rollout_against_fresh_database_owner(monkeypatch):
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "canary")
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", "usr_other")
    repository, queries = repository_with_rows([{"user_payload": user().model_dump(mode="json")}])
    with pytest.raises(PermissionError):
        repository.register(user_id="usr_owner", session_hash="test-only-session", platform="apns",
            fingerprint="test-only-fingerprint", installation_id="installation_test_only",
            generation="generation_test_only", payload={"token": "a" * 64, "environment": "production"})
    assert len(queries) == 1 and "SELECT accounts.user_payload" in queries[0][0]


def test_delivery_snapshot_rejects_disallowed_fresh_owner_before_alert_reads(monkeypatch):
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "canary")
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", "usr_other")
    now = datetime.now(timezone.utc)
    row = {"event_state": "pending", "event_created_at": now, "session_created_at": now,
           "user_id": "usr_owner", "recipient_user_id": "usr_owner", "revision": 1,
           "delivery_revision": 1, "configuration": "config", "current_configuration": "config",
           "episode": 1, "current_episode": 1, "user_payload": user().model_dump(mode="json")}
    repository, queries = repository_with_rows([row])
    assert repository.delivery_snapshot({"id": "delivery_test_only", "lease_token": "lease_test_only"},
        spot_ids={"spot_test_only"}, email_override=lambda _: False) is None
    assert len(queries) == 1
