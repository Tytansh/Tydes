"""Default-off social activity sender using the existing shared push budgets."""
from __future__ import annotations

import threading
import time

from fastapi import HTTPException

from app.core.alert_scheduler import bounded_env, enabled as evaluation_enabled
from app.core.push_rollout import allows_canary_user
from app.core.push_sender import PushDeliveryRun, _enforce_send_budget, _release_unsent
from app.core.push_transport import (
    PushResult, apns_configuration, delivery_enabled, send_apns, send_web,
    social_notification_payload, web_configuration,
)
from app.core.rate_limit import api_rate_limiter
from app.core.social_push_repository import SocialPushRepository, social_push_enabled


_repository_lock = threading.Lock()
_repository_cache: tuple[str, SocialPushRepository] | None = None


def get_social_push_repository(application_store) -> SocialPushRepository | None:
    auth, social = application_store.postgres_auth, application_store.postgres_social
    if auth is None or social is None:
        return None
    database_url = getattr(auth, "database_url", None)
    if not database_url or database_url != getattr(social, "database_url", None):
        return None
    global _repository_cache
    with _repository_lock:
        if _repository_cache is None or _repository_cache[0] != database_url:
            repository = SocialPushRepository(database_url)
            _repository_cache = (database_url, repository)
        return _repository_cache[1]


def run_social_push_deliveries(application_store, *, repository=None, limiter=None,
                               web_sender=None, apns_sender=None, monotonic=time.monotonic) -> PushDeliveryRun:
    result = PushDeliveryRun()
    if not social_push_enabled() or not delivery_enabled() or not evaluation_enabled():
        return result
    try:
        repository = repository if repository is not None else get_social_push_repository(application_store)
        limiter = limiter if limiter is not None else api_rate_limiter
        if (repository is None or not getattr(repository, "database_url", None)
                or getattr(limiter, "database_url", None) != repository.database_url):
            return result
        web_ready, apns_ready = web_configuration()[0], apns_configuration()
        if not (web_ready or apns_ready):
            return result
        deadline = monotonic() + bounded_env("PUSH_DELIVERY_RUN_SECONDS", 30, 5, 60)
        result.materialized = repository.materialize(limit=20)
        claims = repository.claim(limit=bounded_env("PUSH_DELIVERY_BATCH_SIZE", 5, 1, 5))
        result.claimed = len(claims)
    except Exception:
        result.failed += 1
        return result
    for index, claim in enumerate(claims):
        attempted = False
        if monotonic() >= deadline:
            _release_unsent(repository, claim, result)
            result.skipped += 1
            continue
        try:
            snapshot = repository.delivery_snapshot(claim)
            if (snapshot is None or not social_push_enabled() or not delivery_enabled() or not evaluation_enabled()
                    or not allows_canary_user(snapshot["event"]["recipient_user_id"])):
                repository.finish(claim, None, None)
                result.cancelled += 1
                continue
            try:
                _enforce_send_budget(limiter, snapshot)
            except HTTPException:
                _release_unsent(repository, claim, result, retry_seconds=900)
                result.limited += 1
                for pending in claims[index + 1:]:
                    _release_unsent(repository, pending, result, retry_seconds=900)
                    result.skipped += 1
                break
            snapshot = repository.delivery_snapshot(claim)
            if (snapshot is None or not social_push_enabled() or not delivery_enabled() or not evaluation_enabled()
                    or not allows_canary_user(snapshot["event"]["recipient_user_id"])):
                repository.finish(claim, None, None)
                result.cancelled += 1
                continue
            if monotonic() >= deadline:
                _release_unsent(repository, claim, result)
                result.skipped += 1
                continue
            payload = social_notification_payload(snapshot["event"], snapshot)
            try:
                if snapshot["platform"] == "web" and web_ready:
                    attempted = True
                    outcome = (web_sender or send_web)(snapshot["secret_payload"], payload, ttl=snapshot["ttl"])
                elif snapshot["platform"] == "apns" and apns_ready:
                    attempted = True
                    secret = snapshot["secret_payload"]
                    outcome = (apns_sender or send_apns)(secret["token"], secret["environment"], payload, ttl=snapshot["ttl"])
                else:
                    outcome = PushResult("unavailable")
            except Exception:
                outcome = PushResult("retry")
            if outcome.status == "unavailable":
                _release_unsent(repository, claim, result, retry_seconds=900)
                result.deferred += 1
                continue
            repository.finish(claim, outcome, snapshot)
            if outcome.status == "accepted": result.accepted += 1
            elif outcome.status == "retry": result.retried += 1
            else: result.rejected += 1
        except Exception:
            result.failed += 1
            if not attempted:
                _release_unsent(repository, claim, result)
    try:
        repository.prune()
    except Exception:
        result.failed += 1
    return result
