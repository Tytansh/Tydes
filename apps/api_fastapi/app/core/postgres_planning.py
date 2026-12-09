from __future__ import annotations

import os
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import secrets
from typing import Any

from app.core.models import Alert, Trip, User
from app.core import alert_policy
from app.core.push_rollout import allowed_user_ids, allows_user
from app.core.alert_scheduler import AlertClaim, EVALUATION_FIELDS, alert_configuration


class PostgresPlanningRepository:
    """Persist private trip plans and surf alerts by owning account."""

    _BOOTSTRAP_KEY = "planning-state-v1"

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url
        self._ensure_schema()

    @classmethod
    def from_env(cls) -> "PostgresPlanningRepository | None":
        database_url = os.getenv("DATABASE_URL", "").strip()
        if not database_url:
            return None
        return cls(database_url)

    def bootstrap_from_state(
        self,
        *,
        trips: list[Trip],
        alerts: list[Alert],
    ) -> None:
        with self._connect() as connection:
            migrated = connection.execute(
                "SELECT 1 FROM planning_migrations WHERE migration_key = %s",
                (self._BOOTSTRAP_KEY,),
            ).fetchone()
            if migrated is not None:
                return

            for trip in trips:
                connection.execute(
                    """
                    INSERT INTO planning_trips (id, user_id, payload)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (id) DO NOTHING
                    """,
                    (trip.id, trip.user_id, self._jsonb(trip.model_dump(mode="json"))),
                )
            for alert in alerts:
                connection.execute(
                    """
                    INSERT INTO planning_alerts (id, user_id, payload)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (id) DO NOTHING
                    """,
                    (
                        alert.id,
                        alert.user_id,
                        self._jsonb(alert.model_dump(mode="json")),
                    ),
                )
            connection.execute(
                """
                INSERT INTO planning_migrations (migration_key)
                VALUES (%s)
                ON CONFLICT (migration_key) DO NOTHING
                """,
                (self._BOOTSTRAP_KEY,),
            )

    def list_trips(self, user_id: str) -> list[Trip]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT payload FROM planning_trips
                WHERE user_id = %s
                ORDER BY payload->>'start_date', created_at
                """,
                (user_id,),
            ).fetchall()
        return [Trip.model_validate(_payload_dict(row["payload"])) for row in rows]

    def save_trip(self, trip: Trip) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO planning_trips (id, user_id, payload)
                VALUES (%s, %s, %s)
                ON CONFLICT (id) DO UPDATE
                SET user_id = EXCLUDED.user_id,
                    payload = EXCLUDED.payload,
                    updated_at = NOW()
                WHERE planning_trips.user_id = EXCLUDED.user_id
                """,
                (trip.id, trip.user_id, self._jsonb(trip.model_dump(mode="json"))),
            )

    def list_alerts(self, user_id: str) -> list[Alert]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT payload FROM planning_alerts
                WHERE user_id = %s
                ORDER BY created_at, id
                """,
                (user_id,),
            ).fetchall()
        return [Alert.model_validate(_payload_dict(row["payload"])) for row in rows]

    @contextmanager
    def alert_transaction(self, user_id: str):
        """Serialize all mutations, including an initially empty alert list."""
        with self._connect() as connection:
            with connection.transaction():
                connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                                   ("tydes-alert-policy:" + user_id,))
                records = connection.execute("""SELECT payload FROM planning_alerts
                    WHERE user_id=%s ORDER BY created_at,id FOR UPDATE""", (user_id,)).fetchall()
                alerts = [Alert.model_validate(_payload_dict(row["payload"])) for row in records]
                before = {alert.id: alert.model_dump(mode="json") for alert in alerts}
                yield alerts
                if len({alert.id for alert in alerts}) != len(alerts) or any(
                        alert.user_id != user_id for alert in alerts):
                    raise ValueError("Alert transaction owner mismatch")
                present = {alert.id for alert in alerts}
                for removed in before.keys() - present:
                    connection.execute("DELETE FROM planning_alerts WHERE id=%s AND user_id=%s", (removed, user_id))
                for alert in alerts:
                    payload = alert.model_dump(mode="json")
                    if before.get(alert.id) == payload:
                        continue
                    saved = connection.execute("""INSERT INTO planning_alerts (id,user_id,payload)
                        VALUES (%s,%s,%s) ON CONFLICT(id) DO UPDATE
                        SET payload=EXCLUDED.payload,updated_at=NOW()
                        WHERE planning_alerts.user_id=EXCLUDED.user_id RETURNING id""",
                        (alert.id, user_id, self._jsonb(payload))).fetchone()
                    if saved is None:
                        raise ValueError("Alert belongs to another account")
                    previous = before.get(alert.id)
                    if previous is None or alert_configuration(Alert.model_validate(previous)) != alert_configuration(alert):
                        self._sync_alert_job(connection, alert)

    def _sync_alert_job(self, connection, alert: Alert) -> None:
        connection.execute("""INSERT INTO alert_evaluation_jobs(alert_id,user_id,configuration,next_due_at)
            VALUES(%s,%s,%s,%s) ON CONFLICT(alert_id) DO UPDATE SET
              configuration=EXCLUDED.configuration,next_due_at=EXCLUDED.next_due_at,
              baseline_at=NULL,last_status=NULL,lease_token=NULL,leased_until=NULL
            WHERE alert_evaluation_jobs.configuration<>EXCLUDED.configuration""",
            (alert.id, alert.user_id, alert_configuration(alert), alert.next_check_at))

    def seed_alert_jobs(self, *, limit: int = 100) -> int:
        """One persistent ID walk for legacy rows, never an all-account request scan."""
        limit = min(max(limit, 1), 100)
        with self._connect() as connection, connection.transaction():
            checkpoint = connection.execute("""SELECT last_alert_id,completed FROM alert_scheduler_bootstrap
                WHERE id=1 FOR UPDATE SKIP LOCKED""").fetchone()
            if checkpoint is None or checkpoint["completed"]:
                return 0
            rows = connection.execute("""SELECT payload FROM planning_alerts
                WHERE id>%s ORDER BY id LIMIT %s""", (checkpoint["last_alert_id"], limit)).fetchall()
            for row in rows:
                self._sync_alert_job(connection, Alert.model_validate(_payload_dict(row["payload"])))
            last_id = Alert.model_validate(_payload_dict(rows[-1]["payload"])).id if rows else checkpoint["last_alert_id"]
            connection.execute("UPDATE alert_scheduler_bootstrap SET last_alert_id=%s,completed=%s WHERE id=1",
                               (last_id, len(rows) < limit))
            return len(rows)

    def claim_due_alerts(self, *, limit: int = 3, lease_seconds: int = 180,
                         spot_ids: set[str] | None = None) -> list[AlertClaim]:
        allowed = allowed_user_ids()
        if allowed == frozenset():
            return []
        if spot_ids is not None and not spot_ids:
            return []
        scope = " AND jobs.user_id=ANY(%s)" if allowed is not None else ""
        spot_scope = " AND alerts.payload->>'spot_id'=ANY(%s)" if spot_ids is not None else ""
        now = datetime.now(timezone.utc)
        with self._connect() as connection, connection.transaction():
            rows = connection.execute("""SELECT jobs.alert_id,jobs.user_id,jobs.configuration
                FROM alert_evaluation_jobs AS jobs JOIN planning_alerts AS alerts ON alerts.id=jobs.alert_id
                JOIN auth_accounts AS accounts ON accounts.user_payload->>'id'=jobs.user_id
                WHERE jobs.next_due_at<=%s AND (jobs.leased_until IS NULL OR jobs.leased_until<=%s)
                  AND COALESCE((alerts.payload->>'enabled')::boolean,FALSE)
                  AND COALESCE((accounts.user_payload->>'email_verified')::boolean,FALSE)
                  AND NOT COALESCE((accounts.user_payload->>'banned')::boolean,FALSE)""" + scope + spot_scope + """
                ORDER BY jobs.next_due_at,jobs.alert_id LIMIT %s FOR UPDATE OF jobs SKIP LOCKED""",
                (now, now, *([sorted(allowed)] if allowed is not None else []),
                 *([sorted(spot_ids)] if spot_ids is not None else []), min(max(limit, 1), 5))).fetchall()
            claims = []
            for row in rows:
                token = secrets.token_hex(16)
                connection.execute("UPDATE alert_evaluation_jobs SET lease_token=%s,leased_until=%s WHERE alert_id=%s",
                                   (token, now + timedelta(seconds=min(max(lease_seconds, 30), 300)), row["alert_id"]))
                claims.append(AlertClaim(row["alert_id"], row["user_id"], token, row["configuration"]))
        return claims

    def release_alert_claim(self, claim: AlertClaim, *, retry_after: timedelta) -> None:
        delay = min(max(retry_after.total_seconds(), 60), 24 * 60 * 60)
        with self._connect() as connection:
            connection.execute("""UPDATE alert_evaluation_jobs SET lease_token=NULL,leased_until=NULL,next_due_at=%s
                WHERE alert_id=%s AND user_id=%s AND lease_token=%s""",
                (datetime.now(timezone.utc) + timedelta(seconds=delay), claim.alert_id, claim.user_id, claim.token))

    def complete_alert_claim(self, claim: AlertClaim, candidate: Alert, *, spot_ids: set[str], email_override: bool) -> bool:
        """Commit fresh eligibility, evaluation and outbox episode in one transaction."""
        now = datetime.now(timezone.utc)
        if candidate.id != claim.alert_id or candidate.user_id != claim.user_id or not allows_user(claim.user_id):
            return False
        with self._connect() as connection, connection.transaction():
            connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("tydes-alert-policy:" + claim.user_id,))
            # Match alert edits/deletion: account -> alert rows -> job. Taking
            # the job first can deadlock a DELETE that already owns the alert
            # row and is cascading into its job/outbox foreign keys.
            account = connection.execute("SELECT user_payload FROM auth_accounts WHERE user_payload->>'id'=%s FOR SHARE",
                                         (claim.user_id,)).fetchone()
            if account is None:
                return False
            user = User.model_validate(_payload_dict(account["user_payload"]))
            if not allows_user(user.id):
                return False
            if not user.email_verified or user.banned:
                self._cancel_recipient_outbox(connection, user.id)
                return False
            rows = connection.execute("SELECT payload FROM planning_alerts WHERE user_id=%s ORDER BY created_at,id FOR UPDATE",
                                      (claim.user_id,)).fetchall()
            job = connection.execute("""SELECT * FROM alert_evaluation_jobs
                WHERE alert_id=%s AND user_id=%s AND lease_token=%s AND leased_until>%s FOR UPDATE""",
                (claim.alert_id, claim.user_id, claim.token, datetime.now(timezone.utc))).fetchone()
            now = datetime.now(timezone.utc)
            # The row lock itself may have waited. Never extend an expired
            # logical lease merely because its SELECT began before expiry.
            if job is None or job["leased_until"] <= now:
                return False
            if user.subscription_active is not None:
                paid = user.subscription_active and (user.subscription_expires_at is None or user.subscription_expires_at > now)
                user.premium = bool(paid or user.admin_premium or email_override)
            alerts = [Alert.model_validate(_payload_dict(row["payload"])) for row in rows]
            alert_policy.reconcile(alerts, user, spot_ids)
            current = next((alert for alert in alerts if alert.id == claim.alert_id), None)
            if current is None or not current.enabled or alert_configuration(current) != claim.configuration:
                return False
            if current.last_evaluated_at is not None and candidate.last_evaluated_at is not None and current.last_evaluated_at > candidate.last_evaluated_at:
                return False
            if candidate.last_evaluated_at is None or candidate.last_evaluated_at > now + timedelta(seconds=5):
                return False
            for field in EVALUATION_FIELDS:
                setattr(current, field, getattr(candidate, field))
            episode = int(job["episode"])
            if job["baseline_at"] is not None and job["last_status"] == "watching" and candidate.status == "triggered":
                episode += 1
                identifier = "alert_event_" + hashlib.sha256(f"{claim.alert_id}:{episode}".encode()).hexdigest()[:32]
                payload = {"id": identifier, "recipient_user_id": user.id, "alert_id": current.id,
                           "spot_id": current.spot_id, "type": "surf_alert", "title": "Your surf alert matches",
                           "message": current.status_reason, "created_at": now.isoformat()}
                connection.execute("""INSERT INTO alert_notification_outbox(id,alert_id,recipient_user_id,episode,payload)
                    SELECT %s,%s,%s,%s,%s WHERE (
                        SELECT COUNT(*) FROM alert_notification_outbox WHERE recipient_user_id=%s AND state='pending' AND processed_at IS NULL
                    )<100 ON CONFLICT(alert_id,episode) DO NOTHING""",
                    (identifier, current.id, user.id, episode, self._jsonb(payload), user.id))
            connection.execute("UPDATE planning_alerts SET payload=%s,updated_at=NOW() WHERE id=%s AND user_id=%s",
                               (self._jsonb(current.model_dump(mode="json")), current.id, user.id))
            due = max(current.next_check_at, now + timedelta(minutes=5))
            # Missing provider data is not evidence that conditions stopped
            # matching. It neither rearms a match nor establishes a baseline.
            known_status = current.status if current.status != "waiting" else job["last_status"]
            baseline = now if current.status != "waiting" else None
            connection.execute("""UPDATE alert_evaluation_jobs SET lease_token=NULL,leased_until=NULL,next_due_at=%s,
                baseline_at=COALESCE(baseline_at,%s),last_status=%s,episode=%s WHERE alert_id=%s AND lease_token=%s""",
                (due, baseline, known_status, episode, claim.alert_id, claim.token))
            return True

    @staticmethod
    def _cancel_recipient_outbox(connection, user_id: str) -> None:
        connection.execute("""UPDATE alert_notification_outbox SET state='cancelled'
            WHERE id IN (SELECT id FROM alert_notification_outbox
                WHERE recipient_user_id=%s AND state='pending' ORDER BY created_at LIMIT 100)""", (user_id,))

    def prune_alert_outbox(self, *, limit: int = 100) -> int:
        with self._connect() as connection:
            result = connection.execute("""DELETE FROM alert_notification_outbox WHERE id IN (
                SELECT outbox.id FROM alert_notification_outbox AS outbox
                LEFT JOIN auth_accounts AS accounts ON accounts.user_payload->>'id'=outbox.recipient_user_id
                WHERE outbox.created_at<%s OR accounts.email IS NULL
                   OR COALESCE((accounts.user_payload->>'banned')::boolean,FALSE)
                   OR NOT COALESCE((accounts.user_payload->>'email_verified')::boolean,FALSE)
                ORDER BY outbox.created_at LIMIT %s)""",
                (datetime.now(timezone.utc) - timedelta(days=30), min(max(limit, 1), 100)))
        return result.rowcount

    def get_alert(self, alert_id: str, user_id: str) -> Alert | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT payload FROM planning_alerts
                WHERE id = %s AND user_id = %s
                """,
                (alert_id, user_id),
            ).fetchone()
        if row is None:
            return None
        return Alert.model_validate(_payload_dict(row["payload"]))

    def save_alert(self, alert: Alert) -> None:
        with self._connect() as connection:
            saved = connection.execute(
                """
                INSERT INTO planning_alerts (id, user_id, payload)
                VALUES (%s, %s, %s)
                ON CONFLICT (id) DO UPDATE
                SET user_id = EXCLUDED.user_id,
                    payload = EXCLUDED.payload,
                    updated_at = NOW()
                WHERE planning_alerts.user_id = EXCLUDED.user_id
                RETURNING id
                """,
                (
                    alert.id,
                    alert.user_id,
                    self._jsonb(alert.model_dump(mode="json")),
                ),
            ).fetchone()
            if saved is not None:
                self._sync_alert_job(connection, alert)

    def delete_alert(self, alert_id: str, user_id: str) -> bool:
        with self._connect() as connection:
            result = connection.execute(
                "DELETE FROM planning_alerts WHERE id = %s AND user_id = %s",
                (alert_id, user_id),
            )
        return result.rowcount > 0

    def delete_user_data(self, user_id: str) -> None:
        with self._connect() as connection, connection.transaction():
            # Serialize multi-row account deletion with the same owner lock as
            # alert edits/evaluation; physical DELETE scan order is unspecified.
            connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                               ("tydes-alert-policy:" + user_id,))
            connection.execute(
                "DELETE FROM planning_trips WHERE user_id = %s",
                (user_id,),
            )
            connection.execute(
                "DELETE FROM planning_alerts WHERE user_id = %s",
                (user_id,),
            )

    def _connect(self):
        from app.core.database import database_connection
        return database_connection(self.database_url, autocommit=True)

    def _jsonb(self, value: dict[str, Any]):
        from psycopg.types.json import Jsonb

        return Jsonb(value)

    def _ensure_schema(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS planning_trips (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    payload JSONB NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS planning_trips_user_idx
                ON planning_trips (user_id)
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS planning_alerts (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    payload JSONB NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS planning_alerts_user_idx
                ON planning_alerts (user_id)
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS planning_migrations (
                    migration_key TEXT PRIMARY KEY,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            connection.execute("""CREATE TABLE IF NOT EXISTS alert_evaluation_jobs (
                alert_id TEXT PRIMARY KEY REFERENCES planning_alerts(id) ON DELETE CASCADE,
                user_id TEXT NOT NULL,configuration TEXT NOT NULL,next_due_at TIMESTAMPTZ NOT NULL,
                lease_token TEXT,leased_until TIMESTAMPTZ,baseline_at TIMESTAMPTZ,last_status TEXT,
                episode BIGINT NOT NULL DEFAULT 0)""")
            connection.execute("CREATE INDEX IF NOT EXISTS alert_evaluation_due_idx ON alert_evaluation_jobs(next_due_at,alert_id)")
            connection.execute("""CREATE TABLE IF NOT EXISTS alert_scheduler_bootstrap (
                id INTEGER PRIMARY KEY CHECK(id=1),last_alert_id TEXT NOT NULL DEFAULT '',completed BOOLEAN NOT NULL DEFAULT FALSE)""")
            connection.execute("INSERT INTO alert_scheduler_bootstrap(id) VALUES(1) ON CONFLICT(id) DO NOTHING")
            connection.execute("""CREATE TABLE IF NOT EXISTS alert_notification_outbox (
                id TEXT PRIMARY KEY,alert_id TEXT NOT NULL REFERENCES planning_alerts(id) ON DELETE CASCADE,
                recipient_user_id TEXT NOT NULL,episode BIGINT NOT NULL,payload JSONB NOT NULL,
                state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','delivered','cancelled')),
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),processed_at TIMESTAMPTZ,UNIQUE(alert_id,episode))""")
            connection.execute("ALTER TABLE alert_notification_outbox ADD COLUMN IF NOT EXISTS processed_at TIMESTAMPTZ")
            connection.execute("CREATE INDEX IF NOT EXISTS alert_outbox_recipient_idx ON alert_notification_outbox(recipient_user_id,created_at) WHERE state='pending'")
            connection.execute("CREATE INDEX IF NOT EXISTS alert_outbox_retention_idx ON alert_notification_outbox(created_at)")


def _payload_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    return {}
