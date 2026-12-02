"""All notification-producing engagement toggles share a durable account budget."""
import importlib

import pytest

from test_event_repost_notifications import activity, _headers
from app.core.rate_limit import RateLimitRule, SlidingWindowRateLimiter


def _engagement_calls(activity, monkeypatch):
    calls = []
    for name in ("set_user_follow", "set_post_like", "set_post_repost", "set_event_rsvp"):
        monkeypatch.setattr(activity.store, name,
                            lambda *args, _name=name: calls.append((_name, args)) or {})
    return calls


def _paths(activity):
    return [f"/api/v1/social/follows/{activity.users['host'].id}",
            "/api/v1/social/posts/post/likes", "/api/v1/social/posts/post/reposts",
            "/api/v1/social/posts/surf_plan/rsvp"]


def test_budget_is_shared_across_all_engagement_types_and_accounts_are_separate(activity, monkeypatch):
    router = importlib.import_module("app.modules.social.router")
    monkeypatch.setattr(router, "api_rate_limiter", SlidingWindowRateLimiter())
    calls = _engagement_calls(activity, monkeypatch)
    paths = _paths(activity)
    for index in range(120):
        # Every route and both active/undo directions spend the same allowance.
        method = activity.client.post if (index // len(paths)) % 2 == 0 else activity.client.delete
        assert method(paths[index % len(paths)], headers=_headers("guest")).status_code == 200
    assert len(calls) == 120
    for path in paths:
        for method in (activity.client.post, activity.client.delete):
            response = method(path, headers=_headers("guest"))
            assert response.status_code == 429
            assert int(response.headers["Retry-After"]) > 0
    assert len(calls) == 120  # Rejection happens before any store action.
    assert activity.client.post(paths[0], headers=_headers("other")).status_code == 200
    assert len(calls) == 121


def test_daily_engagement_limit_cannot_be_avoided_by_endpoint_switching(activity, monkeypatch):
    router = importlib.import_module("app.modules.social.router")
    limiter = SlidingWindowRateLimiter()
    monkeypatch.setattr(router, "api_rate_limiter", limiter)
    calls = _engagement_calls(activity, monkeypatch)
    user_id = activity.users["guest"].id
    # Fill only the day bucket, leaving the short window empty.
    for _ in range(1000):
        limiter.enforce(RateLimitRule("social:engagement:user:day", user_id, 1000, 86400))
    for path in _paths(activity):
        assert activity.client.post(path, headers=_headers("guest")).status_code == 429
    assert calls == []


def test_persistent_limit_failure_rejects_before_store_instead_of_memory_fallback(activity, monkeypatch):
    router = importlib.import_module("app.modules.social.router")
    limiter = SlidingWindowRateLimiter()
    limiter.database_url = "postgresql://unavailable-unit-test"
    limiter._schema_ready = True
    monkeypatch.setattr(limiter, "_connect", lambda: (_ for _ in ()).throw(OSError("database unavailable")))
    monkeypatch.setattr(router, "api_rate_limiter", limiter)
    calls = _engagement_calls(activity, monkeypatch)
    response = activity.client.post(_paths(activity)[0], headers=_headers("guest"))
    assert response.status_code == 503 and response.headers["Retry-After"] == "15"
    assert calls == [] and limiter._events == {}


def test_engagement_budget_does_not_prevent_block_or_post_deletion(activity, monkeypatch):
    router = importlib.import_module("app.modules.social.router")
    limiter = SlidingWindowRateLimiter()
    monkeypatch.setattr(router, "api_rate_limiter", limiter)
    user_id = activity.users["host"].id
    for _ in range(120):
        limiter.enforce(RateLimitRule("social:engagement:user:5min", user_id, 120, 300))
    security_calls = []
    monkeypatch.setattr(activity.store, "set_user_block", lambda *args: security_calls.append(args) or {})
    assert activity.client.post(f"/api/v1/social/blocks/{activity.users['guest'].id}", headers=_headers("host")).status_code == 200
    assert activity.client.delete(f"/api/v1/social/blocks/{activity.users['guest'].id}", headers=_headers("host")).status_code == 200
    assert len(security_calls) == 2
    # No media is attached, so this invokes only normal owned-post deletion.
    assert activity.client.delete("/api/v1/social/posts/post", headers=_headers("host")).status_code == 200
