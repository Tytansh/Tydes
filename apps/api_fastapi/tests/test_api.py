from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
from threading import Barrier
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault(
    "TYDES_DATA_DIR",
    tempfile.mkdtemp(prefix="tydes-test-state-"),
)

from app.main import app
from app.core import email_sender
from app.core.models import Alert, SocialPost, SurfWindowForecast, SurfWindowHour, TideForecast, Trip
from app.core.media_uploads import MediaUploadLedger, UploadLimits, UploadReservation
from app.core.persistent_cache import CachedJson
from app.core.rate_limit import api_rate_limiter
from app.core.store import store
from app.integrations.tide_providers.tidecheck import TideCheckProvider
from app.integrations.weather_providers.open_meteo import OpenMeteoMarineProvider

client = TestClient(app)


@pytest.fixture(autouse=True)
def reset_api_rate_limits(monkeypatch):
    # Test accounts receive explicit grants, never special access from email patterns.
    monkeypatch.setenv("TYDES_PREMIUM_EMAILS", "demo+premium@surftravel.app")
    api_rate_limiter.clear()
    yield
    api_rate_limiter.clear()


def _stub_email_senders(monkeypatch):
    deliveries = {"verification": {}, "reset": {}}

    def deliver(kind, email, code):
        deliveries[kind][email] = code
        return SimpleNamespace(configured=True, sent=True, error=None)

    monkeypatch.setattr(
        "app.core.store.send_verification_email",
        lambda email, code: deliver("verification", email, code),
    )
    monkeypatch.setattr(
        "app.core.store.send_password_reset_email",
        lambda email, code: deliver("reset", email, code),
    )
    return deliveries


def _signup_access_token(monkeypatch, email: str) -> str:
    deliveries = _stub_email_senders(monkeypatch)
    response = client.post(
        "/api/v1/auth/signup",
        json={
            "email": email,
            "password": "longboard123",
            "locale": "en",
        },
    )
    assert response.status_code == 200, response.text
    # Feature tests use an explicitly verified account. Signup/verification
    # behavior is tested separately with the original unverified session.
    token = response.json()["session"]["access_token"]
    verified = client.post(
        "/api/v1/auth/email-verification/confirm",
        headers={"Authorization": f"Bearer {token}"},
        json={"code": deliveries["verification"][email]},
    )
    assert verified.status_code == 200, verified.text
    return token


def _verified_headers(monkeypatch, *, premium=False, free_live_spot_id=None):
    email = f"private-{secrets.token_hex(6)}@example.com"
    if premium:
        monkeypatch.setenv("TYDES_PREMIUM_EMAILS", email)
    token = _signup_access_token(monkeypatch, email)
    if free_live_spot_id is not None:
        user = store.resolve_session_user(token)
        user.free_live_spot_id = free_live_spot_id
        store._save_auth_account_user(email, user)
    return {"Authorization": f"Bearer {token}"}


def test_subscription_sync_is_verified_and_scoped_to_signed_in_account(tmp_path, monkeypatch):
    from app.integrations.revenuecat import RevenueCatSubscription
    from app.modules.billing import router as billing

    monkeypatch.setattr(store, "state_file", tmp_path / "billing.json")
    monkeypatch.setattr(store, "auth_accounts", {})
    monkeypatch.setattr(store, "session_tokens", {})
    alice_token = _signup_access_token(monkeypatch, "billing-alice@example.com")
    bob_token = _signup_access_token(monkeypatch, "billing-bob@example.com")
    alice = store.resolve_session_user(alice_token)
    bob = store.resolve_session_user(bob_token)
    future = datetime.now(timezone.utc) + timedelta(days=30)
    verified_ids = []

    async def verify(user_id):
        verified_ids.append(user_id)
        return RevenueCatSubscription(user_id == alice.id, expires_at=future)

    monkeypatch.setattr(billing, "fetch_revenuecat_subscription", verify)
    assert client.post("/api/v1/billing/sync-revenuecat").status_code == 401
    response = client.post("/api/v1/billing/sync-revenuecat", headers={"Authorization": f"Bearer {alice_token}"}, json={"user_id": bob.id, "premium": True})
    assert response.status_code == 200
    assert response.json()["premium"] is True
    assert verified_ids == [alice.id]
    assert store.resolve_session_user(alice_token).premium is True
    assert store.resolve_session_user(bob_token).premium is False
    assert store.resolve_session_user(alice_token).subscription_expires_at == future


def test_premium_plan_is_ad_free_and_premium_accounts_receive_no_ads(tmp_path, monkeypatch):
    from app.integrations.revenuecat import RevenueCatSubscription

    monkeypatch.setattr(store, "state_file", tmp_path / "ad-free.json")
    monkeypatch.setattr(store, "auth_accounts", {})
    monkeypatch.setattr(store, "session_tokens", {})
    token = _signup_access_token(monkeypatch, "ad-free-subscriber@example.com")
    headers = {"Authorization": f"Bearer {token}"}
    plan = next(item for item in client.get("/api/v1/billing/plans", headers=headers).json() if item["id"] == "premium")
    assert "Ad-free experience" in plan["features"]
    assert "Ad-light experience" not in plan["features"]
    user = store.resolve_session_user(token)
    with store.request_user_context(user):
        store.set_subscription_status(RevenueCatSubscription(True))
    assert store.resolve_session_user(token).ads_enabled is False
    response = client.get("/api/v1/ads", headers={"Authorization": "Bearer " + token})
    assert response.status_code == 200 and response.json() == []


def test_expired_subscription_is_revoked_but_admin_grants_survive(tmp_path, monkeypatch):
    from app.integrations.revenuecat import RevenueCatSubscription
    monkeypatch.setattr(store, "state_file", tmp_path / "expiration.json")
    token = _signup_access_token(monkeypatch, "billing-expired@example.com")
    user = store.resolve_session_user(token)
    yesterday = datetime.now(timezone.utc) - timedelta(days=1)
    with store.request_user_context(user):
        store.set_subscription_status(RevenueCatSubscription(True, expires_at=yesterday))
    assert store.resolve_session_user(token).premium is False
    store.set_admin_user_access(user.id, premium=True)
    assert store.resolve_session_user(token).premium is True
    with store.request_user_context(store.resolve_session_user(token)):
        store.set_subscription_status(RevenueCatSubscription(False))
    assert store.resolve_session_user(token).premium is True


def test_billing_config_only_returns_public_web_key(monkeypatch):
    token = _signup_access_token(monkeypatch, "billing-config@example.com")
    headers = {"Authorization": f"Bearer {token}"}
    monkeypatch.setenv("REVENUECAT_SECRET_API_KEY", "server-must-not-leak")
    monkeypatch.setenv("REVENUECAT_WEB_API_KEY", "sk_accidentally-used-secret")
    assert client.get("/api/v1/billing/config").status_code == 401
    response = client.get("/api/v1/billing/config", headers=headers)
    assert response.json() == {"web_api_key": "", "web_enabled": False, "verification_ready": True}
    monkeypatch.setenv("REVENUECAT_WEB_API_KEY", "rcb_public_web_identifier")
    # A saved SDK key alone must not open public purchases.
    assert client.get("/api/v1/billing/config", headers=headers).json()["web_enabled"] is False
    monkeypatch.setenv("REVENUECAT_WEB_CHECKOUT_ENABLED", "true")
    assert client.get("/api/v1/billing/config", headers=headers).json() == {
        "web_api_key": "rcb_public_web_identifier", "web_enabled": True, "verification_ready": True,
    }
    monkeypatch.setenv("REVENUECAT_WEB_API_KEY", "strp_public_stripe_web_identifier")
    assert client.get("/api/v1/billing/config", headers=headers).json()["web_enabled"] is True
    monkeypatch.delenv("REVENUECAT_SECRET_API_KEY")
    monkeypatch.delenv("REVENUECAT_REST_API_KEY", raising=False)
    assert client.get("/api/v1/billing/config", headers=headers).json()["web_enabled"] is False


def test_web_checkout_can_be_restricted_to_explicit_test_accounts(monkeypatch):
    token = _signup_access_token(monkeypatch, "billing-allowed@example.com")
    other = _signup_access_token(monkeypatch, "billing-not-allowed@example.com")
    monkeypatch.setenv("REVENUECAT_SECRET_API_KEY", "test-server-secret")
    monkeypatch.setenv("REVENUECAT_WEB_API_KEY", "rcb_public_web_identifier")
    monkeypatch.setenv("REVENUECAT_WEB_CHECKOUT_ENABLED", "false")
    monkeypatch.setenv("REVENUECAT_WEB_CHECKOUT_USER_IDS", store.resolve_session_user(token).id)
    assert client.get("/api/v1/billing/config", headers={"Authorization": f"Bearer {token}"}).json()["web_enabled"] is True
    result = client.get("/api/v1/billing/config", headers={"Authorization": f"Bearer {other}"}).json()
    assert result["web_enabled"] is False and result["web_api_key"] == ""


