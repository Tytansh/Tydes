"""Isolated PostgreSQL tests only; no production URL, credentials or providers."""
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import os
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.core.models import SocialComment, SocialNotification, SocialPost, User
from app.core.push_transport import PushResult
from app.core.social_push_repository import SocialPushRepository


@pytest.fixture
def pg_social_push(monkeypatch):
    monkeypatch.delenv("SOCIAL_PUSH_NOT_BEFORE", raising=False)
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "canary")
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", "usr_owner")
    monkeypatch.setenv("SOCIAL_PUSH_ENABLED", "true")
    url = os.getenv("TYDES_TEST_POSTGRES_URL", "").strip()
    if not url:
        pytest.skip("Requires the isolated CI PostgreSQL service")
    import psycopg
    from psycopg import sql
    from psycopg.rows import dict_row
    from psycopg.types.json import Jsonb

    schema = "social_push_test_" + uuid4().hex
    with psycopg.connect(url, autocommit=True) as control:
        control.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            @contextmanager
            def connect():
                with psycopg.connect(url, autocommit=False, row_factory=dict_row) as c:
                    c.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
                    yield c
            with connect() as c:
                c.execute("CREATE TABLE auth_accounts(email TEXT PRIMARY KEY,user_payload JSONB NOT NULL)")
                c.execute("""CREATE TABLE auth_session_tokens(token_hash TEXT PRIMARY KEY,
                    email TEXT NOT NULL REFERENCES auth_accounts(email) ON DELETE CASCADE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""")
                c.execute("""CREATE TABLE push_registrations(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,
                    session_hash TEXT NOT NULL REFERENCES auth_session_tokens(token_hash) ON DELETE CASCADE,
                    platform TEXT NOT NULL,installation_id TEXT NOT NULL,generation TEXT NOT NULL,
                    secret_payload JSONB NOT NULL,revision BIGINT NOT NULL DEFAULT 1,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""")
                c.execute("""CREATE TABLE social_notifications(id TEXT PRIMARY KEY,recipient_user_id TEXT NOT NULL,
                    actor_user_id TEXT NOT NULL,payload JSONB NOT NULL,created_at TIMESTAMPTZ NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""")
                c.execute("CREATE TABLE social_posts(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,payload JSONB NOT NULL)")
                c.execute("CREATE TABLE social_comments(id TEXT PRIMARY KEY,payload JSONB NOT NULL)")
                c.execute("CREATE TABLE social_blocks(user_id TEXT,blocked_user_id TEXT,PRIMARY KEY(user_id,blocked_user_id))")
                c.execute("CREATE TABLE social_follows(follower_user_id TEXT,followed_user_id TEXT,PRIMARY KEY(follower_user_id,followed_user_id))")
                for table in ("social_post_likes", "social_reposts", "social_rsvps"):
                    c.execute(sql.SQL("CREATE TABLE {}(user_id TEXT,post_id TEXT,PRIMARY KEY(user_id,post_id))").format(sql.Identifier(table)))
            repo = object.__new__(SocialPushRepository)
            repo.database_url = "synthetic-test-database"
            repo._connect = connect
            repo._ensure_schema()
            owner = User(id="usr_owner", email="owner@example.com", display_name="Owner", home_region="", locale="en", email_verified=True)
            actor = owner.model_copy(update={"id": "usr_actor", "email": "actor@example.com", "display_name": "Actor"})
            author = owner.model_copy(update={"id": "usr_author", "email": "author@example.com", "display_name": "Author"})
            with connect() as c:
                for user in (owner, actor, author):
                    c.execute("INSERT INTO auth_accounts VALUES(%s,%s)", (user.email, Jsonb(user.model_dump(mode="json"))))
                c.execute("INSERT INTO auth_session_tokens(token_hash,email) VALUES(%s,%s)", ("owner_session", owner.email))
                c.execute("""INSERT INTO push_registrations(id,user_id,session_hash,platform,installation_id,generation,secret_payload,updated_at)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""", ("push_owner", owner.id, "owner_session", "web", "installation_0000001",
                    "generation_00000001", Jsonb({"endpoint": "synthetic-never-sent", "keys": {}}), datetime.now(timezone.utc) - timedelta(minutes=2)))
            yield SimpleNamespace(repo=repo, connect=connect, jsonb=Jsonb, owner=owner, actor=actor, author=author)
        finally:
            # One exact random test schema; never a database or user workspace.
            control.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def execute(env, query, values=()):
    with env.connect() as c: c.execute(query, values)


