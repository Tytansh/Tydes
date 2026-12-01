"""Account/session-bound registrations and bounded durable push delivery leases."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import secrets

from app.core.database import database_connection
from app.core.models import Alert, User
from app.core import alert_policy
from app.core.alert_scheduler import alert_configuration
from app.core.push_rollout import allowed_user_ids, allows_canary_user, allows_user

SESSION_AGE = timedelta(days=180)
EVENT_TTL = timedelta(minutes=30)


class PushRepository:
    def __init__(self, database_url: str):
        self.database_url = database_url
        self._ensure_schema()

    def _connect(self):
        return database_connection(self.database_url, autocommit=False)

    @staticmethod
    def _jsonb(value):
        from psycopg.types.json import Jsonb
        return Jsonb(value)

    def _ensure_schema(self):
        with self._connect() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS push_registrations(
                id TEXT PRIMARY KEY,user_id TEXT NOT NULL,
                session_hash TEXT NOT NULL REFERENCES auth_session_tokens(token_hash) ON DELETE CASCADE,
                platform TEXT NOT NULL CHECK(platform IN ('web','apns')),
                fingerprint TEXT NOT NULL,installation_id TEXT NOT NULL,generation TEXT NOT NULL,
                secret_payload JSONB NOT NULL,revision BIGINT NOT NULL DEFAULT 1,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                UNIQUE(platform,fingerprint),UNIQUE(user_id,platform,installation_id))""")
            c.execute("CREATE INDEX IF NOT EXISTS push_registrations_user_idx ON push_registrations(user_id)")
            c.execute("""CREATE TABLE IF NOT EXISTS push_deliveries(
                id TEXT PRIMARY KEY,event_id TEXT NOT NULL REFERENCES alert_notification_outbox(id) ON DELETE CASCADE,
                registration_id TEXT NOT NULL REFERENCES push_registrations(id) ON DELETE CASCADE,
                revision BIGINT NOT NULL,configuration TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','accepted','cancelled','rejected')),
                attempts INTEGER NOT NULL DEFAULT 0,next_due_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                lease_token TEXT,leased_until TIMESTAMPTZ,created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                UNIQUE(event_id,registration_id,revision))""")
            c.execute("CREATE INDEX IF NOT EXISTS push_deliveries_due_idx ON push_deliveries(next_due_at) WHERE state='pending'")
            c.execute("""CREATE TABLE IF NOT EXISTS push_test_attempts(
                registration_id TEXT NOT NULL REFERENCES push_registrations(id) ON DELETE CASCADE,
                revision BIGINT NOT NULL,event_id TEXT NOT NULL UNIQUE,
                state TEXT NOT NULL DEFAULT 'claimed' CHECK(state IN ('claimed','accepted','rejected','unknown','cancelled')),
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),completed_at TIMESTAMPTZ,
                PRIMARY KEY(registration_id,revision))""")

    def register(self, *, user_id: str, session_hash: str, platform: str, fingerprint: str,
                 installation_id: str, generation: str, payload: dict) -> str:
        now = datetime.now(timezone.utc)
        with self._connect() as c:
            # A valid request snapshot alone is not enough after logout/reset.
            account = c.execute("""SELECT accounts.user_payload FROM auth_session_tokens AS session
                JOIN auth_accounts AS accounts ON accounts.email=session.email
                WHERE session.token_hash=%s AND session.created_at>%s
                AND accounts.user_payload->>'id'=%s FOR SHARE OF accounts,session""",
                (session_hash, now - SESSION_AGE, user_id)).fetchone()
            if account is None:
                raise PermissionError("Sign in required")
            user = User.model_validate(account["user_payload"])
            if user.banned or not user.email_verified or not allows_user(user.id):
                raise PermissionError("Verified account required")
            c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("tydes-push-user:" + user_id,))
            c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("tydes-push-device:" + platform + fingerprint,))
            existing = c.execute("SELECT * FROM push_registrations WHERE platform=%s AND fingerprint=%s FOR UPDATE", (platform, fingerprint)).fetchone()
            if existing and existing["user_id"] != user_id:
                valid = c.execute("SELECT 1 FROM auth_session_tokens WHERE token_hash=%s AND created_at>%s",
                                  (existing["session_hash"], now - SESSION_AGE)).fetchone()
                if valid:
                    raise ValueError("This device is registered to another signed-in account. Sign out there first.")
                c.execute("DELETE FROM push_registrations WHERE id=%s", (existing["id"],))
                existing = None
            # Replacing an endpoint for the SAME installation/account invalidates
            # its old jobs atomically. Never accepts body user IDs or row IDs.
            c.execute("""DELETE FROM push_registrations WHERE user_id=%s AND platform=%s
                AND installation_id=%s AND fingerprint<>%s""", (user_id, platform, installation_id, fingerprint))
            count = c.execute("SELECT COUNT(*) AS count FROM push_registrations WHERE user_id=%s", (user_id,)).fetchone()["count"]
            if not existing and count >= 5:
                raise ValueError("You can enable notifications on up to five devices.")
            if existing:
                unchanged = (existing["session_hash"] == session_hash and existing["generation"] == generation
                             and existing["secret_payload"] == payload and existing["installation_id"] == installation_id)
                c.execute("""UPDATE push_registrations SET session_hash=%s,generation=%s,installation_id=%s,
                    secret_payload=%s,revision=revision+%s,updated_at=CASE WHEN %s THEN updated_at ELSE NOW() END WHERE id=%s""",
                    (session_hash, generation, installation_id, self._jsonb(payload), 0 if unchanged else 1, unchanged, existing["id"]))
                return existing["id"]
            identifier = "push_" + secrets.token_hex(16)
            c.execute("""INSERT INTO push_registrations(id,user_id,session_hash,platform,fingerprint,installation_id,generation,secret_payload)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""", (identifier, user_id, session_hash, platform, fingerprint, installation_id, generation, self._jsonb(payload)))
            return identifier

    def revoke(self, identifier: str, user_id: str, session_hash: str) -> None:
        with self._connect() as c:
            row = c.execute("SELECT session_hash FROM push_registrations WHERE id=%s AND user_id=%s FOR UPDATE", (identifier, user_id)).fetchone()
            if row and row["session_hash"] != session_hash:
                raise ValueError("This registration changed. Refresh notification settings and try again.")
            c.execute("DELETE FROM push_registrations WHERE id=%s AND user_id=%s AND session_hash=%s", (identifier, user_id, session_hash))

    def claim_test(self, *, registration_id: str, user_id: str, session_hash: str) -> dict | None:
        """Consume the one test for this exact live web registration revision.

        Claims are intentionally never refunded, including after an ambiguous
        provider result, process restart or a denied send budget. No auth token,
        capability endpoint or fabricated surf event enters this table.
        """
        if not allows_canary_user(user_id):
            return None
        now = datetime.now(timezone.utc)
        with self._connect() as c:
            # Match registration/logout lock ordering: account/session first,
            # then the device row. Never hold a device lock while waiting for
            # an account deletion that is cascading into that same device.
            account = c.execute("""SELECT accounts.user_payload FROM auth_session_tokens AS session
                JOIN auth_accounts AS accounts ON accounts.email=session.email
                WHERE session.token_hash=%s AND session.created_at>%s AND accounts.user_payload->>'id'=%s
                FOR SHARE OF accounts,session""", (session_hash, now - SESSION_AGE, user_id)).fetchone()
            if account is None:
                return None
            user = User.model_validate(account["user_payload"])
            if user.id != user_id or user.banned or not user.email_verified or not allows_canary_user(user.id):
                return None
            row = c.execute("""SELECT revision FROM push_registrations
                WHERE id=%s AND user_id=%s AND session_hash=%s AND platform='web' FOR UPDATE""",
                (registration_id, user_id, session_hash)).fetchone()
            if row is None:
                return None
            event_id = "push_test_" + hashlib.sha256(f"{registration_id}:{row['revision']}".encode()).hexdigest()[:32]
            saved = c.execute("""INSERT INTO push_test_attempts(registration_id,revision,event_id)
                VALUES(%s,%s,%s) ON CONFLICT(registration_id,revision) DO NOTHING RETURNING event_id""",
                (registration_id, row["revision"], event_id)).fetchone()
            if saved is None:
                return None
            return {"registration_id": registration_id, "revision": row["revision"], "event_id": event_id}

    def test_snapshot(self, claim: dict, *, user_id: str, session_hash: str) -> dict | None:
        """Recheck an unexpired test claim against its current owner/session."""
        if not allows_canary_user(user_id):
            return None
        now = datetime.now(timezone.utc)
        with self._connect() as c:
            row = c.execute("""SELECT registrations.*,accounts.user_payload,attempt.event_id,
                    attempt.created_at AS test_created_at
                FROM push_test_attempts AS attempt
                JOIN push_registrations AS registrations ON registrations.id=attempt.registration_id
                  AND registrations.revision=attempt.revision
                JOIN auth_session_tokens AS session ON session.token_hash=registrations.session_hash
                JOIN auth_accounts AS accounts ON accounts.email=session.email
                WHERE attempt.registration_id=%s AND attempt.revision=%s AND attempt.event_id=%s AND attempt.state='claimed'
                  AND registrations.user_id=%s AND registrations.session_hash=%s AND registrations.platform='web'
                  AND session.created_at>%s AND attempt.created_at>%s AND attempt.created_at<=%s
                  AND accounts.user_payload->>'id'=registrations.user_id""",
                (claim["registration_id"], claim["revision"], claim["event_id"], user_id, session_hash,
                 now - SESSION_AGE, now - timedelta(seconds=120), now)).fetchone()
        if row is None:
            return None
        user = User.model_validate(row["user_payload"])
        if user.id != user_id or user.banned or not user.email_verified or not allows_canary_user(user.id):
            return None
        return {"registration_id": row["id"], "revision": row["revision"], "platform": "web",
                "installation_id": row["installation_id"], "generation": row["generation"], "secret_payload": row["secret_payload"],
                "event": {"id": row["event_id"], "recipient_user_id": user.id}}

    def finish_test(self, claim: dict, status: str) -> None:
        if status not in {"accepted", "rejected", "unknown", "cancelled"}:
            raise ValueError("Invalid test outcome")
        with self._connect() as c:
            c.execute("""UPDATE push_test_attempts SET state=%s,completed_at=NOW()
                WHERE registration_id=%s AND revision=%s AND event_id=%s AND state='claimed'""",
                (status, claim["registration_id"], claim["revision"], claim["event_id"]))

    def materialize(self, *, limit: int = 20) -> int:
        """Bounded outbox scan, not a whole-account or whole-device sweep."""
        allowed = allowed_user_ids()
        if allowed == frozenset():
            return 0
        scope = "" if allowed is None else " AND event.recipient_user_id=ANY(%s)"
        now = datetime.now(timezone.utc)
        with self._connect() as c:
            rows = c.execute("""SELECT event.id,event.alert_id,event.recipient_user_id,jobs.configuration,
                    registrations.id AS registration_id,registrations.revision
                FROM alert_notification_outbox AS event
                JOIN alert_evaluation_jobs AS jobs ON jobs.alert_id=event.alert_id AND jobs.episode=event.episode
                JOIN push_registrations AS registrations ON registrations.user_id=event.recipient_user_id
                  AND registrations.updated_at<=event.created_at
                JOIN auth_session_tokens AS session ON session.token_hash=registrations.session_hash AND session.created_at>%s
                WHERE event.state='pending' AND event.processed_at IS NULL AND event.created_at>%s""" + scope + """ AND NOT EXISTS(
                    SELECT 1 FROM push_deliveries AS delivery WHERE delivery.event_id=event.id
                        AND delivery.registration_id=registrations.id AND delivery.revision=registrations.revision)
                ORDER BY event.created_at,event.id,registrations.id LIMIT %s""",
                (now - SESSION_AGE, now - EVENT_TTL,
                 *(() if allowed is None else (sorted(allowed),)), min(max(limit, 1), 20))).fetchall()
            for row in rows:
                identifier = "delivery_" + hashlib.sha256(f"{row['id']}:{row['registration_id']}:{row['revision']}".encode()).hexdigest()[:32]
                c.execute("""INSERT INTO push_deliveries(id,event_id,registration_id,revision,configuration)
                    VALUES(%s,%s,%s,%s,%s) ON CONFLICT(event_id,registration_id,revision) DO NOTHING""",
                    (identifier, row["id"], row["registration_id"], row["revision"], row["configuration"]))
            return len(rows)

    def claim(self, *, limit: int = 5) -> list[dict]:
        allowed = allowed_user_ids()
        if allowed == frozenset():
            return []
        scope = "" if allowed is None else " AND event.recipient_user_id=ANY(%s)"
        now = datetime.now(timezone.utc)
        with self._connect() as c:
            rows = c.execute("""SELECT delivery.id FROM push_deliveries AS delivery
                JOIN alert_notification_outbox AS event ON event.id=delivery.event_id
                WHERE delivery.state='pending' AND delivery.attempts<3
                AND delivery.next_due_at<=%s AND (delivery.leased_until IS NULL OR delivery.leased_until<=%s)""" + scope + """
                ORDER BY delivery.next_due_at,delivery.id LIMIT %s FOR UPDATE OF delivery SKIP LOCKED""",
                (now, now, *(() if allowed is None else (sorted(allowed),)), min(max(limit, 1), 5))).fetchall()
            result = []
            for row in rows:
                token = secrets.token_hex(16)
                c.execute("UPDATE push_deliveries SET lease_token=%s,leased_until=%s,attempts=attempts+1 WHERE id=%s",
                          (token, now + timedelta(seconds=90), row["id"]))
                result.append({"id": row["id"], "lease_token": token})
            return result

    def delivery_snapshot(self, claim: dict, *, spot_ids: set[str], email_override) -> dict | None:
        """Fresh eligibility and session ownership immediately before provider I/O.

        This connection is released before network I/O. Concurrent revocation can
        still race an already in-flight send; clients also check account binding.
        """
        now = datetime.now(timezone.utc)
        with self._connect() as c:
            row = c.execute("""SELECT delivery.id AS delivery_id,delivery.configuration,delivery.revision AS delivery_revision,
                    event.id AS event_id,event.alert_id,event.recipient_user_id,event.episode,event.created_at AS event_created_at,
                    event.state AS event_state,event.payload AS event_payload,
                    registrations.*,session.created_at AS session_created_at,accounts.user_payload,
                    alerts.payload AS alert_payload,jobs.configuration AS current_configuration,jobs.episode AS current_episode
                FROM push_deliveries AS delivery
                JOIN alert_notification_outbox AS event ON event.id=delivery.event_id
                JOIN push_registrations AS registrations ON registrations.id=delivery.registration_id
                JOIN auth_session_tokens AS session ON session.token_hash=registrations.session_hash
                JOIN auth_accounts AS accounts ON accounts.email=session.email
                JOIN planning_alerts AS alerts ON alerts.id=event.alert_id AND alerts.user_id=event.recipient_user_id
                JOIN alert_evaluation_jobs AS jobs ON jobs.alert_id=event.alert_id
                WHERE delivery.id=%s AND delivery.lease_token=%s AND delivery.leased_until>%s
                  AND delivery.state='pending' AND event.processed_at IS NULL""", (claim["id"], claim["lease_token"], now)).fetchone()
        if row is None or row["event_state"] != "pending" or row["event_created_at"] < now - EVENT_TTL or row["session_created_at"] < now - SESSION_AGE:
            return None
        if row["user_id"] != row["recipient_user_id"] or row["revision"] != row["delivery_revision"] or row["configuration"] != row["current_configuration"] or row["episode"] != row["current_episode"]:
            return None
        user = User.model_validate(row["user_payload"])
        if user.id != row["user_id"] or user.banned or not user.email_verified or not allows_user(user.id):
            return None
        if user.subscription_active is not None:
            user.premium = bool(user.admin_premium or email_override(user.email) or (user.subscription_active and (user.subscription_expires_at is None or user.subscription_expires_at > now)))
        # Reconcile the full owner's (bounded by policy) set so premium loss and
        # free-spot switches can't leave an old eligible snapshot active.
        with self._connect() as c:
            alerts = [Alert.model_validate(item["payload"]) for item in c.execute(
                "SELECT payload FROM planning_alerts WHERE user_id=%s ORDER BY created_at,id", (user.id,)).fetchall()]
        alert_policy.reconcile(alerts, user, spot_ids)
        alert = next((item for item in alerts if item.id == row["alert_id"]), None)
        if (not allows_user(user.id) or alert is None or not alert.enabled or alert.status != "triggered" or alert_configuration(alert) != row["configuration"]
                or alert.last_evaluated_at is None or alert.last_evaluated_at < now - EVENT_TTL):
            return None
        payload = row["event_payload"]
        if not isinstance(payload, dict) or payload.get("type") != "surf_alert" or payload.get("id") != row["event_id"] or payload.get("recipient_user_id") != user.id or payload.get("alert_id") != alert.id:
            return None
        return {"registration_id": row["id"], "revision": row["revision"], "platform": row["platform"],
                "installation_id": row["installation_id"], "generation": row["generation"], "secret_payload": row["secret_payload"],
                "event": {"id": payload["id"], "recipient_user_id": user.id, "alert_id": alert.id, "spot_id": alert.spot_id},
                "ttl": max(1, int((row["event_created_at"] + EVENT_TTL - now).total_seconds()))}

    def finish(self, claim: dict, result, snapshot: dict | None) -> None:
        state = "cancelled" if snapshot is None else ("accepted" if result.status == "accepted" else "pending" if result.status in {"retry", "unavailable"} else "rejected")
        with self._connect() as c:
            row = c.execute("""UPDATE push_deliveries SET state=CASE WHEN attempts>=3 AND %s='pending' THEN 'rejected' ELSE %s END,
                lease_token=NULL,leased_until=NULL,next_due_at=%s WHERE id=%s AND lease_token=%s RETURNING registration_id,revision""",
                (state, state, datetime.now(timezone.utc) + timedelta(seconds=max(60, min(result.retry_seconds if result else 900, 1800))),
                 claim["id"], claim["lease_token"])).fetchone()
            if row and snapshot and result.status == "gone":
                # Late 410 must not remove a newer re-enrolment/generation.
                c.execute("DELETE FROM push_registrations WHERE id=%s AND revision=%s", (row["registration_id"], row["revision"]))

    def release_unsent(self, claim: dict, *, retry_seconds: int = 60) -> None:
        """Refund a claim attempt ONLY when no provider I/O was attempted."""
        with self._connect() as c:
            c.execute("""UPDATE push_deliveries SET lease_token=NULL,leased_until=NULL,
                attempts=GREATEST(0,attempts-1),next_due_at=%s
                WHERE id=%s AND lease_token=%s AND state='pending'""",
                (datetime.now(timezone.utc) + timedelta(seconds=min(max(retry_seconds, 60), 1800)), claim["id"], claim["lease_token"]))

    def prune(self) -> None:
        with self._connect() as c:
            # Retire only fully processed episodes (not merely first-device
            # acceptance). Missing batch-limited jobs remain discoverable.
            # processed_at does NOT claim that a notification reached a device.
            c.execute("""UPDATE alert_notification_outbox SET processed_at=NOW() WHERE id IN(
                SELECT event.id FROM alert_notification_outbox AS event
                WHERE event.state='pending' AND event.processed_at IS NULL AND (
                    event.created_at<%s OR NOT EXISTS(
                        SELECT 1 FROM push_registrations AS registrations
                        JOIN auth_session_tokens AS session ON session.token_hash=registrations.session_hash AND session.created_at>%s
                        LEFT JOIN push_deliveries AS delivery ON delivery.event_id=event.id
                            AND delivery.registration_id=registrations.id AND delivery.revision=registrations.revision
                        WHERE registrations.user_id=event.recipient_user_id AND registrations.updated_at<=event.created_at
                            AND (delivery.id IS NULL OR delivery.state='pending')
                    )
                ) ORDER BY event.created_at LIMIT 100)""", (datetime.now(timezone.utc) - EVENT_TTL, datetime.now(timezone.utc) - SESSION_AGE))
            c.execute("""DELETE FROM push_deliveries WHERE id IN(SELECT id FROM push_deliveries
                WHERE created_at<%s ORDER BY created_at LIMIT 100)""", (datetime.now(timezone.utc) - timedelta(days=2),))
            # Keep the current revision's one-shot marker for the entire
            # registration lifetime. Only superseded revisions can be pruned.
            c.execute("""DELETE FROM push_test_attempts WHERE (registration_id,revision) IN(
                SELECT attempt.registration_id,attempt.revision FROM push_test_attempts AS attempt
                JOIN push_registrations AS registrations ON registrations.id=attempt.registration_id
                WHERE attempt.revision<>registrations.revision AND attempt.created_at<%s
                ORDER BY attempt.created_at LIMIT 100)""", (datetime.now(timezone.utc) - timedelta(days=2),))
            c.execute("""DELETE FROM push_registrations WHERE id IN(SELECT registrations.id FROM push_registrations AS registrations
                JOIN auth_session_tokens AS session ON session.token_hash=registrations.session_hash
                WHERE session.created_at<%s ORDER BY registrations.created_at LIMIT 100)""", (datetime.now(timezone.utc) - SESSION_AGE,))
