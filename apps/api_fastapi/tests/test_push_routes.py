"""HTTP opt-in/ownership contracts without external accounts, keys or sends."""
import hashlib
import os
import tempfile
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
import pytest

os.environ.setdefault("TYDES_DATA_DIR", tempfile.mkdtemp(prefix="tydes-push-routes-tests-"))

from app.core.models import User
from app.core.push_transport import b64url
from app.modules.notifications import router as push


class Repository:
    def __init__(self): self.rows, self.calls, self.error = {}, [], None
    def register(self, **kwargs):
        if self.error: raise self.error
        self.calls.append(kwargs)
        identifier = "push_test_only_" + str(len(self.calls))
        self.rows[identifier] = kwargs
        return identifier
    def revoke(self, identifier, user_id, session_hash):
        if self.error: raise self.error
        row = self.rows.get(identifier)
        if row is None or row["user_id"] != user_id: return False
        if row["session_hash"] != session_hash: raise ValueError("private synthetic metadata")
        del self.rows[identifier]
        return True


class Limiter:
    def __init__(self): self.calls, self.error = [], None
    def enforce(self, *rules):
        self.calls.append(rules)
        if self.error: raise self.error


@pytest.fixture
def runtime(monkeypatch):
    repository, limiter = Repository(), Limiter()
    monkeypatch.setattr(push, "get_push_repository", lambda _: repository)
    monkeypatch.setattr(push, "api_rate_limiter", limiter)
    monkeypatch.setattr(push, "delivery_enabled", lambda: True)
    monkeypatch.setattr(push, "evaluation_enabled", lambda: True)
    monkeypatch.setattr(push, "web_configuration", lambda: (True, "test-only-public-key"))
    monkeypatch.setattr(push, "apns_configuration", lambda: True)
    monkeypatch.setenv("PUSH_APNS_ENVIRONMENT", "production")
    accounts = {
        "test-only-session-A": User(id="user_A", email="a@example.com", display_name="A", handle="a", home_region="", locale="en", email_verified=True),
        "test-only-session-B": User(id="user_B", email="b@example.com", display_name="B", handle="b", home_region="", locale="en", email_verified=True),
        "test-only-unverified": User(id="user_unverified", email="unverified@example.com", display_name="U", handle="u", home_region="", locale="en", email_verified=False),
    }
    app = FastAPI()

    @app.middleware("http")
    async def identity(request, call_next):
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        request.state.user = accounts.get(token)
        return await call_next(request)

    app.include_router(push.router, prefix="/api/v1")
    return SimpleNamespace(client=TestClient(app), repository=repository, limiter=limiter,
        first={"Authorization": "Bearer test-only-session-A"}, second={"Authorization": "Bearer test-only-session-B"})


def web_payload():
    private = ec.generate_private_key(ec.SECP256R1())
    point = private.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return {"platform": "web", "installation_id": "installation_test_only_123", "generation": "generation_test_only_12345",
            "subscription": {"endpoint": "https://web.push.apple.com/test-only-subscription", "keys": {"p256dh": b64url(point), "auth": b64url(b"test-only-secret")}, "expirationTime": None}}


def apns_payload(environment="production"):
    return {"platform": "apns", "installation_id": "installation_test_only_123", "generation": "generation_test_only_12345", "token": "a" * 64, "environment": environment}


@pytest.mark.parametrize("method,path", [("get", "/config"), ("put", "/subscriptions"), ("delete", "/subscriptions/push_test_only")])
def test_push_api_requires_verified_identity(runtime, method, path):
    call = getattr(runtime.client, method)
    kwargs = {"json": web_payload()} if method == "put" else {}
    assert call("/api/v1/notifications/push" + path, **kwargs).status_code == 401
    assert call("/api/v1/notifications/push" + path, headers={"Authorization": "Bearer test-only-unverified"}, **kwargs).status_code == 403
    assert runtime.repository.calls == []


def test_config_is_private_no_store_and_returns_public_material_only(runtime):
    response = runtime.client.get("/api/v1/notifications/push/config", headers=runtime.first)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    assert response.json() == {"delivery_enabled": True, "web": {"configured": True, "public_key": "test-only-public-key"}, "apns": {"configured": True}}
    rules = runtime.limiter.calls[-1]
    assert rules[0].key == "user_A" and rules[1].key == "testclient"


@pytest.mark.parametrize("failure", [None, RuntimeError("private synthetic database URL")])
def test_unavailable_repository_does_not_advertise_configured_delivery(runtime, monkeypatch, failure):
    def repository(_):
        if failure: raise failure
        return None
    monkeypatch.setattr(push, "get_push_repository", repository)
    response = runtime.client.get("/api/v1/notifications/push/config", headers=runtime.first)
    assert response.status_code == 200
    assert response.json() == {"delivery_enabled": False, "web": {"configured": False, "public_key": None}, "apns": {"configured": False}}
    assert "private synthetic" not in response.text


@pytest.mark.parametrize("flag", ["delivery_enabled", "evaluation_enabled"])
def test_operator_off_flag_prevents_registration_even_with_existing_os_permission(runtime, monkeypatch, flag):
    monkeypatch.setattr(push, flag, lambda: False)
    response = runtime.client.put("/api/v1/notifications/push/subscriptions", headers=runtime.first, json=web_payload())
    assert response.status_code == 503 and runtime.repository.calls == []
    assert runtime.client.get("/api/v1/notifications/push/config", headers=runtime.first).json()["delivery_enabled"] is False


