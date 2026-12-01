"""Opt-in, leased push-outbox consumer. Acceptance is not device delivery.

No forecast calls or provider credentials are exposed through this worker. The
default-off delivery and evaluation flags, PostgreSQL leases, current-session
authorization and persistent send budgets all have to agree before network I/O.
"""
from __future__ import annotations

from dataclasses import dataclass
import threading
import time

from fastapi import HTTPException

from app.core.alert_scheduler import bounded_env, enabled as evaluation_enabled
from app.core.push_repository import PushRepository
from app.core.push_rollout import allowed_user_ids, allows_user
from app.core.push_transport import (
    PushResult, apns_configuration, delivery_enabled, notification_payload,
    send_apns, send_web, web_configuration,
)
from app.core.rate_limit import RateLimitRule, api_rate_limiter


_repository_lock = threading.Lock()
_repository_cache: tuple[str, PushRepository] | None = None


def get_push_repository(application_store) -> PushRepository | None:
    """Initialize only after auth/planning schemas exist; never cache failures."""
    auth = application_store.postgres_auth
    planning = application_store.postgres_planning
    if auth is None or planning is None:
        return None
    database_url = getattr(auth, "database_url", None)
    if not database_url or database_url != getattr(planning, "database_url", None):
        return None
    global _repository_cache
    with _repository_lock:
        if _repository_cache is None or _repository_cache[0] != database_url:
            repository = PushRepository(database_url)
            _repository_cache = (database_url, repository)
        return _repository_cache[1]


@dataclass
class PushDeliveryRun:
    materialized: int = 0
    claimed: int = 0
    accepted: int = 0
    cancelled: int = 0
    retried: int = 0
    rejected: int = 0
    failed: int = 0
    limited: int = 0
    skipped: int = 0
    deferred: int = 0


def _enforce_send_budget(limiter, snapshot: dict, *, extra_rules: tuple[RateLimitRule, ...] = ()) -> None:
    user_id = snapshot["event"]["recipient_user_id"]
    limiter.enforce(
        RateLimitRule("push:send:global:minute", "all", bounded_env("PUSH_GLOBAL_SENDS_PER_MINUTE", 10, 1, 60), 60),
        RateLimitRule("push:send:global:day", "all", bounded_env("PUSH_GLOBAL_SENDS_PER_DAY", 1000, 1, 10000), 86400),
        RateLimitRule("push:send:user:hour", user_id, bounded_env("PUSH_USER_SENDS_PER_HOUR", 5, 1, 20), 3600),
        RateLimitRule("push:send:user:day", user_id, bounded_env("PUSH_USER_SENDS_PER_DAY", 20, 1, 100), 86400),
        RateLimitRule("push:send:device:hour", snapshot["registration_id"], bounded_env("PUSH_DEVICE_SENDS_PER_HOUR", 5, 1, 20), 3600),
        *extra_rules,
    )


def _release_unsent(repository, claim: dict, result: PushDeliveryRun, *, retry_seconds: int = 60):
    try:
        repository.release_unsent(claim, retry_seconds=retry_seconds)
    except Exception:
        # A failed release leaves the durable lease recoverable. Never claim
        # an update succeeded when PostgreSQL could not confirm it.
        result.failed += 1