def test_billing_webhook_auth_scope_retries_and_current_state(tmp_path, monkeypatch):
    from app.integrations.revenuecat import RevenueCatSubscription, RevenueCatVerificationError
    from app.modules.billing import webhook

    monkeypatch.setattr(store, "state_file", tmp_path / "webhooks.json")
    monkeypatch.setattr(store, "auth_accounts", {})
    monkeypatch.setattr(store, "session_tokens", {})
    monkeypatch.setattr(store, "billing_webhook_receipts", {})
    monkeypatch.setenv("REVENUECAT_WEBHOOK_AUTHORIZATION", "Bearer unit-test-webhook-secret")
    monkeypatch.delenv("REVENUECAT_WEBHOOK_SIGNING_SECRET", raising=False)
    alice_token = _signup_access_token(monkeypatch, "webhook-alice@example.com")
    bob_token = _signup_access_token(monkeypatch, "webhook-bob@example.com")
    alice = store.resolve_session_user(alice_token)
    bob = store.resolve_session_user(bob_token)
    path = "/api/v1/billing/webhooks/revenuecat"
    headers = {"Authorization": "Bearer unit-test-webhook-secret"}
    event = {"event": {"id": "purchase-1", "type": "INITIAL_PURCHASE", "environment": "PRODUCTION", "app_user_id": alice.id}}
    calls = []
    active = True
    unavailable = False

    async def verify(user_id):
        calls.append(user_id)
        if unavailable:
            raise RevenueCatVerificationError("Unavailable")
        return RevenueCatSubscription(active, expires_at=datetime.now(timezone.utc) + timedelta(days=20))

    monkeypatch.setattr(webhook, "fetch_revenuecat_subscription", verify)
    assert client.post(path, json=event).status_code == 401
    assert calls == []
    assert client.post(path, headers=headers, json=event).json()["status"] == "processed"
    assert calls == [alice.id]
    assert store.resolve_session_user(alice_token).premium is True
    assert store.resolve_session_user(bob_token).premium is False
    assert client.post(path, headers=headers, json=event).json()["status"] == "already_processed"
    assert calls == [alice.id]
    # A normal cancellation retains access while RevenueCat still reports paid time.
    event["event"].update(id="cancel-1", type="CANCELLATION")
    assert client.post(path, headers=headers, json=event).status_code == 200
    assert store.resolve_session_user(alice_token).premium is True
    # Failed verification must be retried, not acknowledged or treated as expiry.
    unavailable = True
    event["event"].update(id="expiry-1", type="EXPIRATION")
    assert client.post(path, headers=headers, json=event).status_code == 503
    assert not store.billing_event_completed("expiry-1")
    assert store.resolve_session_user(alice_token).premium is True
    unavailable = False
    active = False
    assert client.post(path, headers=headers, json=event).status_code == 200
    assert store.resolve_session_user(alice_token).premium is False
    # An old renewal event cannot restore refunded/expired access.
    event["event"].update(id="late-renewal", type="RENEWAL")
    assert client.post(path, headers=headers, json=event).status_code == 200
    assert store.resolve_session_user(alice_token).premium is False
    # Transfers refresh both sides, and an authenticated session is not a webhook credential.
    event["event"] = {"id": "transfer-1", "type": "TRANSFER", "environment": "PRODUCTION", "transferred_from": [alice.id], "transferred_to": [bob.id]}
    assert client.post(path, headers={"Authorization": f"Bearer {bob_token}"}, json=event).status_code == 401
    assert client.post(path, headers=headers, json=event).status_code == 200
    assert calls[-2:] == sorted([alice.id, bob.id])
    assert json.loads(store.state_file.read_text())["billing_webhook_receipts"]["transfer-1"]


def test_billing_webhook_signature_and_environment(monkeypatch):
    import hashlib
    import hmac
    import time
    from app.modules.billing import webhook

    monkeypatch.delenv("REVENUECAT_WEBHOOK_AUTHORIZATION", raising=False)
    monkeypatch.setenv("REVENUECAT_WEBHOOK_SIGNING_SECRET", "unit-test-signing-secret")
    path = "/api/v1/billing/webhooks/revenuecat"
    body = json.dumps({"event": {"id": "test-signature", "type": "TEST"}}).encode()

    def sign(timestamp, data=body):
        signature = hmac.new(b"unit-test-signing-secret", str(timestamp).encode() + b"." + data, hashlib.sha256).hexdigest()
        return {"X-RevenueCat-Webhook-Signature": f"t={timestamp},v1={signature}"}

    now = int(time.time())
    assert client.post(path, content=body, headers=sign(now)).json()["status"] == "test_received"
    assert client.post(path, content=body + b" ", headers=sign(now)).status_code == 401
    assert client.post(path, content=body, headers=sign(now - 301)).status_code == 401
    assert client.post(path, content=b"x" * (64 * 1024 + 1)).status_code == 413
    body = json.dumps({"event": {"id": "sandbox-notification", "type": "INITIAL_PURCHASE", "environment": "SANDBOX", "app_user_id": "usr_unknown"}}).encode()
    assert client.post(path, content=body, headers=sign(now, body)).json()["status"] == "ignored_environment"


def test_subscription_refreshes_when_cached_period_ends(tmp_path, monkeypatch):
    from app.integrations import revenuecat
    monkeypatch.setattr(store, "state_file", tmp_path / "renewal.json")
    token = _signup_access_token(monkeypatch, "billing-renewal@example.com")
    user = store.resolve_session_user(token)
    with store.request_user_context(user):
        store.set_subscription_status(revenuecat.RevenueCatSubscription(True, datetime.now(timezone.utc) - timedelta(seconds=1)))
    monkeypatch.setenv("REVENUECAT_SECRET_API_KEY", "test-server-secret")

    async def verify(user_id):
        return revenuecat.RevenueCatSubscription(True, datetime.now(timezone.utc) + timedelta(days=30))

    monkeypatch.setattr(revenuecat, "fetch_revenuecat_subscription", verify)
    assert client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {token}"}).json()["premium"] is True


def test_email_name_cannot_grant_paid_access(monkeypatch):
    token = _signup_access_token(monkeypatch, "premium@not-an-admin.example.com")
    assert store.resolve_session_user(token).premium is False
    token2 = _signup_access_token(monkeypatch, "free+premium@not-an-admin.example.com")
    assert store.resolve_session_user(token2).premium is False
    token3 = _signup_access_token(monkeypatch, "arbitrary+premium@surftravel.app")
    assert store.resolve_session_user(token3).premium is False


def test_account_read_refreshes_subscription_once_per_hour(tmp_path, monkeypatch):
    from app.integrations import revenuecat
    monkeypatch.setattr(store, "state_file", tmp_path / "refresh.json")
    token = _signup_access_token(monkeypatch, "billing-refresh@example.com")
    monkeypatch.setenv("REVENUECAT_SECRET_API_KEY", "test-server-secret")
    calls = []

    async def verify(user_id):
        calls.append(user_id)
        return revenuecat.RevenueCatSubscription(True, expires_at=datetime.now(timezone.utc) + timedelta(days=10))

    monkeypatch.setattr(revenuecat, "fetch_revenuecat_subscription", verify)
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/v1/users/me", headers=headers).json()["premium"] is True
    assert client.get("/api/v1/users/me", headers=headers).json()["premium"] is True
    assert len(calls) == 1


def test_event_map_feed_filters_before_limit_and_respects_visibility(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "state_file", tmp_path / "events-state.json")
    monkeypatch.setattr(store, "auth_accounts", {})
    monkeypatch.setattr(store, "session_tokens", {})
    token = _signup_access_token(monkeypatch, "events-viewer@example.com")
    viewer = store.resolve_session_user(token)
    monkeypatch.setattr(store, "followed_user_ids", {"event_friend"})
    monkeypatch.setattr(store, "blocked_user_ids", {"event_blocked"})
    today = datetime.now(timezone.utc).date()

    def event(post_id, owner="event_host", visibility="public", **changes):
        return SocialPost(
            id=post_id, user_id=owner, author_name="Event host",
            post_type=changes.pop("post_type", "surf_plan"), visibility=visibility,
            body="Test meetup", spot_id="spot_balangan",
            meetup_date=changes.pop("meetup_date", today + timedelta(days=2)),
            created_at=datetime.now(timezone.utc) - timedelta(days=10),
            **changes,
        )

    events = [
        event("public_event"),
        event("own_event", viewer.id, "followers"),
        event("friend_event", "event_friend", "followers"),
        event("private_event", "event_stranger", "followers"),
        event("blocked_event", "event_blocked"),
        event("expired", meetup_date=today - timedelta(days=1)),
        event("ongoing", meetup_date=today - timedelta(days=1), meetup_end_date=today + timedelta(days=1)),
        event("undated", meetup_date=None),
    ]
    # General posts created more recently must not crowd older events off the map.
    recent = [event(f"general_{i}", post_type="general", meetup_date=None) for i in range(80)]
    monkeypatch.setattr(store, "posts", recent + events)
    assert client.get("/api/v1/social/events").status_code == 401
    response = client.get("/api/v1/social/events", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert {item["id"] for item in response.json()} == {
        "public_event", "own_event", "friend_event", "ongoing",
    }
    limited = client.get("/api/v1/social/events?limit=1", headers={"Authorization": f"Bearer {token}"})
    assert [item["id"] for item in limited.json()] == ["ongoing"]


def test_profile_picture_and_cover_uploads_are_retained(monkeypatch):
    token = _signup_access_token(monkeypatch, "profile-media@example.com")
    profile = client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {token}"},
    ).json()
    now = datetime.now(timezone.utc)
    ledger = MediaUploadLedger()
    limits = UploadLimits(
        uploads_per_minute=10,
        videos_per_user_day=10,
        media_per_user_day=10,
        user_bytes_per_day=10_000,
        user_retained_bytes=100_000,
        global_bytes_per_day=100_000,
        global_uploads_per_day=100,
        global_retained_bytes=100_000,
    )
    avatar = UploadReservation(
        id="media_avatar",
        user_id=profile["id"],
        client_ip_hash="ip",
        media_type="photo",
        content_type="image/jpeg",
        thumbnail_content_type="image/jpeg",
        expected_bytes=100,
        expected_thumbnail_bytes=50,
        pending_name="pending/avatar.jpg",
        final_name="media/avatar.jpg",
        pending_thumbnail_name="pending/avatar_thumb.jpg",
        final_thumbnail_name="media/avatar_thumb.jpg",
        public_url="https://media.test/avatar.jpg",
        thumbnail_public_url="https://media.test/avatar_thumb.jpg",
        status="complete",
        created_at=now,
        expires_at=now + timedelta(minutes=5),
    )
    cover = UploadReservation(
        **{
            **avatar.__dict__,
            "id": "media_cover",
            "pending_name": "pending/cover.jpg",
            "final_name": "media/cover.jpg",
            "pending_thumbnail_name": "pending/cover_thumb.jpg",
            "final_thumbnail_name": "media/cover_thumb.jpg",
            "public_url": "https://media.test/cover.jpg",
            "thumbnail_public_url": "https://media.test/cover_thumb.jpg",
        }
    )
    ledger.reserve(avatar, limits)
    ledger.reserve(cover, limits)
    monkeypatch.setattr("app.modules.users.router.upload_ledger", ledger)

    response = client.put(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "display_name": "Profile Media",
            "handle": "profilemedia",
            "bio": profile["bio"],
            "surf_skill": profile["surf_skill"],
            "home_region": profile["home_region"],
            "avatar_url": avatar.thumbnail_public_url,
            "avatar_media_id": avatar.id,
            "cover_url": cover.public_url,
            "cover_media_id": cover.id,
        },
    )

    assert response.status_code == 200, response.text
    assert response.json()["avatar_url"] == avatar.thumbnail_public_url
    assert response.json()["cover_url"] == cover.public_url
    assert ledger.get(avatar.id, profile["id"]).status == "used"
    assert ledger.get(cover.id, profile["id"]).status == "used"


def test_health():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_api_responses_include_security_headers():
    response = client.get(
        "/health",
        headers={"X-Forwarded-Proto": "https"},
    )

    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["permissions-policy"] == (
        "camera=(), microphone=(), geolocation=(), payment=()"
    )
    assert response.headers["strict-transport-security"] == (
        "max-age=31536000; includeSubDomains"
    )


def test_readiness_succeeds_without_postgres():
    response = client.get("/health/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ready"}


