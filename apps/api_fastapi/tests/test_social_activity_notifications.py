"""Social inbox activity is truthful, private, atomic and retry-safe."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.core.models import SocialComment, SocialNotification, SocialPost
from app.core.postgres_social import PostgresSocialRepository
from test_event_repository_sql import LocalSqlConnection
from test_event_repost_notifications import activity, _headers, _inbox


@pytest.mark.parametrize("action", ["like", "follow"])
def test_like_and_follow_retries_do_not_reset_read_or_timestamp(activity, action):
    path = "/api/v1/social/posts/post/likes" if action == "like" else f"/api/v1/social/follows/{activity.users['host'].id}"
    assert activity.client.post(path, headers=_headers("guest")).status_code == 200
    item = _inbox(activity)[0]
    assert item["actor_handle"] == "guest" and item["type"] == action
    activity.client.post("/api/v1/social/notifications/read", headers=_headers("host"),
                         json={"notification_ids": [item["id"]]})
    before = _inbox(activity)
    assert activity.client.post(path, headers=_headers("guest")).status_code == 200
    assert _inbox(activity) == before
    assert activity.client.delete(path, headers=_headers("guest")).status_code == 200
    assert _inbox(activity) == []


@pytest.mark.parametrize("action", ["like", "follow"])
def test_like_and_follow_json_failure_rolls_back_activity_and_inbox(activity, monkeypatch, action):
    path = "/api/v1/social/posts/post/likes" if action == "like" else f"/api/v1/social/follows/{activity.users['host'].id}"
    monkeypatch.setattr(activity.store, "_save_state", lambda: (_ for _ in ()).throw(OSError("disk unavailable")))
    assert activity.client.post(path, headers=_headers("guest")).status_code == 500
    assert _inbox(activity) == []
    assert activity.store.liked_post_ids == set()
    assert activity.users["host"].id not in activity.store.followed_user_ids


@pytest.mark.parametrize("kind", ["post", "surf_plan"])
def test_own_like_never_creates_fake_notification(activity, kind):
    assert activity.client.post(f"/api/v1/social/posts/{kind}/likes", headers=_headers("host")).status_code == 200
    assert _inbox(activity) == []


@pytest.mark.parametrize("action", ["like", "comment"])
def test_likes_and_comments_require_visible_unblocked_post(activity, action):
    post = activity.store.posts[0]

    def request():
        if action == "like":
            return activity.client.post("/api/v1/social/posts/post/likes", headers=_headers("guest"))
        return activity.client.post("/api/v1/social/comments", headers=_headers("guest"),
                                    json={"post_id": "post", "text": "Hello"})

    post.visibility = "followers"
    assert request().status_code == 404
    post.visibility = "public"
    for blocker, blocked in (("host", "guest"), ("guest", "host")):
        activity.blocks[activity.users[blocker].id].add(activity.users[blocked].id)
        assert request().status_code == 404
        activity.blocks[activity.users[blocker].id].clear()
    assert _inbox(activity) == []


def _comment(activity, name="guest", *, post_id="post", parent=None, text="A real comment"):
    return activity.client.post("/api/v1/social/comments", headers=_headers(name),
                                json={"post_id": post_id, "text": text, "reply_to_comment_id": parent})


def test_comment_notifies_owner_and_reply_notifies_parent_author_once(activity):
    assert _comment(activity).status_code == 200
    first = _inbox(activity)[0]
    assert first["type"] == "comment" and first["actor_handle"] == "guest"
    assert first["comment_id"] == activity.store.comments[0].id
    assert first["post_id"] == "post"
    parent = activity.store.comments[0].id
    assert _comment(activity, "other", parent=parent, text="A reply").status_code == 200
    assert {n["type"] for n in _inbox(activity)} == {"comment"}
    parent_notifications = _inbox(activity, "guest")
    assert len(parent_notifications) == 1
    assert parent_notifications[0]["type"] == "reply"
    assert parent_notifications[0]["actor_handle"] == "other"
    assert _inbox(activity, "other") == []


def test_reply_to_owner_is_one_notification_not_comment_and_reply_duplicates(activity):
    assert _comment(activity, "host").status_code == 200
    assert _inbox(activity) == []
    assert _comment(activity, parent=activity.store.comments[0].id).status_code == 200
    items = _inbox(activity)
    assert len(items) == 1 and items[0]["type"] == "reply"


def test_reply_rejects_wrong_post_and_blocked_parent_author(activity):
    assert _comment(activity).status_code == 200
    parent = activity.store.comments[0].id
    assert _comment(activity, "other", post_id="surf_plan", parent=parent).status_code == 404
    activity.blocks[activity.users["guest"].id].add(activity.users["other"].id)
    assert _comment(activity, "other", parent=parent).status_code == 404
    assert len(activity.store.comments) == 1
    assert _inbox(activity, "guest") == []


def test_failed_comment_save_rolls_back_comment_and_notifications(activity, monkeypatch):
    monkeypatch.setattr(activity.store, "_save_state", lambda: (_ for _ in ()).throw(OSError("disk unavailable")))
    assert _comment(activity).status_code == 500
    assert activity.store.comments == [] and _inbox(activity) == []


def test_comment_tree_deletion_removes_descendant_notifications_and_rolls_back_failure(activity, monkeypatch):
    _comment(activity)
    parent = activity.store.comments[0].id
    _comment(activity, "other", parent=parent, text="child")
    child = activity.store.comments[-1].id
    _comment(activity, "guest", parent=child, text="grandchild")
    before = [item.model_dump() for item in activity.store.comments]
    notifications = [item.model_dump() for item in activity.store.social_notifications]
    save = activity.store._save_state
    monkeypatch.setattr(activity.store, "_save_state", lambda: (_ for _ in ()).throw(OSError("disk unavailable")))
    path = f"/api/v1/social/comments/{parent}"
    assert activity.client.delete(path, headers=_headers("host")).status_code == 500
    assert [item.model_dump() for item in activity.store.comments] == before
    assert [item.model_dump() for item in activity.store.social_notifications] == notifications
    monkeypatch.setattr(activity.store, "_save_state", save)
    assert activity.client.delete(path, headers=_headers("host")).status_code == 200
    assert activity.store.comments == [] and activity.store.social_notifications == []


@pytest.fixture
def activity_sql(monkeypatch):
    connection = LocalSqlConnection()
    connection.db.executescript("""
        DROP TABLE social_post_likes;
        CREATE TABLE social_post_likes (user_id TEXT, post_id TEXT, PRIMARY KEY(user_id,post_id));
        DROP TABLE social_follows;
        CREATE TABLE social_follows (follower_user_id TEXT, followed_user_id TEXT,
            PRIMARY KEY(follower_user_id,followed_user_id));
        CREATE TABLE social_notifications (id TEXT PRIMARY KEY, recipient_user_id TEXT,
            actor_user_id TEXT, payload TEXT, created_at TEXT, updated_at TEXT);
        CREATE TABLE social_comments (id TEXT PRIMARY KEY, post_id TEXT, user_id TEXT,
            payload TEXT, created_at TEXT, updated_at TEXT);
        CREATE TABLE social_comment_likes (user_id TEXT, comment_id TEXT);
    """)
    repository = object.__new__(PostgresSocialRepository)
    monkeypatch.setattr(repository, "_connect", lambda: connection)
    monkeypatch.setattr(repository, "_jsonb", json.dumps)
    repository.save_post(SocialPost(id="post", user_id="owner", author_name="Owner", body="A post", post_type="general",
                                   created_at=datetime.now(timezone.utc)))
    yield repository, connection
    connection.db.close()


def _notification(kind="like", *, comment_id=None):
    return SocialNotification(id=f"notif-{kind}", recipient_user_id="owner", actor_user_id="guest",
                              actor_name="Guest", type=kind, message="Real activity", post_id="post",
                              comment_id=comment_id, created_at=datetime.now(timezone.utc))


@pytest.mark.parametrize("kind", ["like", "follow"])
def test_sql_like_follow_atomic_and_retry_does_not_reset_read(activity_sql, kind):
    repository, connection = activity_sql
    action = repository.set_post_like if kind == "like" else repository.set_follow
    target = "post" if kind == "like" else "owner"
    table = "social_post_likes" if kind == "like" else "social_follows"
    item = _notification(kind)
    action("guest", target, True, notification=item)
    saved = connection.execute("SELECT payload FROM social_notifications").fetchone()["payload"]
    saved["read_at"] = datetime.now(timezone.utc).isoformat()
    connection.execute("UPDATE social_notifications SET payload = ?", (json.dumps(saved),))
    connection.db.commit()
    action("guest", target, True, notification=_notification(kind))
    assert connection.execute("SELECT payload FROM social_notifications").fetchone()["payload"] == saved
    assert connection.execute(f"SELECT COUNT(*) AS count FROM {table}").fetchone()["count"] == 1
    connection.db.executescript("""CREATE TRIGGER fail_delete BEFORE DELETE ON social_notifications
        BEGIN SELECT RAISE(ABORT, 'inbox unavailable'); END;""")
    with pytest.raises(sqlite3.IntegrityError):
        action("guest", target, False, notification=item)
    assert connection.execute(f"SELECT COUNT(*) AS count FROM {table}").fetchone()["count"] == 1
    connection.db.execute("DROP TRIGGER fail_delete")
    action("guest", target, False, notification=item)
    connection.db.executescript("""CREATE TRIGGER fail_insert BEFORE INSERT ON social_notifications
        BEGIN SELECT RAISE(ABORT, 'inbox unavailable'); END;""")
    with pytest.raises(sqlite3.IntegrityError):
        action("guest", target, True, notification=item)
    assert connection.execute(f"SELECT COUNT(*) AS count FROM {table}").fetchone()["count"] == 0


def _sql_comment(identifier="comment", parent=None):
    return SocialComment(id=identifier, post_id="post", user_id="guest", author_name="Guest", text="Comment",
                         reply_to_comment_id=parent, created_at=datetime.now(timezone.utc))


def test_sql_comment_and_notification_atomic_retry_and_tree_deletion(activity_sql):
    repository, connection = activity_sql
    item = _sql_comment()
    notice = _notification("comment", comment_id=item.id)
    repository.save_comment(item, notifications=(notice,), activity=True)
    saved = connection.execute("SELECT payload FROM social_notifications").fetchone()["payload"]
    saved["read_at"] = datetime.now(timezone.utc).isoformat()
    connection.execute("UPDATE social_notifications SET payload = ?", (json.dumps(saved),))
    connection.db.commit()
    repository.save_comment(item, notifications=(_notification("comment", comment_id=item.id),), activity=True)
    assert connection.execute("SELECT payload FROM social_notifications").fetchone()["payload"] == saved
    repository.save_comment(_sql_comment("child", "comment"), notifications=(
        _notification("reply", comment_id="child"),), activity=True)
    connection.db.executescript("""CREATE TRIGGER fail_comment_delete BEFORE DELETE ON social_comments
        BEGIN SELECT RAISE(ABORT, 'comment unavailable'); END;""")
    with pytest.raises(sqlite3.IntegrityError):
        repository.delete_comment_tree("comment")
    assert connection.execute("SELECT COUNT(*) AS count FROM social_notifications").fetchone()["count"] == 2
    assert connection.execute("SELECT COUNT(*) AS count FROM social_comments").fetchone()["count"] == 2
    connection.db.execute("DROP TRIGGER fail_comment_delete")
    repository.delete_comment_tree("comment")
    assert connection.execute("SELECT COUNT(*) AS count FROM social_notifications").fetchone()["count"] == 0
    assert connection.execute("SELECT COUNT(*) AS count FROM social_comments").fetchone()["count"] == 0


def test_sql_comment_failure_and_invalid_parent_do_not_save_activity(activity_sql):
    repository, connection = activity_sql
    with pytest.raises(HTTPException) as error:
        repository.save_comment(_sql_comment(parent="missing"), activity=True)
    assert error.value.status_code == 404
    connection.db.executescript("""CREATE TRIGGER fail_notification BEFORE INSERT ON social_notifications
        BEGIN SELECT RAISE(ABORT, 'inbox unavailable'); END;""")
    with pytest.raises(sqlite3.IntegrityError):
        repository.save_comment(_sql_comment(), notifications=(_notification("comment", comment_id="comment"),), activity=True)
    assert connection.execute("SELECT COUNT(*) AS count FROM social_comments").fetchone()["count"] == 0
