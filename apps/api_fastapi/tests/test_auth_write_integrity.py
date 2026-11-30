"""Auth write interleavings against real repository methods, without live SQL."""
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys
import tempfile
from threading import Barrier, RLock
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("TYDES_DATA_DIR", tempfile.mkdtemp(prefix="tydes-auth-integrity-"))

from app.core.models import User
from app.core.postgres_auth import PostgresAuthRepository
from app.core.store import DemoStore, _hash_password, _hash_token, _verify_password
from app.integrations.revenuecat import RevenueCatSubscription


class Rows:
    def __init__(self, row=None):
        self.row = deepcopy(row)

    def fetchone(self):
        return deepcopy(self.row)


class Database:
    """Execute only the parameterized statements used by the real auth repo."""
    def __init__(self):
        self.accounts, self.sessions, self.proofs = {}, {}, {}
        self.lock = RLock()
        self.after_query = None
        self.fail_query = None
        self.queries = []

    def add(self, name="owner", **fields):
        user = User(id=f"usr_{name}", email=f"{name}@example.com", display_name=name,
                    handle=name, home_region="Bali", locale="en", email_verified=True,
                    **fields)
        self.accounts[str(user.email)] = {"email": str(user.email),
            "password_hash": _hash_password("original-password"),
            "user_payload": user.model_dump(mode="json"), "google_subject": None}
        return user

    def session(self, user, raw):
        self.sessions[_hash_token(raw)] = {"email": str(user.email), "created_at": datetime.now(timezone.utc)}

    def proof(self, user, code="123456", *, age=timedelta()):
        self.proofs[str(user.email)] = {"code": code, "created_at": datetime.now(timezone.utc) - age}

    def connect(self):
        database = self
        class Connection:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            @contextmanager
            def transaction(self):
                with database.lock:
                    saved = deepcopy((database.accounts, database.sessions, database.proofs))
                    try:
                        yield
                    except BaseException:
                        database.accounts, database.sessions, database.proofs = saved
                        raise

            def execute(self, sql, params):
                query = " ".join(sql.lower().split())
                with database.lock:
                    database.queries.append((query, deepcopy(params)))
                    if database.fail_query and database.fail_query(query):
                        raise RuntimeError("synthetic database write failure")
                    result = database.execute(query, params)
                callback = database.after_query
                if callback:
                    callback(query, params, result)
                return result
        return Connection()

    def execute(self, query, params):
        if query.startswith("select") and "join auth_accounts" in query:
            session = self.sessions.get(params[0])
            if session is None or session["created_at"] < params[1]:
                return Rows()
            return Rows(self.accounts.get(session["email"]))
        if query.startswith("select") and "from auth_accounts" in query:
            if "user_payload->>'id'" in query:
                return Rows(next((row for row in self.accounts.values() if row["user_payload"]["id"] == params[0]), None))
            return Rows(self.accounts.get(params[0]))
        if query.startswith("insert into auth_accounts"):
            email, password, payload = params[:3]
            if email in self.accounts:
                return Rows()
            self.accounts[email] = {"email": email, "password_hash": password,
                                    "user_payload": deepcopy(payload), "google_subject": None}
            return Rows({"email": email})
        if query.startswith("delete from auth_accounts"):
            email, user_id = params
            row = self.accounts.get(email)
            if row and row["user_payload"]["id"] == user_id and not row["user_payload"]["email_verified"]:
                del self.accounts[email]
                self.proofs.pop(email, None)
                self.sessions = {key: value for key, value in self.sessions.items() if value["email"] != email}
                return Rows({"email": email})
            return Rows()
        if query.startswith("update auth_accounts"):
            if "set password_hash" in query:
                password, email = params
                self.accounts[email]["password_hash"] = password
                return Rows()
            if "subscription_active" in query or "jsonb_build_object" in query:
                fields, active, override, _, _, user_id = params
                row = next((row for row in self.accounts.values() if row["user_payload"]["id"] == user_id), None)
                if row is None:
                    return Rows()
                payload = row["user_payload"]
                payload.update(deepcopy(fields))
                payload["premium"] = bool(active or override or payload.get("admin_premium"))
                payload["ads_enabled"] = not payload["premium"]
                return Rows({"user_payload": payload})
            fields, email, user_id = params
            row = self.accounts.get(email)
            if row is None or row["user_payload"]["id"] != user_id:
                return Rows()
            if "user_payload = user_payload ||" in query:
                row["user_payload"].update(deepcopy(fields))
            else:
                row["user_payload"] = deepcopy(fields)
            return Rows({"user_payload": row["user_payload"]})
        if query.startswith("insert into auth_session_tokens"):
            token, email = params[:2]
            if len(params) == 4:
                row = self.accounts.get(email)
                expected_id = params[2]
                if row is None or row["user_payload"].get("banned") or (expected_id is not None and row["user_payload"]["id"] != expected_id):
                    return Rows()
            self.sessions[token] = {"email": email, "created_at": datetime.now(timezone.utc)}
            return Rows({"token_hash": token})
        if query.startswith("delete from auth_session_tokens"):
            if "where created_at <" in query:
                self.sessions = {key: value for key, value in self.sessions.items() if value["created_at"] >= params[0]}
            elif "offset 10" in query:
                # None of the fixtures reaches the ordinary ten-session cap.
                pass
            elif "where email" in query:
                self.sessions = {key: value for key, value in self.sessions.items() if value["email"] != params[0]}
            else:
                row = self.sessions.get(params[0])
                if row and row["created_at"] < params[1]:
                    del self.sessions[params[0]]
            return Rows()
        if query.startswith("select code from auth_password_reset_codes"):
            row = self.proofs.get(params[0])
            return Rows(row if row and row["created_at"] >= params[1] else None)
        if query.startswith("delete from auth_password_reset_codes"):
            self.proofs.pop(params[0], None)
            return Rows()
        if "auth_email_verification_codes" in query:
            return Rows()
        raise AssertionError(f"Unexpected fixture SQL: {query}")