def test_readiness_reports_database_failure(monkeypatch):
    repository = SimpleNamespace(ping=lambda: False)
    monkeypatch.setattr(store, "postgres_auth", repository)

    response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}
    assert response.headers["cache-control"] == "no-store"


def test_oversized_api_request_is_rejected_before_parsing(monkeypatch):
    monkeypatch.setenv("MAX_API_REQUEST_BYTES", "1024")

    response = client.post(
        "/api/v1/auth/login",
        content=b"x" * 1025,
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 413, response.text
    assert response.json()["detail"] == "Request body is too large."


def test_chunked_oversized_api_request_is_rejected(monkeypatch):
    monkeypatch.setenv("MAX_API_REQUEST_BYTES", "1024")

    response = client.post(
        "/api/v1/auth/login",
        content=iter([b"x" * 600, b"y" * 600]),
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 413, response.text
    assert response.json()["detail"] == "Request body is too large."


def test_auth_rejects_excessively_long_passwords():
    response = client.post(
        "/api/v1/auth/signup",
        json={
            "email": "long-password@example.com",
            "password": "x" * 129,
            "locale": "en",
        },
    )

    assert response.status_code == 422


def test_email_delivery_hard_cap_stops_before_resend(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "re_test")
    monkeypatch.setenv("AUTH_EMAIL_FROM", "TYDES <verify@send.tydes.io>")
    def reject_email(*_rules):
        raise email_sender.HTTPException(status_code=429, detail="Too many requests")

    monkeypatch.setattr(email_sender.api_rate_limiter, "enforce", reject_email)
    monkeypatch.setattr(
        email_sender.httpx,
        "post",
        lambda *_args, **_kwargs: pytest.fail("Resend should not be called"),
    )

    result = email_sender.send_verification_email("surfer@example.com", "123456")

    assert result.configured is True
    assert result.sent is False
    assert result.error == "Email delivery safety limit reached."


def test_spots_list(monkeypatch):
    response = client.get("/api/v1/spots", headers=_verified_headers(monkeypatch))
    assert response.status_code == 200
    assert len(response.json()) >= 1
    assert response.headers["cache-control"] == "private, no-store"


def test_social_feed_response_is_bounded(monkeypatch):
    headers = _verified_headers(monkeypatch)
    response = client.get("/api/v1/social/posts", params={"limit": 1}, headers=headers)

    assert response.status_code == 200
    assert len(response.json()) <= 1

    oversized_page = client.get("/api/v1/social/posts", params={"limit": 101}, headers=headers)
    assert oversized_page.status_code == 422

    oversized_profiles = client.get(
        "/api/v1/social/profiles",
        params={"limit": 101},
        headers=headers,
    )
    assert oversized_profiles.status_code == 422


def test_taiwan_spot_coverage_includes_twenty_known_breaks(monkeypatch):
    response = client.get("/api/v1/spots", headers=_verified_headers(monkeypatch))
    assert response.status_code == 200

    taiwan_spots = {
        spot["name"] for spot in response.json() if spot["country"] == "Taiwan"
    }
    assert len(taiwan_spots) == 20
    assert {
        "Wushi Harbor",
        "Baishawan",
        "Beibin Park",
        "Baxiandong",
        "Changbin",
        "Xiaoyugang",
        "Jihui",
        "Duli",
    } <= taiwan_spots


def test_trips_start_empty_instead_of_showing_a_demo_itinerary(monkeypatch):
    access_token = _signup_access_token(monkeypatch, "empty-trips@example.com")
    response = client.get(
        "/api/v1/trips",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/v1/trips"),
        ("get", "/api/v1/alerts"),
        ("get", "/api/v1/users/dashboard"),
        ("get", "/api/v1/users/favorites"),
        ("post", "/api/v1/billing/sync-revenuecat"),
    ],
)
def test_private_account_endpoints_require_authentication(method, path):
    response = getattr(client, method)(path)
    assert response.status_code == 401


def test_password_reset_email_requests_are_rate_limited(monkeypatch):
    email = "reset-limit@example.com"
    _signup_access_token(monkeypatch, email)
    sent_codes: list[str] = []
    monkeypatch.setattr(
        "app.core.store.send_password_reset_email",
        lambda _email, code: (
            sent_codes.append(code)
            or SimpleNamespace(configured=True, sent=True, error=None)
        ),
    )

    for _ in range(3):
        response = client.post(
            "/api/v1/auth/password-reset/request",
            json={"email": email},
        )
        assert response.status_code == 200

    blocked = client.post(
        "/api/v1/auth/password-reset/request",
        json={"email": email},
    )
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) > 0
    assert len(sent_codes) == 3


def test_daily_post_limit_covers_posts_and_events(monkeypatch):
    access_token = _signup_access_token(monkeypatch, "post-limit@example.com")
    headers = {"Authorization": f"Bearer {access_token}"}
    monkeypatch.setenv("SOCIAL_DAILY_POST_LIMIT", "2")

    first = client.post(
        "/api/v1/social/posts",
        headers=headers,
        json={"body": "First post", "post_type": "general"},
    )
    second = client.post(
        "/api/v1/social/posts",
        headers=headers,
        json={"body": "Surf meetup", "post_type": "surf_plan"},
    )
    blocked = client.post(
        "/api/v1/social/posts",
        headers=headers,
        json={"body": "One too many", "post_type": "general"},
    )

    assert first.status_code == 200
    assert second.status_code == 200
    assert blocked.status_code == 429
    assert "2 posts or events per day" in blocked.json()["detail"]


def test_post_owner_can_delete_post_but_other_accounts_cannot(monkeypatch):
    owner_token = _signup_access_token(monkeypatch, "post-delete-owner@example.com")
    other_token = _signup_access_token(monkeypatch, "post-delete-other@example.com")
    owner_headers = {"Authorization": f"Bearer {owner_token}"}
    other_headers = {"Authorization": f"Bearer {other_token}"}

    created = client.post(
        "/api/v1/social/posts",
        headers=owner_headers,
        json={"body": "Temporary post", "post_type": "general"},
    )
    assert created.status_code == 200
    post_id = created.json()["id"]

    denied = client.delete(
        f"/api/v1/social/posts/{post_id}",
        headers=other_headers,
    )
    assert denied.status_code == 404

    deleted = client.delete(
        f"/api/v1/social/posts/{post_id}",
        headers=owner_headers,
    )
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True}
    assert store.get_post(post_id) is None


def test_event_attendees_and_group_chat_follow_rsvp_membership(monkeypatch):
    owner_token = _signup_access_token(monkeypatch, "event-owner@example.com")
    guest_token = _signup_access_token(monkeypatch, "event-guest@example.com")
    owner_headers = {"Authorization": f"Bearer {owner_token}"}
    guest_headers = {"Authorization": f"Bearer {guest_token}"}

    created = client.post(
        "/api/v1/social/posts",
        headers=owner_headers,
        json={
            "body": "Saturday surf meetup",
            "post_type": "surf_plan",
            "meetup_date": "2030-01-05",
        },
    )
    assert created.status_code == 200, created.text
    post_id = created.json()["id"]

    blocked_chat = client.get(
        f"/api/v1/social/posts/{post_id}/chat",
        headers=guest_headers,
    )
    assert blocked_chat.status_code == 403

    joined = client.post(
        f"/api/v1/social/posts/{post_id}/rsvp",
        headers=guest_headers,
    )
    assert joined.status_code == 200
    assert post_id in joined.json()["rsvp_post_ids"]

    attendees = client.get(
        f"/api/v1/social/posts/{post_id}/attendees",
        headers=guest_headers,
    )
    assert attendees.status_code == 200
    attendee_payload = attendees.json()
    assert len(attendee_payload) == 2
    assert attendee_payload[0]["organizer"] is True
    assert {item["user_id"] for item in attendee_payload} == {
        created.json()["user_id"],
        store.resolve_session_user(guest_token).id,
    }

    sent = client.post(
        f"/api/v1/social/posts/{post_id}/chat",
        headers=guest_headers,
        json={"text": "See everyone at the break."},
    )
    assert sent.status_code == 200, sent.text
    assert sent.json()["text"] == "See everyone at the break."

    messages = client.get(
        f"/api/v1/social/posts/{post_id}/chat",
        headers=owner_headers,
    )
    assert messages.status_code == 200
    assert [item["text"] for item in messages.json()] == [
        "See everyone at the break."
    ]

    left = client.delete(
        f"/api/v1/social/posts/{post_id}/rsvp",
        headers=guest_headers,
    )
    assert left.status_code == 200
    blocked_again = client.get(
        f"/api/v1/social/posts/{post_id}/chat",
        headers=guest_headers,
    )
    assert blocked_again.status_code == 403


def test_event_host_is_joined_once_and_has_an_automatic_inbox_chat(monkeypatch):
    owner_token = _signup_access_token(monkeypatch, "automatic-host@example.com")
    guest_token = _signup_access_token(monkeypatch, "automatic-guest@example.com")
    owner = {"Authorization": f"Bearer {owner_token}"}
    guest = {"Authorization": f"Bearer {guest_token}"}
    created = client.post("/api/v1/social/posts", headers=owner, json={
        "body": "Automatic host room", "post_type": "surf_plan",
        "spot_id": "spot_broken_head", "meetup_date": "2030-01-05",
    })
    assert created.status_code == 200, created.text
    event_id = created.json()["id"]
    assert created.json()["rsvp_count"] == 0  # Guests only; host is implicit.
    engagement = client.get("/api/v1/social/engagement", headers=owner).json()
    assert event_id in engagement["rsvp_post_ids"]
    inbox = client.get("/api/v1/social/event-chats", headers=owner)
    assert inbox.status_code == 200, inbox.text
    assert event_id in {post["id"] for post in inbox.json()}
    assert client.get(f"/api/v1/social/posts/{event_id}/chat", headers=owner).json() == []
    assert event_id not in {post["id"] for post in client.get(
        "/api/v1/social/event-chats", headers=guest).json()}
    assert client.get("/api/v1/social/event-chats").status_code == 401

    # Existing clients may still send self-RSVP repeatedly or try to leave.
    for method in (client.post, client.post, client.delete):
        response = method(f"/api/v1/social/posts/{event_id}/rsvp", headers=owner)
        assert response.status_code == 200
        assert event_id in response.json()["rsvp_post_ids"]
        people = client.get(f"/api/v1/social/posts/{event_id}/attendees", headers=owner).json()
        assert len(people) == 1 and people[0]["organizer"] is True
    posts = client.get("/api/v1/social/posts", headers=owner).json()
    assert next(post for post in posts if post["id"] == event_id)["rsvp_count"] == 0

    for _ in range(2):
        client.post(f"/api/v1/social/posts/{event_id}/rsvp", headers=guest)
    people = client.get(f"/api/v1/social/posts/{event_id}/attendees", headers=owner).json()
    assert len(people) == 2
    posts = client.get("/api/v1/social/posts", headers=owner).json()
    assert next(post for post in posts if post["id"] == event_id)["rsvp_count"] == 1
    assert event_id in {post["id"] for post in client.get(
        "/api/v1/social/event-chats", headers=guest).json()}
    events = client.get("/api/v1/social/events", headers=owner).json()
    assert event_id in {post["id"] for post in events}


