"""Bounded, explicitly scoped delivery leases for committed social activity.

The existing in-app notification is the durable source, not a client request.
Only safe identifiers leave this repository; message bodies, previews and actor
names are never used as lock-screen presentation. All eligibility is re-read
immediately before the sender performs provider I/O.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import os
import secrets

from pydantic import ValidationError

from app.core.database import database_connection
from app.core.models import SocialComment, SocialNotification, SocialPost, User
from app.core.push_repository import SESSION_AGE
from app.core.push_rollout import allowed_user_ids, allows_user


ACTIVITIES = frozenset({"follow", "like", "repost", "event", "comment", "reply", "message"})
SOCIAL_EVENT_TTL = timedelta(minutes=30)


def _activation_cutoff() -> datetime | None:
    raw = os.getenv("SOCIAL_PUSH_NOT_BEFORE", "").strip()
    if not raw or len(raw) > 64:
        return None
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return value.astimezone(timezone.utc) if value.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def social_push_enabled() -> bool:
    """Public opt-in needs its own flag and a durable fresh-activity boundary.

    The timestamp is shared deployment configuration, never a process-start
    clock. Restarts must not replay earlier activity or move the boundary.
    """
    allowed = allowed_user_ids()
    if os.getenv("SOCIAL_PUSH_ENABLED", "false").strip().lower() != "true" or allowed == frozenset():
        return False
    cutoff = _activation_cutoff()
    if os.getenv("SOCIAL_PUSH_NOT_BEFORE", "").strip() or allowed is None:
        return cutoff is not None and cutoff <= datetime.now(timezone.utc)
    return True


def _scope() -> list[str] | None:
    if not social_push_enabled():
        return []
    allowed = allowed_user_ids()
    return sorted(allowed) if allowed is not None else None


def _source_floor(now: datetime) -> datetime:
    return max(now - SOCIAL_EVENT_TTL, _activation_cutoff() or now - SOCIAL_EVENT_TTL)


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


class SocialPushRepository:
    def __init__(self, database_url: str):
        self.database_url = database_url
        self._ensure_schema()

    def _connect(self):
        return database_connection(self.database_url, autocommit=False)

    def _ensure_schema(self) -> None:
        with self._connect() as connection:
            from app.core.event_chat_push import ensure_read_schema
            ensure_read_schema(connection)
            connection.execute("""CREATE INDEX IF NOT EXISTS social_notifications_chat_source_idx
                ON social_notifications(recipient_user_id,(payload->>'post_id'),(payload->>'source_message_id'))
                WHERE payload->>'type'='message'""")
            connection.execute("""CREATE TABLE IF NOT EXISTS social_push_deliveries(
                id TEXT PRIMARY KEY,
                notification_id TEXT NOT NULL REFERENCES social_notifications(id) ON DELETE CASCADE,
                source_created_at TIMESTAMPTZ NOT NULL,
                registration_id TEXT NOT NULL REFERENCES push_registrations(id) ON DELETE CASCADE,
                revision BIGINT NOT NULL,
                state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','accepted','cancelled','rejected')),
                attempts INTEGER NOT NULL DEFAULT 0,
                next_due_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),lease_token TEXT,leased_until TIMESTAMPTZ,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                UNIQUE(notification_id,source_created_at,registration_id,revision))""")
            connection.execute("""CREATE INDEX IF NOT EXISTS social_push_deliveries_due_idx
                ON social_push_deliveries(next_due_at) WHERE state='pending'""")

    def materialize(self, *, limit: int = 20) -> int:
        allowed = _scope()
        if allowed == []:
            return 0
        scope = "" if allowed is None else " AND notification.recipient_user_id=ANY(%s)"
        now = datetime.now(timezone.utc)
        from app.core.event_chat_push import materialize as materialize_event_chat
        materialize_event_chat(self, now=now, floor=_source_floor(now), allowed=allowed, limit=limit)
        with self._connect() as connection:
            rows = connection.execute("""SELECT notification.id,notification.created_at,
                    registration.id AS registration_id,registration.revision
                FROM social_notifications AS notification
                JOIN push_registrations AS registration ON registration.user_id=notification.recipient_user_id
                    AND registration.updated_at<=notification.created_at
                JOIN auth_session_tokens AS session ON session.token_hash=registration.session_hash
                    AND session.created_at>%s
                WHERE notification.actor_user_id<>notification.recipient_user_id
                  AND notification.created_at>%s AND notification.created_at<=%s
                  AND notification.payload->>'type'=ANY(%s)
                  AND COALESCE(notification.payload->>'read_at','')=''""" + scope + """
                  AND NOT EXISTS(SELECT 1 FROM social_push_deliveries AS delivery
                    WHERE delivery.notification_id=notification.id
                      AND delivery.source_created_at=notification.created_at
                      AND delivery.registration_id=registration.id AND delivery.revision=registration.revision)
                ORDER BY notification.created_at,notification.id,registration.id LIMIT %s""",
                (now - SESSION_AGE, _source_floor(now), now, sorted(ACTIVITIES),
                 *(() if allowed is None else (allowed,)), min(max(limit, 1), 20))).fetchall()
            for row in rows:
                identity = f"{row['id']}:{_aware(row['created_at']).isoformat()}:{row['registration_id']}:{row['revision']}"
                identifier = "social_delivery_" + hashlib.sha256(identity.encode()).hexdigest()[:32]
                connection.execute("""INSERT INTO social_push_deliveries(
                    id,notification_id,source_created_at,registration_id,revision)
                    VALUES(%s,%s,%s,%s,%s)
                    ON CONFLICT(notification_id,source_created_at,registration_id,revision) DO NOTHING""",
                    (identifier, row["id"], row["created_at"], row["registration_id"], row["revision"]))
            return len(rows)

    def claim(self, *, limit: int = 5) -> list[dict]:
        allowed = _scope()
        if allowed == []:
            return []
        scope = "" if allowed is None else " AND notification.recipient_user_id=ANY(%s)"
        now = datetime.now(timezone.utc)
        with self._connect() as connection:
            rows = connection.execute("""SELECT delivery.id FROM social_push_deliveries AS delivery
                JOIN social_notifications AS notification ON notification.id=delivery.notification_id
                WHERE delivery.state='pending' AND delivery.attempts<3
                  AND delivery.next_due_at<=%s
                  AND (delivery.leased_until IS NULL OR delivery.leased_until<=%s)
                  AND delivery.source_created_at>%s AND delivery.source_created_at<=%s""" + scope + """
                ORDER BY delivery.next_due_at,delivery.id LIMIT %s FOR UPDATE OF delivery SKIP LOCKED""",
                (now, now, _source_floor(now), now,
                 *(() if allowed is None else (allowed,)), min(max(limit, 1), 5))).fetchall()
            result = []
            for row in rows:
                token = secrets.token_hex(16)
                connection.execute("""UPDATE social_push_deliveries
                    SET lease_token=%s,leased_until=%s,attempts=attempts+1 WHERE id=%s""",
                    (token, now + timedelta(seconds=90), row["id"]))
                result.append({"id": row["id"], "lease_token": token})
            return result

    @staticmethod
    def _blocked(connection, first: str, second: str) -> bool:
        if first == second:
            return False
        return bool(connection.execute("""SELECT EXISTS(SELECT 1 FROM social_blocks
            WHERE (user_id=%s AND blocked_user_id=%s) OR (user_id=%s AND blocked_user_id=%s)) AS blocked""",
            (first, second, second, first)).fetchone()["blocked"])

    @staticmethod
    def _follows(connection, first: str, second: str) -> bool:
        return bool(connection.execute("""SELECT EXISTS(SELECT 1 FROM social_follows
            WHERE follower_user_id=%s AND followed_user_id=%s) AS follows""",
            (first, second)).fetchone()["follows"])

    @staticmethod
    def _user(connection, identifier: str) -> User | None:
        row = connection.execute("SELECT user_payload FROM auth_accounts WHERE user_payload->>'id'=%s", (identifier,)).fetchone()
        if row is None:
            return None
        user = User.model_validate(row["user_payload"])
        return user if user.id == identifier and not user.banned and user.email_verified else None

    def _current_activity(self, connection, source: SocialNotification, payload: dict) -> bool:
        actor, recipient = source.actor_user_id, source.recipient_user_id
        if actor == recipient or source.type not in ACTIVITIES or self._blocked(connection, actor, recipient):
            return False
        actor_user = self._user(connection, actor)
        if actor_user is None:
            return False
        payload["_push_actor_handle"] = actor_user.handle
        payload["_push_subject"] = "post"
        if source.type == "message":
            if source.post_id is not None:
                from app.core.event_chat_push import eligible
                return eligible(self, connection, source)
            if os.getenv("SOCIAL_DM_PUSH_ENABLED", "false").lower() != "true":
                return False
            return bool(connection.execute("""SELECT 1 FROM direct_messages m
                JOIN direct_message_participants p ON p.thread_id=m.thread_id AND p.user_id=%s
                JOIN direct_message_participants sender ON sender.thread_id=m.thread_id AND sender.user_id=m.sender_user_id
                WHERE m.id=%s AND m.thread_id=%s AND m.sender_user_id=%s
                  AND p.accepted AND NOT p.declined AND NOT p.muted
                  AND sender.accepted AND NOT sender.declined
                  AND m.sequence>GREATEST(p.read_sequence,p.cleared_sequence)""",
                (recipient,source.source_message_id,source.thread_id,actor)).fetchone())
        if source.type == "follow":
            return source.post_id is None and self._follows(connection, actor, recipient)
        if not source.post_id:
            return False
        row = connection.execute("SELECT payload FROM social_posts WHERE id=%s", (source.post_id,)).fetchone()
        if row is None:
            return False
        post = SocialPost.model_validate(row["payload"])
        payload["_push_subject"] = "event" if post.post_type in {"surf_plan", "looking_for_buddy"} else "post"
        if post.id != source.post_id or self._user(connection, post.user_id) is None:
            return False
        for viewer in {actor, recipient}:
            if self._blocked(connection, viewer, post.user_id):
                return False
            if post.visibility != "public" and post.user_id != viewer and not self._follows(connection, viewer, post.user_id):
                return False
        if source.type in {"like", "repost", "event"}:
            if post.user_id != recipient:
                return False
            if source.type == "event" and post.post_type not in {"surf_plan", "looking_for_buddy"}:
                return False
            table = {"like": "social_post_likes", "repost": "social_reposts", "event": "social_rsvps"}[source.type]
            # Table is selected solely from the fixed server enum above.
            return bool(connection.execute(f"SELECT EXISTS(SELECT 1 FROM {table} WHERE user_id=%s AND post_id=%s) AS active",
                (actor, post.id)).fetchone()["active"])
        comment_id = payload.get("comment_id")
        if not isinstance(comment_id, str) or not comment_id or len(comment_id) > 160:
            return False
        row = connection.execute("SELECT payload FROM social_comments WHERE id=%s", (comment_id,)).fetchone()
        if row is None:
            return False
        comment = SocialComment.model_validate(row["payload"])
        if comment.id != comment_id or comment.post_id != post.id or comment.user_id != actor:
            return False
        if source.type == "comment":
            return post.user_id == recipient
        if not comment.reply_to_comment_id:
            return False
        parent_row = connection.execute("SELECT payload FROM social_comments WHERE id=%s", (comment.reply_to_comment_id,)).fetchone()
        if parent_row is None:
            return False
        parent = SocialComment.model_validate(parent_row["payload"])
        return parent.id == comment.reply_to_comment_id and parent.post_id == post.id and parent.user_id == recipient

    def delivery_snapshot(self, claim: dict) -> dict | None:
        if not social_push_enabled():
            return None
        now = datetime.now(timezone.utc)
        with self._connect() as connection:
            row = connection.execute("""SELECT delivery.source_created_at,delivery.revision AS delivery_revision,
                    notification.id AS notification_id,notification.created_at AS source_now_created_at,
                    notification.recipient_user_id,notification.actor_user_id,notification.payload AS source_payload,
                    registration.*,session.created_at AS session_created_at,account.user_payload
                FROM social_push_deliveries AS delivery
                JOIN social_notifications AS notification ON notification.id=delivery.notification_id
                JOIN push_registrations AS registration ON registration.id=delivery.registration_id
                JOIN auth_session_tokens AS session ON session.token_hash=registration.session_hash
                JOIN auth_accounts AS account ON account.email=session.email
                WHERE delivery.id=%s AND delivery.lease_token=%s AND delivery.state='pending'
                  AND delivery.leased_until>%s""", (claim["id"], claim["lease_token"], now)).fetchone()
            if row is None:
                return None
            created = _aware(row["source_created_at"])
            if (created != _aware(row["source_now_created_at"]) or created <= _source_floor(now) or created > now
                    or _aware(row["session_created_at"]) < now - SESSION_AGE
                    or _aware(row["updated_at"]) > created or row["revision"] != row["delivery_revision"]
                    or row["user_id"] != row["recipient_user_id"] or not allows_user(row["user_id"])):
                return None
            payload = row["source_payload"]
            # A non-null marker is already read regardless of its formatting.
            # In particular PostgreSQL's NOW()::text need not use Pydantic's
            # datetime format. Never turn malformed/read source data into a
            # retryable error, or allow it to reach provider work.
            if not isinstance(payload, dict) or payload.get("read_at") is not None:
                return None
            try:
                user = User.model_validate(row["user_payload"])
                source = SocialNotification.model_validate(payload)
            except ValidationError:
                return None
            if (user.id != row["user_id"] or user.banned or not user.email_verified
                    or source.id != row["notification_id"] or source.recipient_user_id != user.id
                    or source.actor_user_id != row["actor_user_id"] or source.read_at is not None
                    or _aware(source.created_at) != created):
                return None
            try:
                if not self._current_activity(connection, source, payload):
                    return None
            except ValidationError:
                # Current actor/post/comment records are also authoritative;
                # malformed records must suppress, not retry, the activity.
                return None
        if not social_push_enabled() or not allows_user(user.id) or created <= _source_floor(datetime.now(timezone.utc)):
            return None
        event_identity = f"{source.id}:{created.isoformat()}"
        return {"registration_id": row["id"], "revision": row["revision"], "platform": row["platform"],
                "installation_id": row["installation_id"], "generation": row["generation"],
                "secret_payload": row["secret_payload"],
                "event": {"id": "social_event_" + hashlib.sha256(event_identity.encode()).hexdigest()[:32],
                          "recipient_user_id": user.id, "activity": source.type,
                          "actor_handle": payload.get("_push_actor_handle", ""),
                          "subject": payload.get("_push_subject", "post")},
                "ttl": max(1, int((created + SOCIAL_EVENT_TTL - now).total_seconds()))}

    def finish(self, claim: dict, result, snapshot: dict | None) -> None:
        state = ("cancelled" if snapshot is None else "accepted" if result.status == "accepted" else
                 "pending" if result.status in {"retry", "unavailable"} else "rejected")
        retry = max(60, min(result.retry_seconds if result else 900, 1800))
        with self._connect() as connection:
            row = connection.execute("""UPDATE social_push_deliveries SET
                    state=CASE WHEN attempts>=3 AND %s='pending' THEN 'rejected' ELSE %s END,
                    lease_token=NULL,leased_until=NULL,next_due_at=%s
                WHERE id=%s AND lease_token=%s AND state='pending' RETURNING registration_id,revision""",
                (state, state, datetime.now(timezone.utc) + timedelta(seconds=retry), claim["id"], claim["lease_token"])).fetchone()
            if row and snapshot and result.status == "gone":
                connection.execute("DELETE FROM push_registrations WHERE id=%s AND revision=%s", (row["registration_id"], row["revision"]))

    def release_unsent(self, claim: dict, *, retry_seconds: int = 60) -> None:
        with self._connect() as connection:
            connection.execute("""UPDATE social_push_deliveries SET lease_token=NULL,leased_until=NULL,
                    attempts=GREATEST(0,attempts-1),next_due_at=%s
                WHERE id=%s AND lease_token=%s AND state='pending'""",
                (datetime.now(timezone.utc) + timedelta(seconds=min(max(retry_seconds, 60), 1800)), claim["id"], claim["lease_token"]))

    def prune(self) -> None:
        with self._connect() as connection:
            connection.execute("""DELETE FROM social_push_deliveries WHERE id IN(
                SELECT id FROM social_push_deliveries WHERE created_at<%s ORDER BY created_at LIMIT 100)""",
                (datetime.now(timezone.utc) - timedelta(days=2),))
