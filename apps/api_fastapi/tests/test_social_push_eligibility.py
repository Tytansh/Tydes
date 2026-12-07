"""Run the privacy/current-action SQL checks locally without external services."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from types import SimpleNamespace

import pytest

from app.core.models import SocialComment, SocialNotification, SocialPost, User
from app.core.social_push_repository import SocialPushRepository, social_push_enabled


class Connection:
    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        def row_factory(cursor, values):
            row = dict(zip((column[0] for column in cursor.description), values))
            for key in ("payload", "user_payload"):
                if isinstance(row.get(key), str): row[key] = json.loads(row[key])
            return row
        self.db.row_factory = row_factory
        self.db.executescript("""
            CREATE TABLE auth_accounts(email TEXT,user_payload TEXT);
            CREATE TABLE social_posts(id TEXT,payload TEXT);
            CREATE TABLE social_comments(id TEXT,payload TEXT);
            CREATE TABLE social_blocks(user_id TEXT,blocked_user_id TEXT);
            CREATE TABLE social_follows(follower_user_id TEXT,followed_user_id TEXT);
            CREATE TABLE social_post_likes(user_id TEXT,post_id TEXT);
            CREATE TABLE social_reposts(user_id TEXT,post_id TEXT);
            CREATE TABLE social_rsvps(user_id TEXT,post_id TEXT);
        """)

    def execute(self, query, values=()):
        return self.db.execute(query.replace("%s", "?"), values)


@pytest.fixture
def activity_sql():
    connection = Connection()
    repository = object.__new__(SocialPushRepository)
    owner = User(id="owner", email="owner@example.com", display_name="Owner", home_region="", locale="en", email_verified=True)
    actor = owner.model_copy(update={"id": "actor", "email": "actor@example.com"})
    third = owner.model_copy(update={"id": "third", "email": "third@example.com"})
    for user in (owner, actor, third):
        connection.execute("INSERT INTO auth_accounts VALUES(%s,%s)", (user.email, user.model_dump_json()))
    yield SimpleNamespace(repo=repository, c=connection, owner=owner, actor=actor, third=third)
    connection.db.close()


def build(env, activity="like", *, owner_id="owner", recipient="owner", visibility="public"):
    created = datetime.now(timezone.utc)
    post = SocialPost(id="post", user_id=owner_id, author_name="Owner", body="PRIVATE preview",
        post_type="surf_plan" if activity == "event" else "general", visibility=visibility, created_at=created)
    env.c.execute("INSERT INTO social_posts VALUES(%s,%s)", (post.id, post.model_dump_json()))
    notification = SocialNotification(id="notification", recipient_user_id=recipient, actor_user_id="actor", actor_name="Private Name",
        type=activity, message="PRIVATE text", post_id=None if activity == "follow" else post.id, created_at=created)
    payload = notification.model_dump(mode="json")
    if activity in {"like", "repost", "event"}:
        table = {"like": "social_post_likes", "repost": "social_reposts", "event": "social_rsvps"}[activity]
        env.c.execute(f"INSERT INTO {table} VALUES(%s,%s)", ("actor", post.id))
    elif activity == "follow":
        env.c.execute("INSERT INTO social_follows VALUES(%s,%s)", ("actor", recipient))
    else:
        parent = None
        if activity == "reply":
            parent = SocialComment(id="parent", post_id=post.id, user_id=recipient, author_name="Recipient", text="PRIVATE parent", created_at=created)
            env.c.execute("INSERT INTO social_comments VALUES(%s,%s)", (parent.id, parent.model_dump_json()))
        comment = SocialComment(id="comment", post_id=post.id, user_id="actor", author_name="Actor", text="PRIVATE comment",
            reply_to_comment_id=parent.id if parent else None, created_at=created)
        env.c.execute("INSERT INTO social_comments VALUES(%s,%s)", (comment.id, comment.model_dump_json()))
        payload["comment_id"] = comment.id
    return notification, payload


@pytest.mark.parametrize("activity", ["like", "repost", "event", "follow", "comment", "reply"])
def test_all_six_current_action_types_have_executable_current_state_checks(activity_sql, activity):
    env = activity_sql
    source, payload = build(env, activity)
    assert env.repo._current_activity(env.c, source, payload)


@pytest.mark.parametrize("activity,table", [("like", "social_post_likes"), ("repost", "social_reposts"),
    ("event", "social_rsvps"), ("follow", "social_follows")])
def test_undoing_action_suppresses_pending_source(activity_sql, activity, table):
    env = activity_sql
    source, payload = build(env, activity)
    env.c.execute(f"DELETE FROM {table}")
    assert not env.repo._current_activity(env.c, source, payload)


@pytest.mark.parametrize("direction", [("actor", "owner"), ("owner", "actor")])
def test_block_in_either_direction_suppresses_source(activity_sql, direction):
    env = activity_sql
    source, payload = build(env)
    env.c.execute("INSERT INTO social_blocks VALUES(%s,%s)", direction)
    assert not env.repo._current_activity(env.c, source, payload)


@pytest.mark.parametrize("updates", [{"banned": True}, {"email_verified": False}, {"id": "different"}])
def test_actor_must_still_be_current_verified_and_not_banned(activity_sql, updates):
    env = activity_sql
    source, payload = build(env)
    env.c.execute("UPDATE auth_accounts SET user_payload=%s WHERE email=%s",
        (env.actor.model_copy(update=updates).model_dump_json(), env.actor.email))
    assert not env.repo._current_activity(env.c, source, payload)


def test_removed_actor_account_suppresses_source(activity_sql):
    env = activity_sql
    source, payload = build(env)
    env.c.execute("DELETE FROM auth_accounts WHERE email=%s", (env.actor.email,))
    assert not env.repo._current_activity(env.c, source, payload)


@pytest.mark.parametrize("activity", ["like", "repost", "event", "comment", "reply"])
def test_deleted_post_suppresses_activity(activity_sql, activity):
    env = activity_sql
    source, payload = build(env, activity)
    env.c.execute("DELETE FROM social_posts")
    assert not env.repo._current_activity(env.c, source, payload)


def test_followers_post_requires_actor_to_still_follow_author(activity_sql):
    env = activity_sql
    source, payload = build(env, visibility="followers")
    assert not env.repo._current_activity(env.c, source, payload)
    env.c.execute("INSERT INTO social_follows VALUES(%s,%s)", ("actor", "owner"))
    assert env.repo._current_activity(env.c, source, payload)


def test_reply_recipient_and_actor_must_both_see_third_party_post(activity_sql):
    env = activity_sql
    source, payload = build(env, "reply", owner_id="third", visibility="followers")
    assert not env.repo._current_activity(env.c, source, payload)
    env.c.execute("INSERT INTO social_follows VALUES(%s,%s)", ("actor", "third"))
    assert not env.repo._current_activity(env.c, source, payload)
    env.c.execute("INSERT INTO social_follows VALUES(%s,%s)", ("owner", "third"))
    assert env.repo._current_activity(env.c, source, payload)
    env.c.execute("INSERT INTO social_blocks VALUES(%s,%s)", ("third", "owner"))
    assert not env.repo._current_activity(env.c, source, payload)


@pytest.mark.parametrize("activity", ["like", "repost", "event", "comment"])
def test_post_activity_cannot_be_delivered_to_a_forged_non_owner(activity_sql, activity):
    env = activity_sql
    source, payload = build(env, activity, recipient="third")
    assert not env.repo._current_activity(env.c, source, payload)


@pytest.mark.parametrize("activity", ["comment", "reply"])
@pytest.mark.parametrize("change", ["missing_id", "missing_comment", "wrong_actor", "wrong_post"])
def test_comment_source_requires_exact_current_comment(activity_sql, activity, change):
    env = activity_sql
    source, payload = build(env, activity)
    if change == "missing_id": payload.pop("comment_id")
    elif change == "missing_comment": env.c.execute("DELETE FROM social_comments WHERE id='comment'")
    else:
        row = env.c.execute("SELECT payload FROM social_comments WHERE id='comment'").fetchone()["payload"]
        row["user_id" if change == "wrong_actor" else "post_id"] = "different"
        env.c.execute("UPDATE social_comments SET payload=%s WHERE id='comment'", (json.dumps(row),))
    assert not env.repo._current_activity(env.c, source, payload)


def test_reply_requires_live_parent_owned_by_recipient(activity_sql):
    env = activity_sql
    source, payload = build(env, "reply")
    env.c.execute("DELETE FROM social_comments WHERE id='parent'")
    assert not env.repo._current_activity(env.c, source, payload)


@pytest.mark.parametrize("mode,flag,identifiers", [("public", "true", "owner"), ("canary", "false", "owner"),
    ("canary", "true", ""), ("canary", "true", "owner,"), ("disabled", "true", "owner")])
def test_social_category_scope_is_fail_closed_without_database_access(monkeypatch, mode, flag, identifiers):
    monkeypatch.delenv("SOCIAL_PUSH_NOT_BEFORE", raising=False)
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", mode)
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", identifiers)
    monkeypatch.setenv("SOCIAL_PUSH_ENABLED", flag)
    repo = object.__new__(SocialPushRepository)
    repo._connect = lambda: pytest.fail("must not touch database")
    assert not social_push_enabled()
    assert repo.materialize() == 0 and repo.claim() == [] and repo.delivery_snapshot({}) is None


@pytest.mark.parametrize("cutoff", [None, "", "not-a-date", "2026-01-01", "2026-01-01T00:00:00", "x" * 65,
    "0001-01-01T00:00:00+23:00"])
def test_public_social_requires_valid_aware_activation_cutoff_without_database_access(monkeypatch, cutoff):
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "public")
    monkeypatch.setenv("SOCIAL_PUSH_ENABLED", "true")
    if cutoff is None: monkeypatch.delenv("SOCIAL_PUSH_NOT_BEFORE", raising=False)
    else: monkeypatch.setenv("SOCIAL_PUSH_NOT_BEFORE", cutoff)
    repo = object.__new__(SocialPushRepository)
    repo._connect = lambda: pytest.fail("must not touch database")
    assert not social_push_enabled()
    assert repo.materialize() == 0 and repo.claim() == [] and repo.delivery_snapshot({}) is None


def test_future_public_activation_does_not_authorize_early_delivery(monkeypatch):
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "public")
    monkeypatch.setenv("SOCIAL_PUSH_ENABLED", "true")
    monkeypatch.setenv("SOCIAL_PUSH_NOT_BEFORE", (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat())
    assert not social_push_enabled()


@pytest.fixture
def snapshot_source(monkeypatch):
    """Exercise the full fresh-snapshot validation without PostgreSQL or keys."""
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "canary")
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", "owner")
    monkeypatch.setenv("SOCIAL_PUSH_ENABLED", "true")
    monkeypatch.delenv("SOCIAL_PUSH_NOT_BEFORE", raising=False)
    now = datetime.now(timezone.utc)
    created = now - timedelta(seconds=30)
    user = User(id="owner", email="owner@example.com", display_name="Owner", home_region="", locale="en", email_verified=True)
    payload = SocialNotification(id="notification", recipient_user_id="owner", actor_user_id="actor",
        actor_name="Actor", type="like", message="Private activity", post_id="post", created_at=created).model_dump(mode="json")
    row = {"source_created_at": created, "source_now_created_at": created,
           "session_created_at": now - timedelta(days=1), "updated_at": now - timedelta(minutes=2),
           "revision": 1, "delivery_revision": 1, "user_id": "owner", "recipient_user_id": "owner",
           "actor_user_id": "actor", "notification_id": "notification", "source_payload": payload,
           "user_payload": user.model_dump(mode="json"), "id": "push_owner", "platform": "web",
           "installation_id": "installation_0000001", "generation": "generation_00000001",
           "secret_payload": {"endpoint": "synthetic-never-sent"}}
    connection = SimpleNamespace(execute=lambda *_args, **_kwargs: SimpleNamespace(fetchone=lambda: row))
    @contextmanager
    def connect():
        yield connection
    repo = object.__new__(SocialPushRepository)
    repo._connect = connect
    repo._current_activity = lambda *_args: True
    return SimpleNamespace(repo=repo, row=row, payload=payload, claim={"id": "delivery", "lease_token": "lease"})


def test_public_social_snapshot_allows_fresh_non_canary_recipient(snapshot_source, monkeypatch):
    env = snapshot_source
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "public")
    monkeypatch.setenv("PUSH_CANARY_USER_IDS", "different_operator")
    monkeypatch.setenv("SOCIAL_PUSH_NOT_BEFORE", (env.row["source_created_at"] - timedelta(seconds=1)).isoformat())
    assert env.repo.delivery_snapshot(env.claim)["event"]["recipient_user_id"] == "owner"


@pytest.mark.parametrize("offset", [0, 1])
def test_activation_cutoff_rejects_existing_or_exact_boundary_source_even_if_already_claimed(snapshot_source, monkeypatch, offset):
    env = snapshot_source
    monkeypatch.setenv("PUSH_ROLLOUT_MODE", "public")
    monkeypatch.setenv("SOCIAL_PUSH_NOT_BEFORE", (env.row["source_created_at"] + timedelta(seconds=offset)).isoformat())
    env.repo._current_activity = lambda *_args: pytest.fail("pre-activation activity must not be queried")
    assert env.repo.delivery_snapshot(env.claim) is None


@pytest.mark.parametrize("read_at", ["2026-12-02 13:43:28.696827+00", "not-a-date", "", False, 0, {}, []])
def test_any_non_null_raw_read_marker_suppresses_before_source_model_parsing(snapshot_source, read_at):
    env = snapshot_source
    env.payload["read_at"] = read_at
    env.repo._current_activity = lambda *_args: pytest.fail("read source must not query current activity")
    assert env.repo.delivery_snapshot(env.claim) is None


@pytest.mark.parametrize("payload", [None, [], "malformed", {}, {"type": "like"}])
def test_invalid_source_payload_is_suppressed_without_retryable_validation_error(snapshot_source, payload):
    env = snapshot_source
    env.row["source_payload"] = payload
    assert env.repo.delivery_snapshot(env.claim) is None


def test_malformed_unread_source_datetime_is_suppressed(snapshot_source):
    env = snapshot_source
    env.payload["created_at"] = "not-a-date"
    assert env.repo.delivery_snapshot(env.claim) is None


@pytest.mark.parametrize("remove_marker", [False, True])
def test_null_or_absent_read_marker_keeps_valid_unread_source_eligible(snapshot_source, remove_marker):
    env = snapshot_source
    if remove_marker:
        env.payload.pop("read_at", None)
    assert env.repo.delivery_snapshot(env.claim)["event"]["activity"] == "like"


def test_malformed_authoritative_actor_or_content_is_suppressed(snapshot_source):
    env = snapshot_source
    def malformed_activity(*_args):
        SocialComment.model_validate({"created_at": "not-a-date"})
    env.repo._current_activity = malformed_activity
    assert env.repo.delivery_snapshot(env.claim) is None