def test_event_inbox_does_not_drop_hosted_rooms_beyond_latest_fifty_posts(monkeypatch):
    token = _signup_access_token(monkeypatch, "older-event-host@example.com")
    headers = {"Authorization": f"Bearer {token}"}
    host = store.resolve_session_user(token)
    now = datetime.now(timezone.utc)
    event = SocialPost(id="old-hosted-event", user_id=host.id,
        author_name=host.display_name, post_type="surf_plan", visibility="followers",
        body="Old but still my group chat", created_at=now - timedelta(days=30))
    newer = [SocialPost(id=f"newer-{i}", user_id=host.id,
        author_name=host.display_name, post_type="general", body="Normal post",
        created_at=now) for i in range(60)]
    monkeypatch.setattr(store, "posts", [event, *newer])
    monkeypatch.setattr(store, "rsvp_user_ids_by_post", {})
    inbox = client.get("/api/v1/social/event-chats", headers=headers)
    assert inbox.status_code == 200, inbox.text
    assert [post["id"] for post in inbox.json()] == [event.id]
    assert client.get(f"/api/v1/social/posts/{event.id}/chat", headers=headers).status_code == 200


def test_alert_changes_are_limited_to_the_owning_account(monkeypatch):
    owner_token = _signup_access_token(monkeypatch, "alert-owner@example.com")
    other_token = _signup_access_token(monkeypatch, "alert-other@example.com")
    owner_headers = {"Authorization": f"Bearer {owner_token}"}
    other_headers = {"Authorization": f"Bearer {other_token}"}
    assert client.post("/api/v1/users/free-live-spot", headers=owner_headers,
                       json={"spot_id": "spot_balangan"}).status_code == 200

    created = client.post(
        "/api/v1/alerts",
        headers=owner_headers,
        json={"spot_id": "spot_balangan", "enabled": True},
    )
    assert created.status_code == 200
    alert_id = created.json()["id"]

    assert client.get("/api/v1/alerts", headers=other_headers).json() == []
    assert client.patch(
        f"/api/v1/alerts/{alert_id}",
        headers=other_headers,
        json={"enabled": False},
    ).status_code == 404
    assert client.delete(
        f"/api/v1/alerts/{alert_id}",
        headers=other_headers,
    ).status_code == 404

    owner_alerts = client.get("/api/v1/alerts", headers=owner_headers)
    assert owner_alerts.status_code == 200
    assert [item["id"] for item in owner_alerts.json()] == [alert_id]


def test_trips_are_limited_to_the_owning_account(monkeypatch):
    owner_token = _signup_access_token(monkeypatch, "trip-owner@example.com")
    other_token = _signup_access_token(monkeypatch, "trip-other@example.com")
    owner_headers = {"Authorization": f"Bearer {owner_token}"}
    other_headers = {"Authorization": f"Bearer {other_token}"}

    created = client.post(
        "/api/v1/trips",
        headers=owner_headers,
        json={
            "title": "Siargao run",
            "destination": "General Luna",
            "start_date": "2026-11-01",
            "end_date": "2026-11-08",
            "travelers": 1,
        },
    )
    assert created.status_code == 200

    assert client.get("/api/v1/trips", headers=other_headers).json() == []
    owner_trips = client.get("/api/v1/trips", headers=owner_headers)
    assert owner_trips.status_code == 200
    assert [item["title"] for item in owner_trips.json()] == ["Siargao run"]


def test_planning_uses_persistent_repository_when_configured(monkeypatch):
    class FakePlanningRepository:
        def __init__(self):
            self.trips = {}
            self.alerts = {}

        def list_trips(self, user_id):
            return [item for item in self.trips.values() if item.user_id == user_id]

        def save_trip(self, trip):
            self.trips[trip.id] = trip.model_copy(deep=True)

        def list_alerts(self, user_id):
            return [item for item in self.alerts.values() if item.user_id == user_id]

        def get_alert(self, alert_id, user_id):
            alert = self.alerts.get(alert_id)
            if alert is None or alert.user_id != user_id:
                return None
            return alert.model_copy(deep=True)

        def save_alert(self, alert):
            self.alerts[alert.id] = alert.model_copy(deep=True)

        @contextmanager
        def alert_transaction(self, user_id):
            alerts = [item.model_copy(deep=True) for item in self.list_alerts(user_id)]
            yield alerts
            self.alerts = {key: value for key, value in self.alerts.items() if value.user_id != user_id}
            self.alerts.update({item.id: item for item in alerts})

        def delete_alert(self, alert_id, user_id):
            alert = self.alerts.get(alert_id)
            if alert is None or alert.user_id != user_id:
                return False
            del self.alerts[alert_id]
            return True

    repository = FakePlanningRepository()
    monkeypatch.setattr(store, "postgres_planning", repository)
    monkeypatch.setattr(store, "_evaluate_alert", lambda _alert: None)
    monkeypatch.setattr(store, "_alert_owner", lambda owner, fallback=None:
        store.user.model_copy(update={"id": owner, "premium": True}))
    user_id = "usr_persistent_planning"
    trip = Trip(
        id="trip_persistent",
        user_id=user_id,
        title="Taiwan run",
        destination="Taitung",
        start_date=date(2026, 11, 1),
        end_date=date(2026, 11, 8),
    )
    alert = Alert(
        id="alert_persistent",
        user_id=user_id,
        spot_id="spot_jinzun_harbor",
        next_check_at=datetime.now(timezone.utc),
    )

    store.add_trip(trip)
    store.add_alert(alert)
    updated = store.update_alert(
        alert.id,
        {"enabled": False},
        user_id=user_id,
    )

    assert list(store.list_trips(user_id)) == [trip]
    assert updated is not None and updated.enabled is False
    assert list(store.list_alerts(user_id))[0].enabled is False
    assert store.delete_alert(alert.id, user_id=user_id) is True
    assert list(store.list_alerts(user_id)) == []


def test_concurrent_requests_keep_account_context_isolated(monkeypatch):
    first_token = _signup_access_token(monkeypatch, "context-first@example.com")
    second_token = _signup_access_token(monkeypatch, "context-second@example.com")
    first_headers = {"Authorization": f"Bearer {first_token}"}
    second_headers = {"Authorization": f"Bearer {second_token}"}

    assert client.post(
        "/api/v1/users/favorites",
        headers=first_headers,
        json={"spot_id": "spot_balangan"},
    ).status_code == 200
    assert client.post(
        "/api/v1/users/favorites",
        headers=second_headers,
        json={"spot_id": "spot_bondi"},
    ).status_code == 200

    barrier = Barrier(2)
    original_list_favorites = store.list_favorite_spots

    def synchronized_list_favorites():
        barrier.wait(timeout=5)
        return original_list_favorites()

    monkeypatch.setattr(store, "list_favorite_spots", synchronized_list_favorites)

    def favorite_ids(token: str) -> set[str]:
        with TestClient(app) as concurrent_client:
            response = concurrent_client.get(
                "/api/v1/users/favorites",
                headers={"Authorization": f"Bearer {token}"},
            )
        assert response.status_code == 200
        return {item["id"] for item in response.json()}

    with ThreadPoolExecutor(max_workers=2) as executor:
        first_future = executor.submit(favorite_ids, first_token)
        second_future = executor.submit(favorite_ids, second_token)
        assert first_future.result() == {"spot_balangan"}
        assert second_future.result() == {"spot_bondi"}


def test_forecasts_fallback_uses_estimated_spot_values(monkeypatch):
    headers = _verified_headers(monkeypatch)
    def raise_provider_error(_spot, **_kwargs):
        raise RuntimeError("provider unavailable")

    monkeypatch.setattr(
        store.weather_provider,
        "fetch_spot_forecast",
        raise_provider_error,
    )

    response = client.get("/api/v1/forecasts", params={"spot_id": "spot_balangan"}, headers=headers)

    assert response.status_code == 200
    rows = response.json()
    assert len(rows) == 5
    assert all(row["source"] == "estimated" for row in rows)
    assert all(row["confidence"] == "estimated" for row in rows)
    assert all(row["wave_height_m"] is not None for row in rows)
    assert all(row["wave_height_min_m"] is None for row in rows)
    assert all(row["wave_height_max_m"] is None for row in rows)
    # Forecast days belong to the spot, not the machine running the tests.
    from app.integrations.weather_providers.open_meteo import spot_local_date
    spot = next(spot for spot in store.spots if spot.id == "spot_balangan")
    assert rows[0]["day"] == spot_local_date(spot).isoformat()


def test_profile_name_and_handle_length_limits(monkeypatch):
    token = _signup_access_token(monkeypatch, "profile-limits@example.com")
    headers = {"Authorization": f"Bearer {token}"}
    base_payload = {
        "display_name": "TYDES Surfer",
        "handle": "tydessurfer",
        "bio": "",
        "surf_skill": "intermediate",
        "home_region": "Bali",
        "avatar_url": None,
    }

    long_name = client.put(
        "/api/v1/users/me",
        headers=headers,
        json={**base_payload, "display_name": "N" * 33},
    )
    long_handle = client.put(
        "/api/v1/users/me",
        headers=headers,
        json={**base_payload, "handle": "h" * 21},
    )

    assert long_name.status_code == 400
    assert long_name.json()["detail"] == "Display name must be 32 characters or fewer"
    assert long_handle.status_code == 400
    assert long_handle.json()["detail"] == "Handle is too long"


def test_open_meteo_forecast_keeps_swell_direction():
    provider = OpenMeteoMarineProvider()
    spot = store.spots[0]

    forecasts = provider._to_daily_forecasts(
        spot,
        {
            "hourly": {
                "time": ["2026-01-01T06:00", "2026-01-01T07:00"],
                "wave_height": [1.2, 1.4],
                "wave_period": [10, 12],
                "wave_direction": [350, 10],
                "wind_wave_height": [0.3, 0.5],
                "swell_wave_height": [1.0, 1.1],
                "swell_wave_direction": [220, 230],
                "sea_surface_temperature": [27.1, 27.3],
            }
        },
        {
            "hourly": {
                "time": ["2026-01-01T06:00", "2026-01-01T07:00"],
                "wind_speed_10m": [7.0, 9.0],
            }
        },
    )

    assert len(forecasts) == 1
    assert forecasts[0].wave_direction_deg == 0
    assert forecasts[0].swell_wave_direction_deg == 225