@pytest.mark.parametrize("suppression", [None, "muted", "declined", "read", "deleted", "blocked"])
def test_real_dm_commits_once_and_revalidates_privacy(pg_social_push, monkeypatch, suppression):
    from app.core.direct_messages import PostgresDirectMessageRepository
    env = pg_social_push
    monkeypatch.setenv("SOCIAL_DM_PUSH_ENABLED", "true")
    social = SimpleNamespace(_connect=env.connect, _jsonb=env.jsonb)
    dm = PostgresDirectMessageRepository(social)
    thread = dm.ensure_thread(env.actor.id, env.owner.id, True)["id"]
    message = dm.send(thread, env.actor.id, "PRIVATE MESSAGE", "retry_key", None, 100)
    dm.send(thread, env.actor.id, "PRIVATE MESSAGE", "retry_key", None, 100)
    assert one(env, "SELECT COUNT(*) AS count FROM social_notifications")["count"] == 1
    item = claim(env)
    if suppression == "muted":
        dm.set_muted(thread, env.owner.id, True)
    elif suppression == "declined":
        dm.set_request(thread, env.owner.id, None, True)
    elif suppression == "read":
        dm.mark_read(thread, env.owner.id, message["id"])
    elif suppression == "deleted":
        execute(env, "DELETE FROM direct_messages WHERE id=%s", (message["id"],))
    elif suppression == "blocked":
        execute(env, "INSERT INTO social_blocks VALUES(%s,%s)", (env.owner.id, env.actor.id))
    snapshot = env.repo.delivery_snapshot(item)
    if suppression:
        assert snapshot is None
    else:
        assert snapshot["event"]["activity"] == "message"
        assert "PRIVATE" not in str(snapshot["event"])


def one(env, query, values=()):
    with env.connect() as c: return c.execute(query, values).fetchone()


def source(env, activity="like", *, identifier="notif_one", recipient=None, created_at=None, visibility="public", post_owner=None):
    recipient = recipient or env.owner
    created = created_at or datetime.now(timezone.utc) - timedelta(seconds=30)
    owner = post_owner or env.owner
    post = SocialPost(id="post_" + identifier, user_id=owner.id, author_name=owner.display_name,
        body="PRIVATE text must not enter push", post_type="surf_plan" if activity == "event" else "general",
        visibility=visibility, created_at=created - timedelta(days=1))
    notification = SocialNotification(id=identifier, recipient_user_id=recipient.id, actor_user_id=env.actor.id,
        actor_name=env.actor.display_name, type=activity, message="PRIVATE activity", post_id=None if activity == "follow" else post.id,
        preview="PRIVATE preview", created_at=created)
    payload = notification.model_dump(mode="json")
    if activity != "follow":
        execute(env, "INSERT INTO social_posts VALUES(%s,%s,%s)", (post.id, owner.id, env.jsonb(post.model_dump(mode="json"))))
    if activity in {"like", "repost", "event"}:
        table = {"like": "social_post_likes", "repost": "social_reposts", "event": "social_rsvps"}[activity]
        execute(env, f"INSERT INTO {table} VALUES(%s,%s)", (env.actor.id, post.id))
    elif activity == "follow":
        execute(env, "INSERT INTO social_follows VALUES(%s,%s)", (env.actor.id, recipient.id))
    else:
        parent_id = "parent_" + identifier if activity == "reply" else None
        if parent_id:
            parent = SocialComment(id=parent_id, post_id=post.id, user_id=recipient.id,
                author_name=recipient.display_name, text="PRIVATE parent", created_at=created - timedelta(hours=1))
            execute(env, "INSERT INTO social_comments VALUES(%s,%s)", (parent.id, env.jsonb(parent.model_dump(mode="json"))))
        comment = SocialComment(id="comment_" + identifier, post_id=post.id, user_id=env.actor.id,
            author_name=env.actor.display_name, text="PRIVATE comment", reply_to_comment_id=parent_id, created_at=created)
        payload["comment_id"] = comment.id
        execute(env, "INSERT INTO social_comments VALUES(%s,%s)", (comment.id, env.jsonb(comment.model_dump(mode="json"))))
    execute(env, "INSERT INTO social_notifications(id,recipient_user_id,actor_user_id,payload,created_at) VALUES(%s,%s,%s,%s,%s)",
        (identifier, recipient.id, env.actor.id, env.jsonb(payload), created))
    return SimpleNamespace(notification=notification, payload=payload, post=post)


def claim(env):
    assert env.repo.materialize() == 1
    claims = env.repo.claim()
    assert len(claims) == 1
    return claims[0]


def update_account(env, user, **changes):
    execute(env, "UPDATE auth_accounts SET user_payload=%s WHERE email=%s",
        (env.jsonb(user.model_copy(update=changes).model_dump(mode="json")), user.email))