@pytest.fixture
def auth_store(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("TYDES_STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setenv("TYDES_PREMIUM_EMAILS", "")
    subject = DemoStore()
    database = Database()
    repository = PostgresAuthRepository.__new__(PostgresAuthRepository)
    repository._connect = database.connect
    repository._jsonb = lambda value: value
    subject.postgres_auth = repository
    subject.postgres_social = subject.postgres_planning = None
    subject.auth_accounts = {}
    subject.session_tokens = {}
    subject.reconcile_alert_policy = lambda *_: None
    sent = []
    monkeypatch.setattr("app.core.store.send_verification_email", lambda email, code: (
        sent.append((email, code)) or SimpleNamespace(configured=True, sent=True)))
    return subject, database, repository, sent


def test_signup_conflict_stops_before_mail_proof_profile_or_session(auth_store):
    subject, database, _, sent = auth_store
    original = database.add("race")
    original_row = deepcopy(database.accounts[str(original.email)])
    def inject_race(query, params, result):
        if query.startswith("select password_hash"):
            database.after_query = None
            # The first lookup saw no account, then another signup won.
            result.row = None
    database.after_query = inject_race
    with pytest.raises(ValueError, match="already exists"):
        subject.signup(str(original.email), "second-password")
    assert database.accounts[str(original.email)] == original_row
    assert sent == [] and database.sessions == {} and database.proofs == {}
    assert str(original.email) not in subject.auth_accounts
    assert not any(query.startswith("update auth_accounts") for query, _ in database.queries)


@pytest.mark.parametrize("postgres", [False, True])
def test_two_simultaneous_signups_only_winner_sends_mail_and_gets_token(auth_store, postgres):
    subject, database, _, sent = auth_store
    barrier = Barrier(2)
    if postgres:
        def both_read_missing(query, params, result):
            if query.startswith("select password_hash") and result.row is None:
                barrier.wait(timeout=5)
        database.after_query = both_read_missing
    else:
        subject.postgres_auth = None
        original_get = subject._get_auth_account
        def get(email):
            result = original_get(email)
            barrier.wait(timeout=5)
            return result
        subject._get_auth_account = get
    def signup(index):
        with subject.request_user_context(None):
            try:
                return subject.signup("same@example.com", f"password-{index}")
            except ValueError as error:
                return error
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(signup, range(2)))
    assert sum(isinstance(item, dict) for item in results) == 1
    assert sum(isinstance(item, ValueError) for item in results) == 1
    assert len(sent) == 1
    assert len(database.sessions if postgres else subject.session_tokens) == 1
    accounts = database.accounts if postgres else subject.auth_accounts
    assert len(accounts) == 1


@pytest.mark.parametrize("postgres", [False, True])
def test_failed_email_rolls_back_only_new_unverified_claim(auth_store, monkeypatch, postgres):
    subject, database, _, _ = auth_store
    existing = database.add()
    if not postgres:
        subject.postgres_auth = None
        subject.auth_accounts[str(existing.email)] = {"password_hash": "unchanged", "user": existing.model_dump(mode="json")}
    monkeypatch.setattr("app.core.store.send_verification_email", lambda *_: SimpleNamespace(configured=True, sent=False))
    with pytest.raises(RuntimeError, match="send verification"):
        subject.signup("failed@example.com", "new-password")
    assert "failed@example.com" not in subject.auth_accounts
    assert "failed@example.com" not in database.accounts
    assert str(existing.email) in (database.accounts if postgres else subject.auth_accounts)
    assert database.sessions == {} and subject.session_tokens == {}


@pytest.mark.parametrize("postgres", [False, True])
def test_password_reset_revokes_all_old_tokens_and_consumes_proof(auth_store, postgres):
    subject, database, _, _ = auth_store
    user = database.add()
    database.session(user, "stolen")
    database.session(user, "second-device")
    database.proof(user)
    other = database.add("other")
    database.session(other, "unrelated")
    if not postgres:
        subject.postgres_auth = None
        subject.auth_accounts = {email: {"password_hash": row["password_hash"], "user": deepcopy(row["user_payload"])}
                                 for email, row in database.accounts.items()}
        subject.session_tokens = {token: row["email"] for token, row in database.sessions.items()}
        subject.password_reset_codes[str(user.email)] = "123456"
    result = subject.reset_password(str(user.email), "123456", "replacement-password")
    assert subject.resolve_session_user("stolen") is None
    assert subject.resolve_session_user("second-device") is None
    assert subject.resolve_session_user("unrelated").id == other.id
    assert subject.resolve_session_user(result.access_token).id == user.id
    with pytest.raises(ValueError, match="reset code"):
        subject.reset_password(str(user.email), "123456", "replay-password")
    account = database.accounts[str(user.email)] if postgres else subject.auth_accounts[str(user.email)]
    assert _verify_password("replacement-password", account["password_hash"])


def test_password_reset_transaction_rolls_back_on_session_insert_failure(auth_store):
    subject, database, _, _ = auth_store
    user = database.add()
    database.session(user, "still-valid")
    database.proof(user)
    before = deepcopy((database.accounts, database.sessions, database.proofs))
    database.fail_query = lambda query: query.startswith("insert into auth_session_tokens")
    with pytest.raises(RuntimeError, match="synthetic"):
        subject.reset_password(str(user.email), "123456", "replacement-password")
    assert (database.accounts, database.sessions, database.proofs) == before
    assert subject.resolve_session_user("still-valid").id == user.id


@pytest.mark.parametrize("age,code", [(timedelta(minutes=31), "123456"), (timedelta(), "wrong"), (timedelta(), "éééé")])
def test_bad_or_expired_reset_does_not_revoke_sessions(auth_store, age, code):
    subject, database, _, _ = auth_store
    user = database.add()
    database.session(user, "existing")
    database.proof(user, age=age)
    before = deepcopy((database.accounts, database.sessions, database.proofs))
    with pytest.raises(ValueError, match="reset code"):
        subject.reset_password(str(user.email), code, "replacement-password")
    assert (database.accounts, database.sessions, database.proofs) == before


def test_concurrent_reset_proof_can_only_be_consumed_once(auth_store):
    subject, database, _, _ = auth_store
    user = database.add()
    database.session(user, "stolen")
    database.proof(user)
    barrier = Barrier(2)
    def reset(index):
        with subject.request_user_context(None):
            barrier.wait(timeout=5)
            try:
                return subject.reset_password(str(user.email), "123456", f"replacement-{index}")
            except ValueError as error:
                return error
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(reset, range(2)))
    assert sum(isinstance(item, ValueError) for item in results) == 1
    assert len(database.sessions) == 1 and str(user.email) not in database.proofs
    assert subject.resolve_session_user("stolen") is None