def test_open_meteo_uses_customer_api_key(monkeypatch):
    monkeypatch.setenv("OPEN_METEO_API_KEY", "om_test_key")

    provider = OpenMeteoMarineProvider()

    assert str(provider._marine_client.base_url) == (
        "https://customer-marine-api.open-meteo.com/v1/"
    )
    assert str(provider._forecast_client.base_url) == (
        "https://customer-api.open-meteo.com/v1/"
    )
    assert provider._with_api_key({"latitude": 1.0}) == {
        "latitude": 1.0,
        "apikey": "om_test_key",
    }


def test_open_meteo_uses_restart_safe_cached_forecast():
    provider = OpenMeteoMarineProvider()
    spot = store.spots[0]
    cached_forecast = store.forecasts[0].model_copy(
        update={
            "id": f"cached_{spot.id}",
            "spot_id": spot.id,
            "source": "open-meteo",
            "confidence": "live",
        }
    )
    requested = {}

    def cached_get(cache_key, max_age):
        requested["cache_key"] = cache_key
        requested["max_age"] = max_age
        return CachedJson(
            payload={
                "forecasts": [cached_forecast.model_dump(mode="json")],
                "hourly_rows": [],
            },
            updated_at=datetime.now(timezone.utc),
        )

    provider._persistent_cache = SimpleNamespace(get=cached_get)
    provider._marine_client = SimpleNamespace(
        get=lambda *_args, **_kwargs: pytest.fail("Marine API should not be called")
    )
    provider._forecast_client = SimpleNamespace(
        get=lambda *_args, **_kwargs: pytest.fail("Weather API should not be called")
    )

    forecasts = provider.fetch_spot_forecast(spot)

    assert forecasts == [cached_forecast]
    assert requested == {
        "cache_key": f"open-meteo:v3:{spot.id}:{spot.latitude!r}:{spot.longitude!r}",
        "max_age": timedelta(hours=3),
    }


def test_tidecheck_uses_restart_safe_cached_tides(monkeypatch):
    monkeypatch.delenv("TIDECHECK_API_KEY", raising=False)
    provider = TideCheckProvider()
    spot = store.spots[0]
    start_day = date(2026, 10, 28)
    cached_forecast = TideForecast(
        spot_id=spot.id,
        available=True,
        station_name="Cached station",
        source="tidecheck",
    )

    provider._api_key = ""
    provider._persistent_cache = SimpleNamespace(
        get=lambda cache_key, max_age: CachedJson(
            payload=cached_forecast.model_dump(mode="json"),
            updated_at=datetime.now(timezone.utc),
        )
        if cache_key == f"tidecheck:v3:tides:{spot.id}:{spot.latitude!r}:{spot.longitude!r}:{start_day.isoformat()}:3"
        and max_age == timedelta(hours=12)
        else None
    )
    provider._client = SimpleNamespace(
        get=lambda *_args, **_kwargs: pytest.fail("TideCheck should not be called")
    )

    forecast = provider.fetch_spot_tides(spot, start_day)

    assert forecast == cached_forecast


def test_free_user_locked_spot_gets_real_forecast_on_five_day_cache(monkeypatch):
    headers = _verified_headers(monkeypatch)
    captured = {}

    def fake_live_forecast(spot, **kwargs):
        captured["max_cache_age"] = kwargs["max_cache_age"]
        return [
            store.forecasts[0].model_copy(
                update={
                    "id": f"free_est_{spot.id}_1",
                    "spot_id": spot.id,
                    "wave_height_m": 0.6,
                    "period_s": 11,
                    "wind_kts": 8.0,
                    "sea_surface_temperature_c": 27.2,
                    "source": "open-meteo",
                    "confidence": "estimated",
                }
            )
        ]

    monkeypatch.setattr(store.weather_provider, "fetch_spot_forecast", fake_live_forecast)

    response = client.get("/api/v1/forecasts", params={"spot_id": "spot_balangan"}, headers=headers)

    assert response.status_code == 200
    rows = response.json()
    assert rows[0]["source"] == "open-meteo"
    assert rows[0]["confidence"] == "estimated"
    assert rows[0]["confidence_note"].startswith("Estimated from cached")
    assert rows[0]["wave_height_m"] is None
    assert rows[0]["wave_height_min_m"] == 0.5
    assert rows[0]["wave_height_max_m"] == 0.7
    assert rows[0]["period_s"] is None
    assert rows[0]["wind_kts"] is None
    assert rows[0]["sea_surface_temperature_c"] is None
    assert captured["max_cache_age"].total_seconds() == 5 * 24 * 60 * 60


def test_next_swell_picks_one_best_destination_and_includes_australia(monkeypatch):
    headers = _verified_headers(monkeypatch)
    store._next_swell_cache = None
    checked_spot_ids = set()

    def fake_live_forecast(spot, **_kwargs):
        checked_spot_ids.add(spot.id)
        is_snapper = spot.id == "spot_snapper"
        return [
            store.forecasts[0].model_copy(
                update={
                    "id": f"next_swell_{spot.id}",
                    "spot_id": spot.id,
                    "day": date.today() + timedelta(days=2),
                    "wave_height_m": 2.4 if is_snapper else 1.0,
                    "swell_wave_height_m": 2.1 if is_snapper else 0.7,
                    "period_s": 14 if is_snapper else 8,
                    "wind_kts": 8.0 if is_snapper else 18.0,
                    "quality": "epic" if is_snapper else "fair",
                    "source": "open-meteo",
                    "confidence": "live",
                }
            )
        ]

    monkeypatch.setattr(
        store.weather_provider,
        "fetch_spot_forecast",
        fake_live_forecast,
    )

    response = client.get("/api/v1/forecasts/next-swell", headers=headers)

    assert response.status_code == 200
    result = response.json()
    assert result["available"] is True
    assert result["spot_id"] == "spot_snapper"
    assert result["spot_name"] == "Snapper Rocks"
    assert result["destination"] == "Gold Coast, Australia"
    assert result["swell_height_m"] == 2.1
    assert result["source"] == "open-meteo"
    assert {
        "spot_snapper",
        "spot_bells",
        "spot_surfers_point",
    } <= checked_spot_ids
    assert len(checked_spot_ids) == 9
    assert {"spot_uluwatu_peak", "spot_echo_beach", "spot_medewi"} <= checked_spot_ids
    assert len(result["picks"]) == 1
    store._next_swell_cache = None


def test_premium_user_hides_ads_and_can_use_live_data(monkeypatch):
    headers = _verified_headers(monkeypatch, premium=True)

    response = client.get("/api/v1/ads", params={"placement": "home_feed"}, headers=headers)
    assert response.status_code == 200
    assert response.json() == []

    called = {"value": False}

    def fake_live_forecast(_spot, **_kwargs):
        called["value"] = True
        return list(store.forecasts)[:1]

    monkeypatch.setattr(
        store.weather_provider,
        "fetch_spot_forecast",
        fake_live_forecast,
    )
    forecast_response = client.get("/api/v1/forecasts", params={"spot_id": "spot_balangan"}, headers=headers)

    assert forecast_response.status_code == 200
    assert called["value"] is True


def test_configured_premium_email_gets_premium_access(monkeypatch):
    email = "launch-reviewer@example.com"
    monkeypatch.setenv("TYDES_PREMIUM_EMAILS", f"{email}, vip@example.com")
    _stub_email_senders(monkeypatch)
    signup_response = client.post(
        "/api/v1/auth/signup",
        json={
            "email": email,
            "password": "longboard123",
            "locale": "en",
        },
    )
    assert signup_response.status_code == 200
    access_token = signup_response.json()["session"]["access_token"]

    response = client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == 200
    assert response.json()["email"] == email
    assert response.json()["premium"] is True
    assert response.json()["ads_enabled"] is False


def test_premium_email_override_applies_to_existing_session(monkeypatch):
    email = "existing-reviewer@example.com"
    monkeypatch.delenv("TYDES_PREMIUM_EMAILS", raising=False)
    access_token = _signup_access_token(monkeypatch, email)
    before_response = client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert before_response.status_code == 200
    assert before_response.json()["premium"] is False

    monkeypatch.setenv("TYDES_PREMIUM_EMAILS", email)
    after_response = client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert after_response.status_code == 200
    assert after_response.json()["premium"] is True
    assert after_response.json()["ads_enabled"] is False


def test_preview_forecasts_use_longer_cache_window(monkeypatch):
    headers = _verified_headers(monkeypatch, premium=True)
    captured = {}

    def fake_live_forecast(spot, **kwargs):
        captured["max_cache_age"] = kwargs["max_cache_age"]
        return [
            store.forecasts[0].model_copy(
                update={
                    "id": f"live_{spot.id}_1",
                    "spot_id": spot.id,
                    "confidence": "live",
                    "source": "test-live",
                }
            )
        ]

    monkeypatch.setattr(
        store.weather_provider,
        "fetch_spot_forecast",
        fake_live_forecast,
    )

    response = client.get(
        "/api/v1/forecasts",
        params={"spot_id": "spot_balangan", "freshness": "preview"},
        headers=headers,
    )

    assert response.status_code == 200
    assert captured["max_cache_age"].total_seconds() == 24 * 60 * 60


def test_bulk_forecasts_do_not_fetch_every_premium_spot(monkeypatch):
    headers = _verified_headers(monkeypatch, premium=True)

    def fail_if_called(_spot, **_kwargs):
        raise AssertionError("bulk forecasts should stay fast and estimated")

    monkeypatch.setattr(
        store.weather_provider,
        "fetch_spot_forecast",
        fail_if_called,
    )

    bulk_response = client.get("/api/v1/forecasts", headers=headers)

    assert bulk_response.status_code == 200
    assert all(row["confidence"] == "estimated" for row in bulk_response.json())


def test_bulk_forecasts_include_free_unlocked_live_spot_only(monkeypatch):
    headers = _verified_headers(monkeypatch, free_live_spot_id="spot_bondi")
    called_spot_ids = []

    def fake_live_forecast(spot, **_kwargs):
        called_spot_ids.append(spot.id)
        return [
            store.forecasts[0].model_copy(
                update={
                    "id": f"live_{spot.id}_1",
                    "spot_id": spot.id,
                    "wave_height_m": 2.3,
                    "wave_height_min_m": None,
                    "wave_height_max_m": None,
                    "source": "test-live",
                    "confidence": "live",
                }
            )
        ]

    monkeypatch.setattr(
        store.weather_provider,
        "fetch_spot_forecast",
        fake_live_forecast,
    )

    bulk_response = client.get("/api/v1/forecasts", headers=headers)

    assert bulk_response.status_code == 200
    bulk_rows = bulk_response.json()
    bulk_bondi = next(row for row in bulk_rows if row["spot_id"] == "spot_bondi")
    locked_rows = [row for row in bulk_rows if row["spot_id"] != "spot_bondi"]
    assert called_spot_ids == ["spot_bondi"]
    assert bulk_bondi["wave_height_m"] == 2.3
    assert bulk_bondi["confidence"] == "live"
    assert all(row["confidence"] == "estimated" for row in locked_rows)


