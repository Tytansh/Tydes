"""Bounded event-chat activity, default off; never include private message content."""
from datetime import datetime, timezone
import hashlib
import os

from app.core.models import SocialNotification, SocialPost


def cutoff() -> datetime | None:
    if os.getenv("SOCIAL_EVENT_CHAT_PUSH_ENABLED", "false").strip().lower() != "true":
        return None
    raw = os.getenv("SOCIAL_EVENT_CHAT_PUSH_NOT_BEFORE", "").strip()
    if not raw or len(raw) > 64:
        return None
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if value.tzinfo is None or value > datetime.now(timezone.utc):
            return None
        return value.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def ensure_read_schema(connection) -> None:
    connection.execute("""CREATE TABLE IF NOT EXISTS social_event_chat_reads (
        user_id TEXT NOT NULL, post_id TEXT NOT NULL,
        message_created_at TIMESTAMPTZ NOT NULL, message_id TEXT NOT NULL,
        PRIMARY KEY(user_id,post_id))""")


def mark_read(connection, user_id: str, post_id: str, message_id: str) -> bool:
    connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",
        (f"event-chat-read:{user_id}:{post_id}",))
    message = connection.execute("""SELECT created_at FROM social_event_messages
        WHERE id=%s AND post_id=%s""", (message_id, post_id)).fetchone()
    if message is None:
        return False
    connection.execute("""INSERT INTO social_event_chat_reads
        (user_id,post_id,message_created_at,message_id) VALUES(%s,%s,%s,%s)
        ON CONFLICT(user_id,post_id) DO UPDATE SET
          message_created_at=EXCLUDED.message_created_at,message_id=EXCLUDED.message_id
        WHERE (EXCLUDED.message_created_at,EXCLUDED.message_id)>
          (social_event_chat_reads.message_created_at,social_event_chat_reads.message_id)""",
        (user_id, post_id, message["created_at"], message_id))
    connection.execute("""UPDATE social_notifications n SET
        payload=jsonb_set(n.payload,'{read_at}',to_jsonb(NOW()::text)),updated_at=NOW()
        FROM social_event_messages m
        WHERE n.recipient_user_id=%s AND n.payload->>'type'='message'
          AND n.payload->>'post_id'=%s AND n.payload->>'source_message_id'=m.id
          AND m.post_id=%s AND (m.created_at,m.id)<=(%s,%s)
          AND COALESCE(n.payload->>'read_at','')=''""",
        (user_id, post_id, post_id, message["created_at"], message_id))
    return True