@pytest.mark.parametrize("operation", ["profile", "favorite", "locale", "unrelated-save"])
def test_inflight_ordinary_write_cannot_undo_newer_ban_billing_or_verification(auth_store, operation):
    subject, database, repository, _ = auth_store
    user = database.add()
    database.session(user, "old-request")
    stale = subject.resolve_session_user("old-request")
    paid = repository.update_subscription_fields(user.id, RevenueCatSubscription(True), email_override=False)
    repository.update_admin_access(user.id, premium=True, banned=True, email_override=False)
    database.accounts[str(user.email)]["user_payload"]["email_verified"] = False
    with subject.request_user_context(stale):
        if operation == "profile":
            subject.update_profile(display_name="New name", handle="owner", bio="New bio", surf_skill="beginner",
                                   home_region="Taiwan", avatar_url=None, cover_url=None)
        elif operation == "favorite":
            subject.add_favorite_spot(subject.spots[0].id)
        elif operation == "locale":
            subject.user.locale = "fr"
            subject._save_current_account_user(fields={"locale"})
        else:
            subject.capture_email("waitlist@example.com")
    current = User.model_validate(database.accounts[str(user.email)]["user_payload"])
    assert paid.subscription_active is True
    assert current.banned and current.admin_premium and current.subscription_active and current.premium
    assert current.email_verified is False
    assert subject.resolve_session_user("old-request") is None


