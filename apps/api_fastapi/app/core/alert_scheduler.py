"""Opt-in server evaluation and durable outbox, not an APNs/WebPush sender.

Disabled by default. A first/configuration-changed check establishes a baseline;
only a later transition into a match may enqueue an event. No delivery is faked.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import os
import time

from app.core import alert_policy
from app.core.models import Alert
from app.core.push_rollout import allowed_user_ids, allows_user
from app.core.alert_worker_config import AlertWorkerConfig, bounded_env, evaluation_operation_reservation
from app.core.alert_snapshots import AlertForecastSnapshots, AlertProviderBudgetExhausted

logger = logging.getLogger(__name__)
EVALUATION_FIELDS = frozenset({"status", "status_reason", "last_evaluated_at", "last_triggered_at", "next_check_at"})


def alert_configuration(alert: Alert) -> str:
    payload = alert.model_dump(mode="json", exclude=EVALUATION_FIELDS)
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def enabled() -> bool:
    return os.getenv("ALERT_EVALUATION_ENABLED", "false").strip().lower() == "true"


@dataclass(frozen=True)
class AlertClaim:
    alert_id: str
    user_id: str
    token: str
    configuration: str


@dataclass
class EvaluationRun:
    claimed: int = 0
    evaluated: int = 0
    completed: int = 0
    skipped: int = 0
    failed: int = 0
    deferred_provider_budget: int = 0
    deferred_deadline: int = 0
    provider_operations_reserved: int = 0
    snapshots_reused: int = 0


def _shared_claims(repository, snapshots, config, deadline, monotonic):
    """Lease only tiny chunks; drain known spots before another cold fetch.

    The first cold claim remains oldest-due-first. No speculative provider I/O
    or unbounded leases, and no account snapshots are shared between claims.
    """
    claimed = 0
    while claimed < config.max_jobs_per_run and monotonic() < deadline:
        claims = []
        if snapshots.spot_ids:
            claims = repository.claim_due_alerts(
                limit=min(5, config.max_jobs_per_run - claimed), lease_seconds=180,
                spot_ids=snapshots.spot_ids,
            )
        if not claims:
            if snapshots.remaining < 4:
                return
            claims = repository.claim_due_alerts(limit=1, lease_seconds=180)
        if not claims:
            return
        claimed += len(claims)
        yield from claims


def run_alert_evaluations(store, *, force: bool = False, monotonic=time.monotonic) -> EvaluationRun:
    result = EvaluationRun()
    repository = store.postgres_planning
    # The single-host JSON fallback has no shared replica lease/outbox. It must
    # never silently impersonate durable background notification delivery.
    if not (force or enabled()) or repository is None or allowed_user_ids() == frozenset():
        return result
    config = AlertWorkerConfig.from_env()
    budget = config.provider_operations
    deadline = monotonic() + config.run_seconds
    repository.seed_alert_jobs(limit=100)
    snapshots = AlertForecastSnapshots(budget) if config.shared_snapshots else None
    if snapshots is not None:
        claims = _shared_claims(repository, snapshots, config, deadline, monotonic)
    else:
        claims = repository.claim_due_alerts(limit=config.batch_size, lease_seconds=180)
        result.claimed = len(claims)
    spot_ids = {spot.id for spot in store.spots}
    for claim in claims:
        if snapshots is not None:
            result.claimed += 1
        try:
            if not allows_user(claim.user_id):
                repository.release_alert_claim(claim, retry_after=timedelta(minutes=15))
                result.skipped += 1
                continue
            if monotonic() >= deadline:
                repository.release_alert_claim(claim, retry_after=timedelta(minutes=5))
                result.skipped += 1
                result.deferred_deadline += 1
                continue
            with store._alert_scope(claim.user_id) as (alerts, user):
                if not user.email_verified or user.banned:
                    snapshot = None
                else:
                    alert_policy.reconcile(alerts, user, spot_ids)
                    snapshot = next((alert.model_copy(deep=True) for alert in alerts
                                     if alert.id == claim.alert_id and alert.enabled
                                     and alert_configuration(alert) == claim.configuration), None)
            if snapshot is None:
                repository.release_alert_claim(claim, retry_after=timedelta(hours=4))
                result.skipped += 1
                continue
            # Each provider can need two endpoint calls (marine + weather, or
            # station + tides), each with one retry. Count all four attempts
            # even when an existing shared cache will satisfy the operation.
            cost = evaluation_operation_reservation(forecast=snapshot.wave_enabled or snapshot.wind_enabled,
                                                    tide=snapshot.tide_enabled)
            if snapshots is None and cost > budget:
                repository.release_alert_claim(claim, retry_after=timedelta(minutes=5))
                result.skipped += 1
                result.deferred_provider_budget += 1
                continue
            if snapshots is None:
                budget -= cost
                result.provider_operations_reserved += cost
            candidate = snapshot.model_copy(deep=True)
            if not allows_user(claim.user_id):
                repository.release_alert_claim(claim, retry_after=timedelta(minutes=15))
                result.skipped += 1
                continue
            # No planning/auth transaction or DB lock spans this provider I/O.
            with store.request_user_context(user):
                if snapshots is None:
                    store._evaluate_alert(candidate)
                else:
                    store._evaluate_alert(candidate, snapshots=snapshots)
            result.evaluated += 1
            if repository.complete_alert_claim(
                claim, candidate, spot_ids=spot_ids,
                email_override=store._email_has_premium_override(user.email),
            ):
                result.completed += 1
            else:
                repository.release_alert_claim(claim, retry_after=timedelta(minutes=15))
                result.skipped += 1
        except AlertProviderBudgetExhausted:
            repository.release_alert_claim(claim, retry_after=timedelta(minutes=5))
            result.skipped += 1
            result.deferred_provider_budget += 1
        except Exception:
            result.failed += 1
            logger.error("Scheduled alert evaluation failed")
            try:
                repository.release_alert_claim(claim, retry_after=timedelta(minutes=15))
            except Exception:
                # An expired lease is reclaimable; no fake successful delivery.
                logger.error("Could not release scheduled alert claim")
    repository.prune_alert_outbox(limit=100)
    if snapshots is not None:
        result.provider_operations_reserved = snapshots.reserved
        result.snapshots_reused = snapshots.reused
    if result.claimed:
        logger.info("Alert evaluation run: claimed=%d evaluated=%d completed=%d skipped=%d failed=%d "
                    "provider_budget_deferred=%d deadline_deferred=%d operations_reserved=%d snapshots_reused=%d",
                    result.claimed, result.evaluated, result.completed, result.skipped, result.failed,
                    result.deferred_provider_budget, result.deferred_deadline,
                    result.provider_operations_reserved, result.snapshots_reused)
    return result