def run_push_deliveries(application_store, *, repository=None, limiter=None,
                        web_sender=None, apns_sender=None, monotonic=time.monotonic) -> PushDeliveryRun:
    result = PushDeliveryRun()
    if not delivery_enabled() or not evaluation_enabled() or allowed_user_ids() == frozenset():
        return result
    try:
        repository = repository if repository is not None else get_push_repository(application_store)
        limiter = limiter if limiter is not None else api_rate_limiter
        # An in-memory limiter must never silently stand in for a shared daily
        # sending budget after a restart or across multiple service replicas.
        if (repository is None or not getattr(repository, "database_url", None)
                or getattr(limiter, "database_url", None) != repository.database_url):
            return result
        web_ready = web_configuration()[0]
        apns_ready = apns_configuration()
        if not (web_ready or apns_ready):
            return result
        deadline = monotonic() + bounded_env("PUSH_DELIVERY_RUN_SECONDS", 30, 5, 60)
        result.materialized = repository.materialize(limit=20)
        claims = repository.claim(limit=bounded_env("PUSH_DELIVERY_BATCH_SIZE", 5, 1, 5))
        result.claimed = len(claims)
    except Exception:
        # Never log exception repr/tracebacks: provider/DB metadata can include
        # capability URLs, device tokens or credentials. Leases remain durable.
        result.failed += 1
        return result
    spot_ids = {spot.id for spot in application_store.spots}
    web_sender = web_sender or send_web
    apns_sender = apns_sender or send_apns
    for index, claim in enumerate(claims):
        wire_attempted = False
        if monotonic() >= deadline:
            # Unfinished leases expire normally; no successful delivery is
            # invented and a new process may safely retry the same leased job.
            result.skipped += 1
            _release_unsent(repository, claim, result)
            continue
        try:
            snapshot = repository.delivery_snapshot(
                claim, spot_ids=spot_ids, email_override=application_store._email_has_premium_override,
            )
            if snapshot is None or not allows_user(snapshot["event"]["recipient_user_id"]):
                repository.finish(claim, None, None)
                result.cancelled += 1
                continue
            try:
                _enforce_send_budget(limiter, snapshot)
            except HTTPException:
                _release_unsent(repository, claim, result, retry_seconds=900)
                result.limited += 1
                # Shared limit or persistence failure applies to later jobs as
                # well. Never reset/fall back to a process-local allowance.
                for remaining in claims[index + 1:]:
                    _release_unsent(repository, remaining, result, retry_seconds=900)
                    result.skipped += 1
                break
            # Budget locks/DB waits may have overlapped a logout, edit, ban or
            # entitlement change. Re-read eligibility after those locks close,
            # immediately before the only outbound provider operation.
            snapshot = repository.delivery_snapshot(
                claim, spot_ids=spot_ids, email_override=application_store._email_has_premium_override,
            )
            if snapshot is None or not allows_user(snapshot["event"]["recipient_user_id"]):
                repository.finish(claim, None, None)
                result.cancelled += 1
                continue
            if monotonic() >= deadline:
                result.skipped += 1
                _release_unsent(repository, claim, result)
                continue
            payload = notification_payload(snapshot["event"], snapshot)
            try:
                if snapshot["platform"] == "web" and web_ready:
                    wire_attempted = True
                    outcome = web_sender(snapshot["secret_payload"], payload, ttl=snapshot["ttl"])
                elif snapshot["platform"] == "apns" and apns_ready:
                    secret = snapshot["secret_payload"]
                    wire_attempted = True
                    outcome = apns_sender(secret["token"], secret["environment"], payload, ttl=snapshot["ttl"])
                else:
                    outcome = PushResult("unavailable")
            except Exception:
                # An ambiguous connection failure can have been accepted. Keep
                # the same event/collapse identifier on a bounded retry.
                outcome = PushResult("retry")
            if outcome.status == "unavailable":
                # Both transports return unavailable only before any provider
                # I/O, e.g. a key/configuration changed during this run.
                _release_unsent(repository, claim, result, retry_seconds=900)
                result.deferred += 1
                continue
            repository.finish(claim, outcome, snapshot)
            if outcome.status == "accepted": result.accepted += 1
            elif outcome.status in {"retry", "unavailable"}: result.retried += 1
            else: result.rejected += 1
        except Exception:
            # A database failure must not permanently cancel a potentially
            # eligible job. Its owned lease will expire and permit recovery.
            result.failed += 1
            if not wire_attempted:
                _release_unsent(repository, claim, result)
    try:
        repository.prune()
    except Exception:
        result.failed += 1
    return result