def test_login_cannot_undo_ban_applied_after_password_lookup(auth_store):
    subject, database, repository, _ = auth_store
    user = database.add()
    def ban_after_read(query, params, result):
        if query.startswith("select password_hash"):
            database.after_query = None
            repository.update_admin_access(user.id, premium=None, banned=True, email_override=False)
    database.after_query = ban_after_read
    with subject.request_user_context(None), pytest.raises(ValueError, match="suspended"):
        subject.login(str(user.email), password="original-password")
    assert database.accounts[str(user.email)]["user_payload"]["banned"]
    assert database.sessions == {}


@pytest.mark.parametrize("postgres", [False, True])
def test_old_password_login_cannot_issue_token_after_concurrent_reset(auth_store, postgres):
    subject, database, _, _ = auth_store
    user = database.add()
    database.proof(user)
    database.session(user, "old-device")
    if not postgres:
        subject.postgres_auth = None
        subject.auth_accounts[str(user.email)] = {
            "password_hash": database.accounts[str(user.email)]["password_hash"],
            "user": user.model_dump(mode="json"),
        }
        subject.password_reset_codes[str(user.email)] = "123456"
        subject.session_tokens = {_hash_token("old-device"): str(user.email)}
    original_issue = subject._create_session_token
    replacement = []
    def reset_before_issue(email, **kwargs):
        with subject.request_user_context(None):
            replacement.append(subject.reset_password(str(user.email), "123456", "replacement-password"))
        return original_issue(email, **kwargs)
    subject._create_session_token = reset_before_issue
    with subject.request_user_context(None), pytest.raises(ValueError, match="Sign in again"):
        subject.login(str(user.email), password="original-password")
    assert subject.resolve_session_user("old-device") is None
    assert subject.resolve_session_user(replacement[0].access_token).id == user.id
    assert len(database.sessions if postgres else subject.session_tokens) == 1


