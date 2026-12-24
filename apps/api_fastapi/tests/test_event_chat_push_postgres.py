"""Disposable PostgreSQL only. Synthetic accounts; no real pushes/providers."""
from datetime import datetime, timedelta, timezone

import pytest

from app.core.event_chat_push import cutoff, mark_read
from app.core.models import SocialPost
from test_social_push_repository_postgres import pg_social_push, execute, one  # noqa: F401


@pytest.fixture
def event_push(pg_social_push, monkeypatch):
    env = pg_social_push
    monkeypatch.setenv("SOCIAL_EVENT_CHAT_PUSH_ENABLED", "true")
    monkeypatch.setenv("SOCIAL_EVENT_CHAT_PUSH_NOT_BEFORE", (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat())
    with env.connect() as c:
        c.execute("ALTER TABLE social_rsvps ADD COLUMN created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()")
        c.execute("""CREATE TABLE social_event_messages(id TEXT PRIMARY KEY,post_id TEXT,
            user_id TEXT,payload JSONB,created_at TIMESTAMPTZ)""")
        c.execute("""CREATE TABLE social_event_chat_preferences(user_id TEXT,post_id TEXT,
            muted BOOLEAN DEFAULT FALSE,left_chat BOOLEAN DEFAULT FALSE,
            updated_at TIMESTAMPTZ DEFAULT NOW(),PRIMARY KEY(user_id,post_id))""")
        post = SocialPost(id="event", user_id=env.author.id, author_name="Host",
            body="PRIVATE EVENT NAME", post_type="surf_plan", visibility="public",
            created_at=datetime.now(timezone.utc) - timedelta(days=1))
        c.execute("INSERT INTO social_posts VALUES(%s,%s,%s)", (post.id, post.user_id, env.jsonb(post.model_dump(mode="json"))))
        for member in (env.owner, env.actor):
            c.execute("INSERT INTO social_rsvps VALUES(%s,%s,%s)",
                (member.id, post.id, datetime.now(timezone.utc) - timedelta(minutes=5)))
        c.execute("INSERT INTO social_event_messages VALUES(%s,%s,%s,%s,%s)",
            ("message", post.id, env.actor.id, env.jsonb({"text": "PRIVATE BODY", "attachment": "PRIVATE URL"}),
             datetime.now(timezone.utc) - timedelta(seconds=10)))
    return env


@pytest.mark.parametrize("raw", [None, "", "invalid", "2026-01-01", "2999-01-01T00:00:00Z"])
def test_event_chat_requires_explicit_durable_activation(monkeypatch, raw):
    monkeypatch.setenv("SOCIAL_EVENT_CHAT_PUSH_ENABLED", "true")
    if raw is None:
        monkeypatch.delenv("SOCIAL_EVENT_CHAT_PUSH_NOT_BEFORE", raising=False)
    else:
        monkeypatch.setenv("SOCIAL_EVENT_CHAT_PUSH_NOT_BEFORE", raw)
    assert cutoff() is None


def test_committed_group_message_materializes_once_without_private_content(event_push):
    env = event_push
    assert env.repo.materialize(limit=20) == 1
    assert env.repo.materialize(limit=20) == 0
    notice = one(env, "SELECT payload FROM social_notifications")["payload"]
    assert notice["recipient_user_id"] == env.owner.id
    assert notice["post_id"] == "event" and notice["thread_id"] is None
    assert "PRIVATE" not in str(notice)
    claim = env.repo.claim(limit=5)[0]
    snapshot = env.repo.delivery_snapshot(claim)
    assert snapshot["event"]["activity"] == "message"
    assert "PRIVATE" not in str(snapshot["event"])


def test_sender_is_excluded_and_host_does_not_need_an_rsvp_row(event_push, monkeypatch):
    env = event_push
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", ",".join((env.owner.id, env.actor.id, env.author.id)))
    with env.connect() as c:
        for user in (env.actor, env.author):
            c.execute("INSERT INTO auth_session_tokens(token_hash,email) VALUES(%s,%s)", (f"session_{user.id}", user.email))
            c.execute("""INSERT INTO push_registrations
                (id,user_id,session_hash,platform,installation_id,generation,secret_payload,updated_at)
                VALUES(%s,%s,%s,'web','installation_0000009','generation_00000009',%s,NOW()-INTERVAL '2 minutes')""",
                (f"push_{user.id}", user.id, f"session_{user.id}", env.jsonb({"endpoint": "synthetic-never-sent"})))
    assert env.repo.materialize() == 2
    with env.connect() as c:
        recipients = {row["recipient_user_id"] for row in c.execute("SELECT recipient_user_id FROM social_notifications").fetchall()}
    assert recipients == {env.owner.id, env.author.id}
    assert all(env.repo.delivery_snapshot(claim) is not None for claim in env.repo.claim())


def test_uncommitted_message_cannot_create_activity(event_push):
    env = event_push
    execute(env, "DELETE FROM social_event_messages")
    with env.connect() as c:
        c.execute("INSERT INTO social_event_messages VALUES('message','event',%s,'{}',NOW()-INTERVAL '10 seconds')", (env.actor.id,))
        assert env.repo.materialize() == 0
    assert env.repo.materialize() == 1


@pytest.mark.parametrize("change", ["muted", "left", "rsvp", "sender_left", "sender_rsvp", "blocked",
    "host_blocked", "unverified", "banned", "host_deleted", "event_deleted", "message_deleted", "read", "disabled", "followers"])
def test_queued_group_push_rechecks_authorization_before_delivery(event_push, monkeypatch, change):
    env = event_push
    assert env.repo.materialize() == 1
    claim = env.repo.claim()[0]
    if change in {"muted", "left", "sender_left"}:
        execute(env, "INSERT INTO social_event_chat_preferences(user_id,post_id,muted,left_chat) VALUES(%s,'event',%s,%s)",
            (env.actor.id if change == "sender_left" else env.owner.id, change == "muted", change != "muted"))
    elif change in {"rsvp", "sender_rsvp"}:
        execute(env, "DELETE FROM social_rsvps WHERE user_id=%s", (env.actor.id if change == "sender_rsvp" else env.owner.id,))
    elif change in {"blocked", "host_blocked"}:
        execute(env, "INSERT INTO social_blocks VALUES(%s,%s)", (env.owner.id, env.author.id if change == "host_blocked" else env.actor.id))
    elif change in {"unverified", "banned"}:
        user = env.actor.model_copy(update={"email_verified": False} if change == "unverified" else {"banned": True})
        execute(env, "UPDATE auth_accounts SET user_payload=%s WHERE email=%s", (env.jsonb(user.model_dump(mode="json")), user.email))
    elif change == "host_deleted": execute(env, "DELETE FROM auth_accounts WHERE email=%s", (env.author.email,))
    elif change == "event_deleted": execute(env, "DELETE FROM social_posts")
    elif change == "message_deleted": execute(env, "DELETE FROM social_event_messages")
    elif change == "read":
        with env.connect() as c: assert mark_read(c, env.owner.id, "event", "message")
    elif change == "disabled": monkeypatch.setenv("SOCIAL_EVENT_CHAT_PUSH_ENABLED", "false")
    else: execute(env, "UPDATE social_posts SET payload=jsonb_set(payload,'{visibility}','\"followers\"')")
    assert env.repo.delivery_snapshot(claim) is None


def test_read_before_worker_prevents_late_notification_and_is_monotonic(event_push):
    env = event_push
    with env.connect() as c:
        assert not mark_read(c, env.owner.id, "different-event", "message")
        assert mark_read(c, env.owner.id, "event", "message")
        c.execute("INSERT INTO social_event_messages VALUES('older','event',%s,'{}',NOW()-INTERVAL '20 seconds')", (env.actor.id,))
        assert mark_read(c, env.owner.id, "event", "older")
    assert one(env, "SELECT message_id FROM social_event_chat_reads")["message_id"] == "message"
    assert env.repo.materialize() == 0


@pytest.mark.parametrize("change", ["muted", "left", "late_join", "new_preference", "new_registration", "read", "blocked"])
def test_no_catchup_or_creation_for_ineligible_recipient(event_push, change):
    env = event_push
    if change in {"muted", "left", "new_preference"}:
        execute(env, "INSERT INTO social_event_chat_preferences(user_id,post_id,muted,left_chat) VALUES(%s,'event',%s,%s)",
            (env.owner.id, change == "muted", change == "left"))
    elif change == "late_join": execute(env, "UPDATE social_rsvps SET created_at=NOW() WHERE user_id=%s", (env.owner.id,))
    elif change == "new_registration": execute(env, "UPDATE push_registrations SET updated_at=NOW()")
    elif change == "read":
        with env.connect() as c: assert mark_read(c, env.owner.id, "event", "message")
    else: execute(env, "INSERT INTO social_blocks VALUES(%s,%s)", (env.actor.id, env.owner.id))
    assert env.repo.materialize() == 0
    assert one(env, "SELECT COUNT(*) AS count FROM social_notifications")["count"] == 0


def test_group_fanout_is_bounded_and_deduplicated_across_runs(event_push, monkeypatch):
    env = event_push
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "public")
    monkeypatch.setenv("SOCIAL_PUSH_NOT_BEFORE", (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat())
    execute(env, "DELETE FROM push_registrations")
    with env.connect() as c:
        for index in range(25):
            user = env.owner.model_copy(update={"id": f"usr_member_{index}", "email": f"member{index}@example.com"})
            c.execute("INSERT INTO auth_accounts VALUES(%s,%s)", (user.email, env.jsonb(user.model_dump(mode="json"))))
            c.execute("INSERT INTO auth_session_tokens(token_hash,email) VALUES(%s,%s)", (f"session{index}", user.email))
            c.execute("""INSERT INTO push_registrations
                (id,user_id,session_hash,platform,installation_id,generation,secret_payload,updated_at)
                VALUES(%s,%s,%s,'web',%s,%s,%s,NOW()-INTERVAL '2 minutes')""",
                (f"push{index}", user.id, f"session{index}", f"installation_{index:016}",
                 f"generation_{index:016}", env.jsonb({"endpoint": "synthetic-never-sent"})))
            c.execute("INSERT INTO social_rsvps VALUES(%s,'event',NOW()-INTERVAL '5 minutes')", (user.id,))
    assert env.repo.materialize(limit=1000) == 20
    assert env.repo.materialize(limit=1000) == 5
    assert env.repo.materialize(limit=1000) == 0
    assert one(env, "SELECT COUNT(*) AS count FROM social_notifications")["count"] == 25
    assert one(env, "SELECT COUNT(*) AS count FROM social_push_deliveries")["count"] == 25