def test_web_registration_binds_server_identity_and_hashes_current_session(runtime):
    response = runtime.client.put("/api/v1/notifications/push/subscriptions", headers=runtime.first, json=web_payload())
    assert response.status_code == 200
    assert set(response.json()) == {"id"}
    row = runtime.repository.calls[0]
    assert row["user_id"] == "user_A"
    assert row["session_hash"] == hashlib.sha256(b"test-only-session-A").hexdigest()
    assert row["platform"] == "web" and row["fingerprint"] == hashlib.sha256(row["payload"]["endpoint"].encode()).hexdigest()
    assert "test-only-session-A" not in str(row)
    assert "endpoint" not in response.text and "test-only-secret" not in response.text


@pytest.mark.parametrize("mutate", [
    lambda p: p.update(user_id="other_user"), lambda p: p.update(platform="unknown"),
    lambda p: p.update(generation="short"), lambda p: p.update(token="a" * 64),
    lambda p: p["subscription"].update(private_key="must-not-be-accepted"),
    lambda p: p["subscription"]["keys"].update(extra="must-not-be-accepted"),
    lambda p: p["subscription"]["keys"].update(auth="x" * 1000),
])
def test_registration_body_is_strict_bounded_and_cannot_choose_another_owner(runtime, mutate):
    payload = web_payload()
    mutate(payload)
    response = runtime.client.put("/api/v1/notifications/push/subscriptions", headers=runtime.first, json=payload)
    assert response.status_code == 422 and runtime.repository.calls == []


def test_allowlisted_endpoint_and_real_curve_validation_happen_before_repository(runtime):
    for endpoint in ["http://127.0.0.1/private", "https://web.push.apple.com.evil.example/test-only-subscription"]:
        payload = web_payload()
        payload["subscription"]["endpoint"] = endpoint
        assert runtime.client.put("/api/v1/notifications/push/subscriptions", headers=runtime.first, json=payload).status_code == 409
    payload = web_payload()
    payload["subscription"]["keys"]["p256dh"] = b64url(b"\x04" + b"\x00" * 64)
    assert runtime.client.put("/api/v1/notifications/push/subscriptions", headers=runtime.first, json=payload).status_code == 409
    assert runtime.repository.calls == []


def test_apns_registration_must_match_server_environment(runtime):
    assert runtime.client.put("/api/v1/notifications/push/subscriptions", headers=runtime.first, json=apns_payload("sandbox")).status_code == 503
    response = runtime.client.put("/api/v1/notifications/push/subscriptions", headers=runtime.first, json=apns_payload())
    assert response.status_code == 200
    row = runtime.repository.calls[0]
    assert row["fingerprint"] == hashlib.sha256(("production:" + "a" * 64).encode()).hexdigest()
    assert "token" not in response.text


@pytest.mark.parametrize("error,status", [(PermissionError("private synthetic metadata"), 401), (ValueError("private synthetic metadata"), 409), (RuntimeError("private synthetic metadata"), 503)])
def test_repository_failures_never_return_fake_registration_or_private_exception_text(runtime, error, status):
    runtime.repository.error = error
    response = runtime.client.put("/api/v1/notifications/push/subscriptions", headers=runtime.first, json=web_payload())
    assert response.status_code == status and "private synthetic" not in response.text


def test_revoke_is_owner_and_session_scoped_without_leaking_foreign_existence(runtime):
    registered = runtime.client.put("/api/v1/notifications/push/subscriptions", headers=runtime.first, json=web_payload()).json()["id"]
    assert runtime.client.delete("/api/v1/notifications/push/subscriptions/" + registered, headers=runtime.second).status_code == 204
    assert registered in runtime.repository.rows
    assert runtime.client.delete("/api/v1/notifications/push/subscriptions/" + registered, headers=runtime.first).status_code == 204
    assert registered not in runtime.repository.rows
    assert runtime.client.delete("/api/v1/notifications/push/subscriptions/" + registered, headers=runtime.first).status_code == 204


def test_revoke_of_changed_owned_registration_reports_conflict_not_success(runtime):
    registered = runtime.client.put("/api/v1/notifications/push/subscriptions", headers=runtime.first, json=web_payload()).json()["id"]
    runtime.repository.rows[registered]["session_hash"] = "other-test-session"
    response = runtime.client.delete("/api/v1/notifications/push/subscriptions/" + registered, headers=runtime.first)
    assert response.status_code == 409 and registered in runtime.repository.rows


@pytest.mark.parametrize("status", [429, 503])
def test_account_and_ip_limit_failure_stops_configuration_and_enrollment(runtime, status):
    runtime.limiter.error = HTTPException(status, "limit unavailable", headers={"Retry-After": "15"})
    for response in [runtime.client.get("/api/v1/notifications/push/config", headers=runtime.first),
                     runtime.client.put("/api/v1/notifications/push/subscriptions", headers=runtime.first, json=web_payload())]:
        assert response.status_code == status
    assert runtime.repository.calls == []