@pytest.mark.parametrize("postgres", [False, True])
def test_ban_just_before_session_issuance_does_not_leave_a_usable_token(auth_store, postgres):
    subject, database, _, _ = auth_store
    user = database.add()
    if not postgres:
        subject.postgres_auth = None
        subject.auth_accounts[str(user.email)] = {
            "password_hash": database.accounts[str(user.email)]["password_hash"],
            "user": user.model_dump(mode="json"),
        }
    original_issue = subject._create_session_token
    def ban_before_issue(email, **kwargs):
        subject.set_admin_user_access(user.id, banned=True)
        return original_issue(email, **kwargs)
    subject._create_session_token = ban_before_issue
    with subject.request_user_context(None), pytest.raises(ValueError, match="Sign in again"):
        subject.login(str(user.email), password="original-password")
    assert (database.sessions if postgres else subject.session_tokens) == {}
    assert subject.get_auth_user_by_id(user.id).banned


@pytest.mark.parametrize("postgres", [False, True])
def test_derived_access_refresh_cannot_replace_newer_billing_with_stale_access(auth_store, postgres):
    subject, database, _, _ = auth_store
    user = database.add()
    stale = user.model_copy(update={"ads_enabled": False})
    current = user.model_copy(update={"subscription_active": True, "premium": True, "ads_enabled": False})
    if postgres:
        database.accounts[str(user.email)]["user_payload"] = current.model_dump(mode="json")
    else:
        subject.postgres_auth = None
        subject.auth_accounts[str(user.email)] = {"user": current.model_dump(mode="json")}
    with subject.request_user_context(stale):
        assert subject._apply_email_access_overrides(str(user.email))
        assert subject.user.subscription_active and subject.user.premium and not subject.user.ads_enabled
    payload = (database.accounts[str(user.email)]["user_payload"] if postgres
               else subject.auth_accounts[str(user.email)]["user"])
    assert payload["subscription_active"] and payload["premium"] and not payload["ads_enabled"]


def test_old_identity_cannot_overwrite_recreated_email_or_get_its_session(auth_store):
    subject, database, repository, _ = auth_store
    old = database.add()
    replacement = old.model_copy(update={"id": "usr_recreated", "banned": False})
    database.accounts[str(old.email)]["user_payload"] = replacement.model_dump(mode="json")
    assert repository.save_account_user(str(old.email), old.model_dump(mode="json"), fields={"bio"}) is None
    assert not repository.create_session_hash("old-snapshot-token", str(old.email), expected_user_id=old.id)
    assert database.sessions == {}
    assert database.accounts[str(old.email)]["user_payload"]["id"] == replacement.id


def test_generic_profile_patch_rejects_protected_fields(auth_store):
    _, _, repository, _ = auth_store
    with pytest.raises(ValueError, match="Protected"):
        repository.save_account_user("owner@example.com", {"id": "usr_owner", "banned": False}, fields={"banned"})


def test_favorite_mutations_use_fresh_values_not_request_snapshots(auth_store):
    subject, database, _, _ = auth_store
    user = database.add()
    database.session(user, "session")
    first, second = subject.resolve_session_user("session"), subject.resolve_session_user("session")
    a, b = subject.spots[0].id, subject.spots[1].id
    with subject.request_user_context(first):
        subject.add_favorite_spot(a)
    with subject.request_user_context(second):
        subject.add_favorite_spot(b)
    assert set(database.accounts[str(user.email)]["user_payload"]["favorite_spot_ids"]) == {a, b}


def test_free_spot_cooldown_uses_fresh_locked_account(auth_store):
    subject, database, _, _ = auth_store
    user = database.add()
    database.session(user, "session")
    first, second = subject.resolve_session_user("session"), subject.resolve_session_user("session")
    with subject.request_user_context(first):
        subject.set_free_live_spot(subject.spots[0].id)
    with subject.request_user_context(second), pytest.raises(ValueError, match="change your free premium"):
        subject.set_free_live_spot(subject.spots[1].id)
    assert database.accounts[str(user.email)]["user_payload"]["free_live_spot_id"] == subject.spots[0].id