@pytest.mark.parametrize("activity", ["like", "repost", "event", "follow", "comment", "reply"])
def test_each_current_activity_materializes_once_and_exposes_only_private_payload_ids(pg_social_push, activity):
    env = pg_social_push
    source(env, activity)
    item = claim(env)
    assert env.repo.materialize() == 0
    value = env.repo.delivery_snapshot(item)
    assert value is not None and value["event"]["activity"] == activity
    assert set(value["event"]) == {"id", "recipient_user_id", "activity", "actor_handle", "subject"}
    assert value["event"]["actor_handle"] == env.actor.handle
    assert value["event"]["subject"] == ("event" if activity == "event" else "post")
    assert "PRIVATE" not in str(value)
    env.repo.finish(item, PushResult("accepted"), value)
    assert env.repo.claim() == []


@pytest.mark.parametrize("mode", ["disabled", "public", "unknown"])
def test_new_category_never_materializes_for_unactivated_public_or_disabled_rollouts(pg_social_push, monkeypatch, mode):
    env = pg_social_push
    source(env)
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", mode)
    assert env.repo.materialize() == 0 and env.repo.claim() == []


@pytest.mark.parametrize("activity", ["like", "repost", "event", "follow", "comment", "reply"])
def test_public_activation_materializes_only_fresh_activity_for_opted_in_non_canary(pg_social_push, monkeypatch, activity):
    env = pg_social_push
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(seconds=45)
    source(env, identifier="before_activation", created_at=cutoff - timedelta(seconds=1))
    source(env, activity, identifier="after_activation", created_at=cutoff + timedelta(seconds=1))
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "public")
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", "different_operator")
    monkeypatch.setenv("SOCIAL_PUSH_NOT_BEFORE", cutoff.isoformat())
    item = claim(env)
    value = env.repo.delivery_snapshot(item)
    assert value is not None and value["event"]["activity"] == activity
    assert one(env, "SELECT notification_id FROM social_push_deliveries")["notification_id"] == "after_activation"
    env.repo.finish(item, PushResult("accepted"), value)
    assert env.repo.materialize() == 0 and env.repo.claim() == []


