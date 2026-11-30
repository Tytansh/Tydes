import pytest
from fastapi import HTTPException

from app.core.rate_limit import RateLimitRule, SlidingWindowRateLimiter


def test_persistent_limit_failure_rejects_without_local_budget_fallback(monkeypatch):
    limiter = SlidingWindowRateLimiter()
    limiter.database_url = "postgresql://synthetic-test.invalid/limits"
    limiter._schema_ready = True
    monkeypatch.setattr(limiter, "_enforce_postgres", lambda _: (_ for _ in ()).throw(RuntimeError("db offline")))
    monkeypatch.setattr(limiter, "_enforce_memory", lambda _: pytest.fail("must not allow a new local spending budget"))
    with pytest.raises(HTTPException) as failure:
        limiter.enforce(RateLimitRule("upload", "test-user", 10, 60))
    assert failure.value.status_code == 503
    assert failure.value.headers["Retry-After"] == "15"


def test_local_only_development_still_uses_memory_limits():
    limiter = SlidingWindowRateLimiter()
    rule = RateLimitRule("upload", "test-user", 1, 60)
    limiter.enforce(rule)
    with pytest.raises(HTTPException) as failure:
        limiter.enforce(rule)
    assert failure.value.status_code == 429


def test_explicit_shared_rate_limit_rejection_is_preserved(monkeypatch):
    limiter = SlidingWindowRateLimiter()
    limiter.database_url = "postgresql://synthetic-test.invalid/limits"
    limiter._schema_ready = True
    def reject(_):
        raise HTTPException(429, "Too many requests", headers={"Retry-After": "30"})
    monkeypatch.setattr(limiter, "_enforce_postgres", reject)
    with pytest.raises(HTTPException) as failure:
        limiter.enforce(RateLimitRule("upload", "test-user", 1, 60))
    assert failure.value.status_code == 429
    assert failure.value.headers["Retry-After"] == "30"