def test_tides_surface_provider_unavailable_note(monkeypatch):
    headers = _verified_headers(monkeypatch, premium=True)

    def unavailable_tides(_spot, _start_day, days=3):
        return TideForecast(
            spot_id="spot_bondi",
            available=False,
            note="Provider unavailable.",
        )

    monkeypatch.setattr(store.tide_provider, "fetch_spot_tides", unavailable_tides)

    response = client.get("/api/v1/forecasts/tides", params={"spot_id": "spot_bondi"}, headers=headers)

    assert response.status_code == 200
    payload = response.json()
    assert payload["available"] is False
    assert payload["source"] == "unavailable"
    assert payload["events"] == []
    assert payload["note"] == "Provider unavailable."


def test_balangan_surf_window_is_locked_for_free_users(monkeypatch):
    headers = _verified_headers(monkeypatch)

    def fail_if_called(_spot, **_kwargs):
        raise AssertionError("Locked free users should not fetch surf windows")

    monkeypatch.setattr(store.weather_provider, "fetch_spot_surf_window", fail_if_called)

    response = client.get(
        "/api/v1/forecasts/surf-window",
        params={"spot_id": "spot_balangan"},
        headers=headers,
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["available"] is False
    assert payload["note"] == "Premium unlocks Best Time Today."


def test_premium_surf_window_available_for_any_spot(monkeypatch):
    headers = _verified_headers(monkeypatch, premium=True)

    def fake_surf_window(spot, **_kwargs):
        return SurfWindowForecast(
            spot_id=spot.id,
            available=True,
            day=date.today(),
            best_start_label="7 AM",
            best_end_label="10 AM",
            rating="good",
            summary="Best window: 7 AM - 10 AM.",
            hours=[
                SurfWindowHour(
                    time="2026-05-11T07:00",
                    label="7 AM",
                    wave_height_m=1.2,
                    period_s=9,
                    wind_kts=5.0,
                    score=0.82,
                )
            ],
        )

    monkeypatch.setattr(store.weather_provider, "fetch_spot_surf_window", fake_surf_window)

    response = client.get(
        "/api/v1/forecasts/surf-window",
        params={"spot_id": "spot_bondi"},
        headers=headers,
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["spot_id"] == "spot_bondi"
    assert payload["available"] is True
    assert payload["best_start_label"] == "7 AM"
    assert payload["best_end_label"] == "10 AM"
    assert payload["confidence"] == "live"


def test_can_add_and_remove_favorite_spot(monkeypatch):
    access_token = _signup_access_token(monkeypatch, "favorites@example.com")
    auth_headers = {"Authorization": f"Bearer {access_token}"}

    add_response = client.post(
        "/api/v1/users/favorites",
        json={"spot_id": "spot_balangan"},
        headers=auth_headers,
    )
    assert add_response.status_code == 200
    assert add_response.json()["favorite_spot_ids"] == ["spot_balangan"]

    list_response = client.get("/api/v1/users/favorites", headers=auth_headers)
    assert list_response.status_code == 200
    assert list_response.json()[0]["id"] == "spot_balangan"

    remove_response = client.delete(
        "/api/v1/users/favorites/spot_balangan",
        headers=auth_headers,
    )
    assert remove_response.status_code == 200
    assert remove_response.json()["favorite_spot_ids"] == []


def test_free_live_spot_can_change_after_cooldown(monkeypatch):
    original_user = store.user
    monkeypatch.setattr(store, "_save_state", lambda: None)
    try:
        store.user = original_user.model_copy(
            update={
                "premium": False,
                "free_live_spot_id": None,
                "free_live_spot_changed_at": None,
            }
        )

        first = store.set_free_live_spot("spot_bondi")
        assert first is not None
        assert first.free_live_spot_id == "spot_bondi"
        assert first.free_live_spot_changed_at is not None

        with pytest.raises(ValueError, match="change your free premium break"):
            store.set_free_live_spot("spot_balangan")

        store.user.free_live_spot_changed_at = datetime.now(timezone.utc) - timedelta(
            hours=25
        )
        changed = store.set_free_live_spot("spot_balangan")
        assert changed is not None
        assert changed.free_live_spot_id == "spot_balangan"
    finally:
        store.user = original_user


def test_can_toggle_and_delete_alert(monkeypatch):
    access_token = _signup_access_token(monkeypatch, "alerts@example.com")
    auth_headers = {"Authorization": f"Bearer {access_token}"}
    assert client.post("/api/v1/users/free-live-spot", headers=auth_headers,
                       json={"spot_id": "spot_balangan"}).status_code == 200
    create_response = client.post(
        "/api/v1/alerts",
        json={
            "spot_id": "spot_balangan",
            "min_wave_height_m": 1.2,
            "max_wind_kts": 16,
            "enabled": True,
        },
        headers=auth_headers,
    )
    assert create_response.status_code == 200
    alert_id = create_response.json()["id"]

    update_response = client.patch(
        f"/api/v1/alerts/{alert_id}",
        json={"enabled": False},
        headers=auth_headers,
    )
    assert update_response.status_code == 200
    assert update_response.json()["enabled"] is False

    delete_response = client.delete(
        f"/api/v1/alerts/{alert_id}",
        headers=auth_headers,
    )
    assert delete_response.status_code == 200
    assert delete_response.json()["deleted"] is True


def test_waitlist_capture_and_state_persistence(tmp_path):
    store.state_file = tmp_path / "demo_state.json"
    store.waitlist_emails = []

    response = client.post(
        "/api/v1/auth/waitlist",
        json={"email": "hello@example.com"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "captured"

    saved = json.loads(store.state_file.read_text())
    assert "hello@example.com" in saved["waitlist_emails"]


def test_signup_creates_pending_email_verification(tmp_path, monkeypatch):
    store.state_file = tmp_path / "demo_state.json"
    store.verified_emails = set()
    store.email_verification_codes = {}
    store.password_reset_codes = {}
    store.auth_accounts = {}
    store.session_tokens = {}
    deliveries = _stub_email_senders(monkeypatch)

    signup_response = client.post(
        "/api/v1/auth/signup",
        json={
            "email": "newsurfer@example.com",
            "password": "longboard123",
            "locale": "en",
        },
    )

    assert signup_response.status_code == 200
    payload = signup_response.json()
    assert payload["verification_required"] is True
    assert payload["verification_sent_to"] == "newsurfer@example.com"
    assert payload["session"]["user"]["email"] == "newsurfer@example.com"
    assert payload["session"]["user"]["email_verified"] is False
    assert payload["session"]["user"]["display_name"] == ""
    assert payload["session"]["user"]["handle"] == ""
    assert payload["session"]["user"]["bio"] == ""
    assert payload["session"]["user"]["home_region"] == ""
    assert payload["session"]["user"]["surf_skill"] == ""
    assert payload["session"]["access_token"]
    verification_code = deliveries["verification"]["newsurfer@example.com"]
    assert len(verification_code) == 6
    assert verification_code.isdigit()
    assert verification_code not in store.email_verification_codes["newsurfer@example.com"]
    assert payload["verification_hint"] is None

    wrong_response = client.post(
        "/api/v1/auth/verify-email",
        json={"email": "newsurfer@example.com", "code": "999999"},
    )
    assert wrong_response.status_code == 400

    verify_response = client.post(
        "/api/v1/auth/verify-email",
        json={"email": "newsurfer@example.com", "code": verification_code},
    )

    assert verify_response.status_code == 200
    assert verify_response.json()["email_verified"] is True

    duplicate_response = client.post(
        "/api/v1/auth/signup",
        json={
            "email": "newsurfer@example.com",
            "password": "longboard123",
            "locale": "en",
        },
    )
    assert duplicate_response.status_code == 400

    bad_login_response = client.post(
        "/api/v1/auth/login",
        json={
            "email": "newsurfer@example.com",
            "password": "wrongpassword",
            "locale": "en",
        },
    )
    assert bad_login_response.status_code == 400

    login_response = client.post(
        "/api/v1/auth/login",
        json={
            "email": "newsurfer@example.com",
            "password": "longboard123",
            "locale": "en",
        },
    )
    assert login_response.status_code == 200
    access_token = login_response.json()["access_token"]
    assert access_token
    assert login_response.json()["user"]["email"] == "newsurfer@example.com"

    me_response = client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert me_response.status_code == 200
    assert me_response.json()["email"] == "newsurfer@example.com"

    reset_request_response = client.post(
        "/api/v1/auth/password-reset/request",
        json={"email": "newsurfer@example.com"},
    )
    assert reset_request_response.status_code == 200
    reset_code = deliveries["reset"]["newsurfer@example.com"]
    assert reset_request_response.json()["reset_hint"] is None

    missing_reset_response = client.post(
        "/api/v1/auth/password-reset/request",
        json={"email": "missing-surfer@example.com"},
    )
    assert missing_reset_response.status_code == 400
    assert missing_reset_response.json()["detail"] == "No account found for that email."

    bad_reset_response = client.post(
        "/api/v1/auth/password-reset/confirm",
        json={
            "email": "newsurfer@example.com",
            "code": "999999",
            "password": "newlongboard123",
        },
    )
    assert bad_reset_response.status_code == 400

    reset_confirm_response = client.post(
        "/api/v1/auth/password-reset/confirm",
        json={
            "email": "newsurfer@example.com",
            "code": reset_code,
            "password": "newlongboard123",
        },
    )
    assert reset_confirm_response.status_code == 200

    old_password_response = client.post(
        "/api/v1/auth/login",
        json={
            "email": "newsurfer@example.com",
            "password": "longboard123",
            "locale": "en",
        },
    )
    assert old_password_response.status_code == 400

    new_password_response = client.post(
        "/api/v1/auth/login",
        json={
            "email": "newsurfer@example.com",
            "password": "newlongboard123",
            "locale": "en",
        },
    )
    assert new_password_response.status_code == 200

    profile_response = client.put(
        "/api/v1/users/me",
        json={
            "display_name": "Newsurfer",
            "handle": "ty",
            "bio": "",
            "surf_skill": "beginner",
            "home_region": "",
            "avatar_url": None,
        },
        headers={"Authorization": f"Bearer {new_password_response.json()['access_token']}"},
    )
    assert profile_response.status_code == 200
    assert profile_response.json()["handle"] == "ty"

    blocked_profile_response = client.put(
        "/api/v1/users/me",
        json={
            "display_name": "Newsurfer",
            "handle": "ty",
            "bio": "onlyfans promo",
            "surf_skill": "beginner",
            "home_region": "",
            "avatar_url": None,
        },
        headers={"Authorization": f"Bearer {new_password_response.json()['access_token']}"},
    )
    assert blocked_profile_response.status_code == 400

    rename_response = client.put(
        "/api/v1/users/me",
        json={
            "display_name": "Newsurfer",
            "handle": "samehandle",
            "bio": "",
            "surf_skill": "beginner",
            "home_region": "",
            "avatar_url": None,
        },
        headers={"Authorization": f"Bearer {new_password_response.json()['access_token']}"},
    )
    assert rename_response.status_code == 200

    other_signup_response = client.post(
        "/api/v1/auth/signup",
        json={
            "email": "othersurfer@example.com",
            "password": "longboard123",
            "locale": "en",
        },
    )
    assert other_signup_response.status_code == 200
    store.verify_email("othersurfer@example.com", deliveries["verification"]["othersurfer@example.com"])
    other_token = other_signup_response.json()["session"]["access_token"]
    public_profiles_response = client.get("/api/v1/social/profiles", headers={"Authorization": f"Bearer {other_token}"})
    assert public_profiles_response.status_code == 200
    assert any(
        profile["handle"] == "samehandle"
        for profile in public_profiles_response.json()
    )
    assert all(
        profile["user_id"] != "usr_demo"
        for profile in public_profiles_response.json()
    )

    profiles_response = client.get(
        "/api/v1/social/profiles",
        headers={"Authorization": f"Bearer {other_token}"},
    )
    assert profiles_response.status_code == 200
    profiles = profiles_response.json()
    assert any(profile["handle"] == "samehandle" for profile in profiles)
    assert all(profile["user_id"] != "usr_demo" for profile in profiles)

    duplicate_handle_response = client.put(
        "/api/v1/users/me",
        json={
            "display_name": "Other Surfer",
            "handle": "samehandle",
            "bio": "",
            "surf_skill": "pro",
            "home_region": "",
            "avatar_url": None,
        },
        headers={"Authorization": f"Bearer {other_token}"},
    )
    assert duplicate_handle_response.status_code == 400

    delete_response = client.delete(
        "/api/v1/auth/account",
        headers={"Authorization": f"Bearer {new_password_response.json()['access_token']}"},
    )
    assert delete_response.status_code == 200
    assert "newsurfer@example.com" not in store.auth_accounts
    assert "newsurfer@example.com" not in store.verified_emails

    signup_again_response = client.post(
        "/api/v1/auth/signup",
        json={
            "email": "newsurfer@example.com",
            "password": "longboard123",
            "locale": "en",
        },
    )
    assert signup_again_response.status_code == 200

    saved = json.loads(store.state_file.read_text())
    assert "newsurfer@example.com" in saved["auth_accounts"]
    assert "longboard123" not in saved["auth_accounts"]["newsurfer@example.com"]["password_hash"]


def test_admin_users_requires_token_and_lists_accounts(tmp_path, monkeypatch):
    store.state_file = tmp_path / "demo_state.json"
    store.verified_emails = set()
    store.email_verification_codes = {}
    store.password_reset_codes = {}
    store.auth_accounts = {}
    store.session_tokens = {}
    deliveries = _stub_email_senders(monkeypatch)

    disabled_response = client.get("/api/v1/admin/users")
    assert disabled_response.status_code == 401

    monkeypatch.setenv("TYDES_ADMIN_TOKEN", "dev-admin-token")
    blocked_response = client.get("/api/v1/admin/users")
    assert blocked_response.status_code == 401

    signup_response = client.post(
        "/api/v1/auth/signup",
        json={
            "email": "admincheck@example.com",
            "password": "longboard123",
            "locale": "en",
        },
    )
    assert signup_response.status_code == 200
    token = signup_response.json()["session"]["access_token"]
    confirmed = client.post(
        "/api/v1/auth/email-verification/confirm",
        headers={"Authorization": f"Bearer {token}"},
        json={"code": deliveries["verification"]["admincheck@example.com"]},
    )
    assert confirmed.status_code == 200, confirmed.text

    users_response = client.get(
        "/api/v1/admin/users",
        headers={"X-Tydes-Admin-Token": "dev-admin-token", "Authorization": f"Bearer {token}"},
    )

    assert users_response.status_code == 200
    payload = users_response.json()
    assert payload["count"] == 1
    assert payload["users"][0]["email"] == "admincheck@example.com"
    assert payload["users"][0]["handle"] == ""
    assert "password_hash" not in payload["users"][0]


def test_admin_dashboard_uses_signed_in_allowlisted_account(tmp_path, monkeypatch):
    store.state_file = tmp_path / "demo_state.json"
    store.verified_emails = set()
    store.email_verification_codes = {}
    store.password_reset_codes = {}
    store.auth_accounts = {}
    store.session_tokens = {}
    monkeypatch.setenv("TYDES_ADMIN_EMAILS", "owner@tydes.io")

    admin_token = _signup_access_token(monkeypatch, "owner@tydes.io")
    user_token = _signup_access_token(monkeypatch, "surfer@example.com")

    assert client.get("/api/v1/admin/dashboard/users").status_code == 401
    blocked = client.get(
        "/api/v1/admin/dashboard/users",
        headers={"Authorization": f"Bearer {user_token}"},
    )
    assert blocked.status_code == 403

    response = client.get(
        "/api/v1/admin/dashboard/users",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["count"] == 2
    assert {user["email"] for user in payload["users"]} == {
        "owner@tydes.io",
        "surfer@example.com",
    }
    assert all("password_hash" not in user for user in payload["users"])


def test_report_emails_moderation_and_appears_in_admin_dashboard(
    tmp_path,
    monkeypatch,
):
    store.state_file = tmp_path / "demo_state.json"
    store.verified_emails = set()
    store.email_verification_codes = {}
    store.password_reset_codes = {}
    store.auth_accounts = {}
    store.session_tokens = {}
    store.social_reports = []
    monkeypatch.setenv("TYDES_ADMIN_EMAILS", "owner@tydes.io")
    sent_reports = []
    monkeypatch.setattr(
        "app.modules.social.router.send_moderation_report_email",
        lambda **payload: sent_reports.append(payload),
    )

    admin_token = _signup_access_token(monkeypatch, "owner@tydes.io")
    reporter_token = _signup_access_token(monkeypatch, "reporter@example.com")
    report_response = client.post(
        "/api/v1/social/reports",
        json={
            "target_type": "post",
            "target_id": "post_for_review",
            "reason": "Spam",
        },
        headers={"Authorization": f"Bearer {reporter_token}"},
    )
    assert report_response.status_code == 200
    assert sent_reports[0]["target_id"] == "post_for_review"

    response = client.get(
        "/api/v1/admin/dashboard/reports",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert response.status_code == 200
    assert response.json()["count"] == 1
    assert response.json()["reports"][0]["reason"] == "Spam"


def test_admin_can_grant_premium_and_ban_accounts(tmp_path, monkeypatch):
    store.state_file = tmp_path / "demo_state.json"
    store.verified_emails = set()
    store.email_verification_codes = {}
    store.password_reset_codes = {}
    store.auth_accounts = {}
    store.session_tokens = {}
    monkeypatch.setenv("TYDES_ADMIN_EMAILS", "owner@tydes.io")

    admin_token = _signup_access_token(monkeypatch, "owner@tydes.io")
    user_token = _signup_access_token(monkeypatch, "member@example.com")
    user = client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {user_token}"},
    ).json()

    premium_response = client.patch(
        f"/api/v1/admin/dashboard/users/{user['id']}",
        json={"premium": True},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert premium_response.status_code == 200
    assert premium_response.json()["premium"] is True

    ban_response = client.patch(
        f"/api/v1/admin/dashboard/users/{user['id']}",
        json={"banned": True},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert ban_response.status_code == 200
    assert ban_response.json()["banned"] is True
    assert client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {user_token}"},
    ).status_code == 401
    blocked_login = client.post(
        "/api/v1/auth/login",
        json={
            "email": "member@example.com",
            "password": "longboard123",
            "locale": "en",
        },
    )
    assert blocked_login.status_code == 400
    assert "suspended" in blocked_login.json()["detail"].lower()


def test_user_profile_requires_valid_session(tmp_path, monkeypatch):
    store.state_file = tmp_path / "demo_state.json"
    store.auth_accounts = {}
    store.session_tokens = {}
    store.verified_emails = set()
    store.email_verification_codes = {}
    _stub_email_senders(monkeypatch)

    signup_response = client.post(
        "/api/v1/auth/signup",
        json={
            "email": "sessioncheck@example.com",
            "password": "longboard123",
            "locale": "en",
        },
    )
    assert signup_response.status_code == 200
    access_token = signup_response.json()["session"]["access_token"]

    store.logout()

    missing_token_response = client.get("/api/v1/users/me")
    assert missing_token_response.status_code == 401

    invalid_token_response = client.get(
        "/api/v1/users/me",
        headers={"Authorization": "Bearer not-a-real-token"},
    )
    assert invalid_token_response.status_code == 401

    valid_token_response = client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert valid_token_response.status_code == 200
    assert valid_token_response.json()["email"] == "sessioncheck@example.com"
    assert valid_token_response.json()["handle"] == ""

    update_without_token_response = client.put(
        "/api/v1/users/me",
        json={
            "display_name": "Wrong User",
            "handle": "ty",
            "bio": "",
            "surf_skill": "beginner",
            "home_region": "",
            "avatar_url": None,
        },
    )
    assert update_without_token_response.status_code == 401


def test_social_feed_and_create_post(monkeypatch):
    access_token = _signup_access_token(monkeypatch, "socialpost@example.com")
    friends_response = client.get("/api/v1/social/friends", headers={"Authorization": f"Bearer {access_token}"})
    assert friends_response.status_code == 200
    assert friends_response.json() == []

    blocked_response = client.post(
        "/api/v1/social/posts",
        json={
            "body": "This should not post without sign in.",
            "spot_id": "spot_echo_beach",
            "visibility": "public",
        },
    )
    assert blocked_response.status_code == 401

    create_response = client.post(
        "/api/v1/social/posts",
        json={
            "body": "Anyone surfing Echo Beach tomorrow morning?",
            "spot_id": "spot_echo_beach",
            "visibility": "friends",
        },
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert create_response.status_code == 200
    assert create_response.json()["body"].startswith("Anyone surfing")
    assert create_response.json()["visibility"] == "followers"
    assert create_response.json()["user_id"].startswith("usr_")
    assert create_response.json()["like_count"] == 0
    assert create_response.json()["repost_count"] == 0
    owner_user_id = create_response.json()["user_id"]
    post_id = create_response.json()["id"]

    rejected_post_response = client.post(
        "/api/v1/social/posts",
        json={
            "body": "onlyfans promo",
            "spot_id": "spot_echo_beach",
            "visibility": "public",
        },
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert rejected_post_response.status_code == 400

    rejected_comment_response = client.post(
        "/api/v1/social/comments",
        json={
            "post_id": post_id,
            "text": "onlyfans promo",
        },
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert rejected_comment_response.status_code == 400

    posts_response = client.get("/api/v1/social/posts")
    assert posts_response.status_code == 401
    # Followers-only posts must not be available to anonymous visitors.
    owner_posts = client.get("/api/v1/social/posts", headers={"Authorization": f"Bearer {access_token}"})
    created_post = next(
        post for post in owner_posts.json() if post["id"] == post_id
    )
    assert created_post["like_count"] == 0
    assert created_post["repost_count"] == 0

    blocked_relationships = client.get("/api/v1/social/relationships")
    assert blocked_relationships.status_code == 401

    target_token = _signup_access_token(monkeypatch, "socialfollowtarget@example.com")
    target_user_id = store.resolve_session_user(target_token).id
    follow_response = client.post(
        f"/api/v1/social/follows/{target_user_id}",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert follow_response.status_code == 200
    assert target_user_id in follow_response.json()["followed_user_ids"]

    relationships_response = client.get(
        "/api/v1/social/relationships",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert relationships_response.status_code == 200
    assert target_user_id in relationships_response.json()["followed_user_ids"]

    unfollow_response = client.delete(
        f"/api/v1/social/follows/{target_user_id}",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert unfollow_response.status_code == 200
    assert target_user_id not in unfollow_response.json()["followed_user_ids"]

    actor_token = _signup_access_token(monkeypatch, "socialactor@example.com")

    blocked_notifications = client.get("/api/v1/social/notifications")
    assert blocked_notifications.status_code == 401

    actor_follow_response = client.post(
        f"/api/v1/social/follows/{owner_user_id}",
        headers={"Authorization": f"Bearer {actor_token}"},
    )
    assert actor_follow_response.status_code == 200
    assert owner_user_id in actor_follow_response.json()["followed_user_ids"]

    actor_like_response = client.post(
        f"/api/v1/social/posts/{post_id}/likes",
        headers={"Authorization": f"Bearer {actor_token}"},
    )
    assert actor_like_response.status_code == 200
    # The JSON fallback's legacy engagement sets have no account owner column.
    # Do not expose them as personal state for another signed-in account.
    assert actor_like_response.json()["liked_post_ids"] == []

    report_response = client.post(
        "/api/v1/social/reports",
        json={
            "target_type": "post",
            "target_id": post_id,
            "reason": "Spam or unsafe meetup",
        },
        headers={"Authorization": f"Bearer {actor_token}"},
    )
    assert report_response.status_code == 200
    assert report_response.json()["target_id"] == post_id
    assert report_response.json()["reporter_user_id"] != owner_user_id

    monkeypatch.setenv("TYDES_ADMIN_TOKEN", "dev-admin-token")
    reports_response = client.get(
        "/api/v1/admin/reports",
        headers={"X-Tydes-Admin-Token": "dev-admin-token", "Authorization": f"Bearer {actor_token}"},
    )
    assert reports_response.status_code == 200
    assert any(
        report["target_id"] == post_id
        for report in reports_response.json()["reports"]
    )

    block_response = client.post(
        f"/api/v1/social/blocks/{owner_user_id}",
        headers={"Authorization": f"Bearer {actor_token}"},
    )
    assert block_response.status_code == 200
    assert owner_user_id in block_response.json()["blocked_user_ids"]
    assert owner_user_id not in block_response.json()["followed_user_ids"]

    blocked_posts_response = client.get(
        "/api/v1/social/posts",
        headers={"Authorization": f"Bearer {actor_token}"},
    )
    assert blocked_posts_response.status_code == 200
    assert all(
        post["user_id"] != owner_user_id
        for post in blocked_posts_response.json()
    )

    blocked_profiles_response = client.get(
        "/api/v1/social/profiles",
        headers={"Authorization": f"Bearer {actor_token}"},
    )
    assert blocked_profiles_response.status_code == 200
    assert all(
        profile["user_id"] != owner_user_id
        for profile in blocked_profiles_response.json()
    )

    blocked_list_response = client.get(
        "/api/v1/social/blocked-profiles",
        headers={"Authorization": f"Bearer {actor_token}"},
    )
    assert blocked_list_response.status_code == 200
    assert any(
        profile["user_id"] == owner_user_id
        for profile in blocked_list_response.json()
    )

    unblock_response = client.delete(
        f"/api/v1/social/blocks/{owner_user_id}",
        headers={"Authorization": f"Bearer {actor_token}"},
    )
    assert unblock_response.status_code == 200
    assert owner_user_id not in unblock_response.json()["blocked_user_ids"]

    restored_posts_response = client.get(
        "/api/v1/social/posts",
        headers={"Authorization": f"Bearer {actor_token}"},
    )
    assert restored_posts_response.status_code == 200
    # Unblocking does not silently re-follow the author of a followers-only post.
    assert all(post["id"] != post_id for post in restored_posts_response.json())
    client.post(f"/api/v1/social/follows/{owner_user_id}", headers={"Authorization": f"Bearer {actor_token}"})
    restored_posts_response = client.get("/api/v1/social/posts", headers={"Authorization": f"Bearer {actor_token}"})
    assert any(
        post["id"] == post_id
        for post in restored_posts_response.json()
    )

    notifications_response = client.get(
        "/api/v1/social/notifications",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert notifications_response.status_code == 200
    notifications = notifications_response.json()
    notification_types = {item["type"] for item in notifications}
    assert {"follow", "like"} <= notification_types
    assert all(item["recipient_user_id"] == owner_user_id for item in notifications)
    assert any(
        item["type"] == "like" and item["post_id"] == post_id
        for item in notifications
    )


def test_media_upload_stores_video_thumbnail_locally(monkeypatch, tmp_path):
    access_token = _signup_access_token(monkeypatch, "mediaupload@example.com")
    monkeypatch.setenv("MEDIA_STORAGE_BACKEND", "local")
    monkeypatch.setenv("TYDES_MEDIA_DIR", str(tmp_path / "media"))

    response = client.post(
        "/api/v1/social/media",
        headers={"Authorization": f"Bearer {access_token}"},
        files={
            "file": ("clip.mp4", b"fake video", "video/mp4"),
            "thumbnail": ("clip.jpg", b"fake image", "image/jpeg"),
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["media_type"] == "video"
    assert payload["url"].endswith(".mp4")
    assert payload["thumbnail_url"].endswith("_thumb.jpg")
    assert payload["thumbnail_url"] != payload["url"]
    assert len(list((tmp_path / "media").iterdir())) == 2


def test_r2_posts_hide_legacy_backend_media(monkeypatch):
    monkeypatch.setenv("MEDIA_STORAGE_BACKEND", "r2")

    posts = list(store.list_posts())

    assert all(
        not media.url.startswith("http://127.0.0.1:8000/media/")
        for post in posts
        for media in post.media
    )


def test_direct_r2_video_upload_is_verified_before_posting(monkeypatch):
    import app.modules.social.router as social_router_module
    from app.core.media_storage import R2MediaStorage, StoredObjectMetadata

    class FakeR2Storage(R2MediaStorage):
        def __init__(self):
            self.objects: dict[str, tuple[bytes, str]] = {}

        def public_object_url(self, object_name: str) -> str:
            return f"https://media.example/{object_name}"

        def create_direct_upload_url(
            self,
            object_name: str,
            *,
            content_type: str,
            content_length: int,
            expires_seconds: int,
        ) -> str:
            del content_type, content_length, expires_seconds
            return f"https://upload.example/{object_name}"

        def object_metadata(self, object_name: str) -> StoredObjectMetadata:
            data, content_type = self.objects[object_name]
            return StoredObjectMetadata(size=len(data), content_type=content_type)

        def read_object_range(self, object_name: str, start: int, end: int) -> bytes:
            return self.objects[object_name][0][start : end + 1]

        def promote_object(
            self,
            pending_name: str,
            final_name: str,
            *,
            content_type: str,
        ) -> None:
            data, _ = self.objects.pop(pending_name)
            self.objects[final_name] = (data, content_type)

        def delete_object(self, object_name: str | None) -> None:
            if object_name is not None:
                self.objects.pop(object_name, None)

    email = "premium@protected-upload.example.com"
    monkeypatch.setenv("TYDES_PREMIUM_EMAILS", email)
    access_token = _signup_access_token(monkeypatch, email)
    signed_in_user = store.resolve_session_user(access_token)
    assert signed_in_user is not None
    assert signed_in_user.premium is True
    assert signed_in_user.email_verified is True
    storage = FakeR2Storage()
    monkeypatch.setattr(social_router_module, "configured_media_storage", lambda: storage)

    mvhd = b"".join(
        [
            (28).to_bytes(4, "big"),
            b"mvhd",
            b"\x00\x00\x00\x00",
            (0).to_bytes(4, "big"),
            (0).to_bytes(4, "big"),
            (1_000).to_bytes(4, "big"),
            (30_000).to_bytes(4, "big"),
        ]
    )
    video = (len(mvhd) + 8).to_bytes(4, "big") + b"moov" + mvhd
    thumbnail = b"thumbnail"
    headers = {"Authorization": f"Bearer {access_token}"}
    reservation_response = client.post(
        "/api/v1/social/media/uploads",
        headers=headers,
        json={
            "media_type": "video",
            "content_type": "video/mp4",
            "size_bytes": len(video),
            "thumbnail_content_type": "image/jpeg",
            "thumbnail_size_bytes": len(thumbnail),
        },
    )
    assert reservation_response.status_code == 200
    reservation_id = reservation_response.json()["id"]
    reservation = social_router_module.upload_ledger.get(
        reservation_id,
        signed_in_user.id,
    )
    assert reservation is not None
    storage.objects[reservation.pending_name] = (video, "video/mp4")
    assert reservation.pending_thumbnail_name is not None
    storage.objects[reservation.pending_thumbnail_name] = (
        thumbnail,
        "image/jpeg",
    )

    completed_response = client.post(
        f"/api/v1/social/media/uploads/{reservation_id}/complete",
        headers=headers,
    )
    assert completed_response.status_code == 200
    attachment = completed_response.json()

    post_response = client.post(
        "/api/v1/social/posts",
        headers=headers,
        json={
            "body": "Protected upload",
            "post_type": "general",
            "visibility": "public",
            "media": [attachment],
        },
    )
    assert post_response.status_code == 200
    assert post_response.json()["media"][0]["id"] == reservation_id