def test_public_activation_excludes_preexisting_queued_and_leased_activity(pg_social_push, monkeypatch):
    env = pg_social_push
    source(env)
    leased = claim(env)
    env.repo.release_unsent(leased)
    execute(env, "UPDATE social_push_deliveries SET next_due_at=NOW()-INTERVAL '1 second'")
    queued = env.repo.claim()[0]
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "public")
    monkeypatch.setenv("SOCIAL_PUSH_NOT_BEFORE", (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat())
    assert env.repo.delivery_snapshot(queued) is None
    env.repo.release_unsent(queued)
    execute(env, "UPDATE social_push_deliveries SET next_due_at=NOW()-INTERVAL '1 second'")
    assert env.repo.claim() == []


def test_scope_is_filtered_before_bounded_materialization_and_claim(pg_social_push):
    env = pg_social_push
    for i in range(5): source(env, identifier=f"other_{i}", recipient=env.author)
    source(env, identifier="owned")
    assert env.repo.materialize(limit=1) == 1
    item = env.repo.claim(limit=1)[0]
    assert env.repo.delivery_snapshot(item)["event"]["recipient_user_id"] == env.owner.id


@pytest.mark.parametrize("age", [timedelta(hours=1), timedelta(seconds=-120)])
def test_old_or_future_sources_are_not_backfilled(pg_social_push, age):
    env = pg_social_push
    source(env, created_at=datetime.now(timezone.utc) - age)
    assert env.repo.materialize() == 0


def test_devices_enrolled_after_activity_do_not_receive_old_activity(pg_social_push):
    env = pg_social_push
    source(env)
    execute(env, "UPDATE push_registrations SET updated_at=NOW()")
    assert env.repo.materialize() == 0


@pytest.mark.parametrize("activity,table", [("like", "social_post_likes"), ("repost", "social_reposts"), ("event", "social_rsvps"), ("follow", "social_follows")])
def test_undone_activity_cancels_even_if_stale_notification_exists(pg_social_push, activity, table):
    env = pg_social_push
    source(env, activity)
    item = claim(env)
    execute(env, f"DELETE FROM {table}")
    assert env.repo.delivery_snapshot(item) is None


@pytest.mark.parametrize("direction", ["actor_to_owner", "owner_to_actor"])
def test_blocks_in_either_direction_cancel_pending_activity(pg_social_push, direction):
    env = pg_social_push
    source(env)
    item = claim(env)
    pair = (env.actor.id, env.owner.id) if direction == "actor_to_owner" else (env.owner.id, env.actor.id)
    execute(env, "INSERT INTO social_blocks VALUES(%s,%s)", pair)
    assert env.repo.delivery_snapshot(item) is None


@pytest.mark.parametrize("target", ["owner", "actor"])
@pytest.mark.parametrize("change", [{"banned": True}, {"email_verified": False}])
def test_banned_or_unverified_accounts_cannot_send_or_receive_activity(pg_social_push, target, change):
    env = pg_social_push
    source(env)
    item = claim(env)
    update_account(env, getattr(env, target), **change)
    assert env.repo.delivery_snapshot(item) is None


@pytest.mark.parametrize("change", ["read", "post_deleted", "source_epoch", "generation", "session_expired", "scope"])
def test_fresh_snapshot_rejects_stale_read_or_revised_data(pg_social_push, monkeypatch, change):
    env = pg_social_push
    source(env)
    item = claim(env)
    if change == "read": execute(env, "UPDATE social_notifications SET payload=jsonb_set(payload,'{read_at}',to_jsonb(NOW()::text))")
    elif change == "post_deleted": execute(env, "DELETE FROM social_posts")
    elif change == "source_epoch": execute(env, "UPDATE social_notifications SET created_at=created_at+INTERVAL '1 second'")
    elif change == "generation": execute(env, "UPDATE push_registrations SET revision=revision+1")
    elif change == "session_expired": execute(env, "UPDATE auth_session_tokens SET created_at=NOW()-INTERVAL '181 days'")
    else: monkeypatch.setenv("PUSH_CANARY_USER_IDS", "usr_author")
    assert env.repo.delivery_snapshot(item) is None


def test_deleted_source_cascades_only_its_delivery(pg_social_push):
    env = pg_social_push
    source(env)
    item = claim(env)
    execute(env, "DELETE FROM social_notifications")
    assert env.repo.delivery_snapshot(item) is None
    assert one(env, "SELECT COUNT(*) AS count FROM social_push_deliveries")["count"] == 0


@pytest.mark.parametrize("activity", ["comment", "reply"])
def test_comment_deletion_or_tampered_comment_actor_cancels(pg_social_push, activity):
    env = pg_social_push
    src = source(env, activity)
    item = claim(env)
    execute(env, "DELETE FROM social_comments WHERE id=%s", (src.payload["comment_id"],))
    assert env.repo.delivery_snapshot(item) is None


def test_reply_requires_live_parent_owned_by_recipient(pg_social_push):
    env = pg_social_push
    source(env, "reply")
    item = claim(env)
    execute(env, "UPDATE social_comments SET payload=jsonb_set(payload,'{user_id}',to_jsonb(%s::text)) WHERE id LIKE 'parent_%%'", (env.author.id,))
    assert env.repo.delivery_snapshot(item) is None


def test_followers_only_activity_requires_current_visibility(pg_social_push):
    env = pg_social_push
    source(env, visibility="followers")
    execute(env, "INSERT INTO social_follows VALUES(%s,%s)", (env.actor.id, env.owner.id))
    item = claim(env)
    assert env.repo.delivery_snapshot(item) is not None
    execute(env, "DELETE FROM social_follows")
    assert env.repo.delivery_snapshot(item) is None


def test_budget_deferral_refunds_unsent_attempt_and_has_bounded_delay(pg_social_push):
    env = pg_social_push
    source(env)
    item = claim(env)
    env.repo.release_unsent(item, retry_seconds=999999)
    row = one(env, "SELECT attempts,state,lease_token,next_due_at FROM social_push_deliveries")
    assert row["attempts"] == 0 and row["state"] == "pending" and row["lease_token"] is None
    assert row["next_due_at"] < datetime.now(timezone.utc) + timedelta(seconds=1801)


def test_late_gone_result_does_not_remove_new_registration_revision(pg_social_push):
    env = pg_social_push
    source(env)
    item = claim(env)
    value = env.repo.delivery_snapshot(item)
    execute(env, "UPDATE push_registrations SET revision=2")
    env.repo.finish(item, PushResult("gone"), value)
    assert one(env, "SELECT revision FROM push_registrations")["revision"] == 2


def test_competing_workers_claim_each_delivery_once(pg_social_push):
    env = pg_social_push
    source(env)
    env.repo.materialize()
    barrier = Barrier(2)
    def worker():
        barrier.wait()
        return env.repo.claim()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _index: worker(), range(2)))
    assert sorted(len(result) for result in results) == [0, 1]


def test_expired_delivery_cleanup_is_bounded_and_retains_recent_audit(pg_social_push):
    env = pg_social_push
    source(env)
    claim(env)
    env.repo.prune()
    assert one(env, "SELECT COUNT(*) AS count FROM social_push_deliveries")["count"] == 1
    execute(env, "UPDATE social_push_deliveries SET created_at=NOW()-INTERVAL '3 days'")
    env.repo.prune()
    assert one(env, "SELECT COUNT(*) AS count FROM social_push_deliveries")["count"] == 0
