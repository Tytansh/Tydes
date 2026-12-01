"""One explicit canary-only Web Push test; no forecasts, outbox or retry path."""
from __future__ import annotations

import asyncio
import os
from threading import Event

from fastapi import HTTPException

from app.core.alert_scheduler import enabled as evaluation_enabled
from app.core.push_rollout import allows_canary_user
from app.core.push_sender import _enforce_send_budget, get_push_repository
from app.core.push_transport import INSTALL_ID, SAFE_ID, delivery_enabled, send_web, web_configuration
from app.core.rate_limit import RateLimitRule, api_rate_limiter


class _TestFailure(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail


def test_enabled_for(user_id: str) -> bool:
    return (os.getenv("PUSH_TEST_ENABLED", "false").strip().lower() == "true"
            and delivery_enabled() and evaluation_enabled() and allows_canary_user(user_id))


def test_notification_payload(snapshot: dict) -> dict:
    data = {"type": "push_test", "user_id": snapshot["event"]["recipient_user_id"],
            "event_id": snapshot["event"]["id"], "installation_id": snapshot["installation_id"],
            "generation": snapshot["generation"]}
    if (any(not isinstance(value, str) or not SAFE_ID.fullmatch(value) for value in data.values())
            or not INSTALL_ID.fullmatch(data["installation_id"]) or not INSTALL_ID.fullmatch(data["generation"])):
        raise ValueError("Invalid notification test")
    return {"title": "TYDES notification test", "body": "This is a test notification. No surf conditions were evaluated.",
            "tag": data["event_id"], "data": data}


def _current_snapshot(snapshot: dict | None, claim: dict, user_id: str) -> bool:
    return (isinstance(snapshot, dict) and snapshot.get("platform") == "web"
            and snapshot.get("registration_id") == claim["registration_id"]
            and snapshot.get("revision") == claim["revision"]
            and isinstance(snapshot.get("event"), dict)
            and snapshot["event"].get("recipient_user_id") == user_id
            and snapshot["event"].get("id") == claim["event_id"])


def _claim_test(application_store, *, registration_id: str, user_id: str, session_hash: str,
                repository=None, limiter=None):
    if not test_enabled_for(user_id) or not web_configuration()[0]:
        raise HTTPException(503, "Notification testing is not available.")
    try:
        repository = repository if repository is not None else get_push_repository(application_store)
        limiter = limiter if limiter is not None else api_rate_limiter
        if (repository is None or not getattr(repository, "database_url", None)
                or getattr(limiter, "database_url", None) != repository.database_url):
            raise _TestFailure(503, "Notification testing is not available.")
        claim = repository.claim_test(registration_id=registration_id, user_id=user_id, session_hash=session_hash)
        if claim is None:
            raise _TestFailure(409, "This test registration is unavailable, changed, or already used.")
        return repository, limiter, claim
    except _TestFailure as error:
        raise HTTPException(error.status_code, error.detail) from None
    except Exception:
        raise HTTPException(503, "Test setup could not be confirmed. This registration will not be retried.") from None


def _perform_test(repository, limiter, claim: dict, *, user_id: str, session_hash: str, web_sender=None,
                  cancelled: Event | None = None) -> dict:
    provider_attempted = False
    try:
        snapshot = repository.test_snapshot(claim, user_id=user_id, session_hash=session_hash)
        if (not _current_snapshot(snapshot, claim, user_id) or not test_enabled_for(user_id)
                or (cancelled is not None and cancelled.is_set())):
            repository.finish_test(claim, "cancelled")
            raise _TestFailure(409, "This test registration is no longer available.")
        # All test/global/device reservations are atomic in the same shared
        # limiter. Never substitute a local allowance after a database failure.
        _enforce_send_budget(limiter, snapshot, extra_rules=(
            RateLimitRule("push:test:user:hour", user_id, 1, 3600),
            RateLimitRule("push:test:user:day", user_id, 5, 86400),
        ))
        # A logout, account change, rollout change or fresh registration may
        # have overlapped the persistent budget lock. Re-read before any I/O.
        snapshot = repository.test_snapshot(claim, user_id=user_id, session_hash=session_hash)
        if (not _current_snapshot(snapshot, claim, user_id) or not test_enabled_for(user_id) or not web_configuration()[0]
                or (cancelled is not None and cancelled.is_set())):
            repository.finish_test(claim, "cancelled")
            raise _TestFailure(409, "This test registration is no longer available.")
        payload = test_notification_payload(snapshot)
        if cancelled is not None and cancelled.is_set():
            repository.finish_test(claim, "cancelled")
            raise _TestFailure(409, "This test registration is no longer available.")
        provider_attempted = True
        outcome = (web_sender or send_web)(snapshot["secret_payload"], payload, ttl=120)
        if outcome.status != "accepted":
            repository.finish_test(claim, "unknown" if outcome.status in {"retry", "unavailable"} else "rejected")
            raise _TestFailure(503, "Test delivery was not confirmed. This registration will not be retried.")
        repository.finish_test(claim, "accepted")
        return {"status": "accepted", "message": "The push service accepted the test. Delivery has not been confirmed."}
    except _TestFailure as error:
        # Only this module's fixed presentation strings may escape. No provider
        # or database HTTPException detail/headers are ever reflected.
        raise HTTPException(error.status_code, error.detail) from None
    except HTTPException as error:
        if claim is not None and not provider_attempted and error.status_code == 429:
            try:
                repository.finish_test(claim, "cancelled")
            except Exception:
                pass
            raise HTTPException(429, "The notification test limit has been reached. This registration will not be retried.",
                                headers={"Retry-After": "3600"}) from None
        if claim is not None:
            try:
                repository.finish_test(claim, "unknown" if provider_attempted else "cancelled")
            except Exception:
                pass
        raise HTTPException(503, "Test delivery was not confirmed. This registration will not be retried.") from None
    except Exception:
        try:
            repository.finish_test(claim, "unknown" if provider_attempted else "cancelled")
        except Exception:
            pass
        # A provider may have accepted an interrupted request. The durable
        # consumed revision prevents both automatic and manual duplicate I/O.
        raise HTTPException(503, "Test delivery was not confirmed. This registration will not be retried.") from None


async def send_test_notification(application_store, *, registration_id: str, user_id: str, session_hash: str,
                                 repository=None, limiter=None, web_sender=None, sleep=asyncio.sleep) -> dict:
    """One bounded in-request attempt, allowing the owner to close the PWA.

    No transaction/connection spans the ten-second wait. Ordinary HTTP client
    disconnects do not request cancellation of this bounded handler. Explicit
    task/shutdown cancellation stops it without retrying its consumed revision.
    A provider call already in flight may finish, as with ordinary delivery.
    It is deliberately not a durable queue or detached background task.
    """
    cancelled = Event()
    try:
        context = await asyncio.to_thread(_claim_test, application_store, registration_id=registration_id,
            user_id=user_id, session_hash=session_hash, repository=repository, limiter=limiter)
        await sleep(10)
        claimed_repository, shared_limiter, claim = context
        return await asyncio.to_thread(_perform_test, claimed_repository, shared_limiter, claim,
            user_id=user_id, session_hash=session_hash, web_sender=web_sender, cancelled=cancelled)
    except asyncio.CancelledError:
        # An already-running database wait cannot be interrupted by to_thread,
        # so deny provider I/O after it returns instead of detaching more work.
        cancelled.set()
        raise
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, "Test delivery was not confirmed. This registration will not be retried.") from None