def materialize(repository, *, now: datetime, floor: datetime, allowed, limit: int) -> int:
    start = cutoff()
    if start is None:
        return 0
    floor = max(start, floor)
    scope = "" if allowed is None else " AND member.user_id=ANY(%s)"
    with repository._connect() as c:
        rows = c.execute("""SELECT DISTINCT m.id,m.post_id,m.user_id,m.created_at,
                member.user_id AS recipient
            FROM social_event_messages m JOIN social_posts p ON p.id=m.post_id
            JOIN LATERAL (
                SELECT r.user_id FROM social_rsvps r
                  WHERE r.post_id=m.post_id AND r.created_at<=m.created_at
                UNION SELECT p.user_id
            ) member ON member.user_id<>m.user_id
            LEFT JOIN social_event_chat_preferences pref
              ON pref.post_id=m.post_id AND pref.user_id=member.user_id
            LEFT JOIN social_event_chat_reads marker
              ON marker.post_id=m.post_id AND marker.user_id=member.user_id
            WHERE m.created_at>%s AND m.created_at<=%s
              AND p.payload->>'post_type' IN ('surf_plan','looking_for_buddy')
              AND NOT COALESCE(pref.muted,FALSE) AND NOT COALESCE(pref.left_chat,FALSE)
              AND (pref.updated_at IS NULL OR pref.updated_at<=m.created_at)
              AND (marker.message_id IS NULL OR
                  (m.created_at,m.id)>(marker.message_created_at,marker.message_id))
              AND EXISTS(SELECT 1 FROM auth_accounts a WHERE a.user_payload->>'id'=m.user_id
                  AND a.user_payload->>'email_verified'='true'
                  AND COALESCE(a.user_payload->>'banned','false')='false')
              AND EXISTS(SELECT 1 FROM auth_accounts a WHERE a.user_payload->>'id'=member.user_id
                  AND a.user_payload->>'email_verified'='true'
                  AND COALESCE(a.user_payload->>'banned','false')='false')
              AND NOT EXISTS(SELECT 1 FROM social_blocks b WHERE
                  (b.user_id=member.user_id AND b.blocked_user_id IN (m.user_id,p.user_id)) OR
                  (b.blocked_user_id=member.user_id AND b.user_id IN (m.user_id,p.user_id)))
              AND (p.payload->>'visibility'='public' OR member.user_id=p.user_id OR
                  EXISTS(SELECT 1 FROM social_follows f WHERE
                      f.follower_user_id=member.user_id AND f.followed_user_id=p.user_id))
              AND EXISTS(SELECT 1 FROM push_registrations reg
                  WHERE reg.user_id=member.user_id AND reg.updated_at<=m.created_at)
              AND NOT EXISTS(SELECT 1 FROM social_notifications n
                  WHERE n.recipient_user_id=member.user_id AND n.payload->>'type'='message'
                    AND n.payload->>'post_id'=m.post_id AND n.payload->>'source_message_id'=m.id)
              """ + scope + """
            ORDER BY m.created_at,m.id,recipient LIMIT %s""",
            (floor, now, *(() if allowed is None else (allowed,)), min(max(limit, 1), 20))).fetchall()
        # Keep lock acquisition ordered even when a batch spans several rooms.
        for recipient, post_id in sorted({(row["recipient"], row["post_id"]) for row in rows}):
            c.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",
                (f"event-chat-read:{recipient}:{post_id}",))
        for row in rows:
            marker = c.execute("""SELECT message_created_at,message_id FROM social_event_chat_reads
                WHERE user_id=%s AND post_id=%s""", (row["recipient"], row["post_id"])).fetchone()
            if marker and (row["created_at"], row["id"]) <= (marker["message_created_at"], marker["message_id"]):
                continue
            actor = repository._user(c, row["user_id"])
            # Delivery rechecks authoritative eligibility again. Never copy a
            # private preview, attachment URL, event name or message body.
            notice = SocialNotification(
                id="notif_event_chat_" + hashlib.sha256(
                    f"{row['id']}:{row['recipient']}".encode()).hexdigest()[:32],
                recipient_user_id=row["recipient"], actor_user_id=row["user_id"],
                actor_name=actor.display_name if actor else "Surfer",
                actor_handle=actor.handle if actor else None, type="message",
                message="sent a message in an event chat", post_id=row["post_id"],
                source_message_id=row["id"], created_at=row["created_at"],
            )
            from psycopg.types.json import Jsonb
            c.execute("""INSERT INTO social_notifications
                (id,recipient_user_id,actor_user_id,payload,created_at)
                VALUES(%s,%s,%s,%s,%s) ON CONFLICT(id) DO NOTHING""",
                (notice.id, notice.recipient_user_id, notice.actor_user_id,
                 Jsonb(notice.model_dump(mode="json")), notice.created_at))
    return len(rows)


def eligible(repository, c, source: SocialNotification) -> bool:
    start = cutoff()
    if start is None or source.created_at <= start or not source.post_id or source.thread_id is not None:
        return False
    row = c.execute("SELECT payload FROM social_posts WHERE id=%s", (source.post_id,)).fetchone()
    if row is None:
        return False
    post = SocialPost.model_validate(row["payload"])
    if (post.id != source.post_id or post.post_type not in {"surf_plan", "looking_for_buddy"}
            or repository._user(c, post.user_id) is None):
        return False
    message = c.execute("""SELECT created_at FROM social_event_messages
        WHERE id=%s AND post_id=%s AND user_id=%s""",
        (source.source_message_id, post.id, source.actor_user_id)).fetchone()
    if message is None or message["created_at"] != source.created_at:
        return False
    for viewer in (source.actor_user_id, source.recipient_user_id):
        if repository._blocked(c, viewer, post.user_id):
            return False
        if post.visibility != "public" and viewer != post.user_id and not repository._follows(c, viewer, post.user_id):
            return False
        if viewer != post.user_id and not c.execute("""SELECT 1 FROM social_rsvps
            WHERE user_id=%s AND post_id=%s AND created_at<=%s""",
            (viewer, post.id, source.created_at)).fetchone():
            return False
        pref = c.execute("""SELECT muted,left_chat,updated_at FROM social_event_chat_preferences
            WHERE user_id=%s AND post_id=%s""", (viewer, post.id)).fetchone()
        if pref and (pref["left_chat"] or (viewer == source.recipient_user_id and
                (pref["muted"] or pref["updated_at"] > source.created_at))):
            return False
    read = c.execute("""SELECT message_created_at,message_id FROM social_event_chat_reads
        WHERE user_id=%s AND post_id=%s""", (source.recipient_user_id, post.id)).fetchone()
    return read is None or (source.created_at, source.source_message_id) > (read["message_created_at"], read["message_id"])
