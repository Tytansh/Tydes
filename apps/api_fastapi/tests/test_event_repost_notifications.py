"""Real social actions create durable, account-scoped host/author inbox alerts."""
from datetime import datetime, timezone
import importlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("TYDES_DATA_DIR", tempfile.mkdtemp(prefix="tydes-activity-notifications-"))

from app.core.models import SocialNotification, SocialPost, build_seed
from app.core.postgres_social import PostgresSocialRepository
from app.core.rate_limit import api_rate_limiter
from app.core.store import DemoStore
from app.main import app
from test_event_repository_sql import LocalSqlConnection


@pytest.fixture
def activity(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setattr("app.core.store.state_file_path", lambda: tmp_path / "state.json")
    data = DemoStore()
    users = {
        name: build_seed()["user"].model_copy(update={
            "id": f"activity-{name}", "email": f"{name}@example.com", "handle": name,
            "display_name": name.title(), "email_verified": True, "banned": False,
        }) for name in ("host", "guest", "other")
    }
    data.user = users["host"]
    data.posts = [SocialPost(
        id=kind, user_id=users["host"].id, author_name="Host", body=f"Our {kind}",
        post_type="general" if kind == "post" else kind,
        visibility="public", created_at=datetime.now(timezone.utc),
    ) for kind in ("post", "surf_plan", "looking_for_buddy")]
    data.comments, data.reposts, data.social_notifications = [], [], []
    data.rsvp_user_ids_by_post, data.rsvp_post_ids = {}, set()
    data.auth_accounts = {u.email: {"user": u.model_dump(mode="json")} for u in users.values()}
    blocks = {u.id: set() for u in users.values()}
    monkeypatch.setattr(data, "_blocked_user_ids_for", lambda user_id: blocks.get(user_id, set()))
    monkeypatch.setattr(data, "resolve_session_user", lambda token: users.get(token))
    monkeypatch.setattr(data, "_save_current_account_user", lambda: None)
    for module in ("app.core.store", "app.main", "app.modules.social.router"):
        monkeypatch.setattr(importlib.import_module(module), "store", data)
    api_rate_limiter.clear()
    yield SimpleNamespace(store=data, users=users, blocks=blocks,
                          client=TestClient(app, raise_server_exceptions=False))
    api_rate_limiter.clear()


def _headers(name):
    return {"Authorization": f"Bearer {name}"}


def _inbox(activity, name="host"):
    response = activity.client.get("/api/v1/social/notifications", headers=_headers(name))
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("kind", ["surf_plan", "looking_for_buddy"])
def test_join_notifies_host_once_with_real_actor_and_post_link(activity, kind):
    path = f"/api/v1/social/posts/{kind}/rsvp"
    assert activity.client.post(path, headers=_headers("guest")).status_code == 200
    items = _inbox(activity)
    assert len(items) == 1
    item = items[0]
    assert item["actor_user_id"] == activity.users["guest"].id
    assert item["actor_handle"] == "guest"
    assert item["recipient_user_id"] == activity.users["host"].id
    assert (item["type"], item["message"], item["post_id"]) == ("event", "joined your event.", kind)
    assert _inbox(activity, "other") == []
    assert _inbox(activity, "guest") == []
    read = activity.client.post("/api/v1/social/notifications/read", headers=_headers("host"),
                                json={"notification_ids": [item["id"]]})
    assert read.json()["unread_count"] == 0
    before = _inbox(activity)
    assert activity.client.post(path, headers=_headers("guest")).status_code == 200
    assert _inbox(activity) == before
    assert activity.client.get("/api/v1/social/notifications/unread-count", headers=_headers("host")).json()["unread_count"] == 0
    assert activity.client.delete(path, headers=_headers("guest")).status_code == 200
    assert _inbox(activity) == []
    assert activity.client.post(path, headers=_headers("guest")).status_code == 200
    assert len(_inbox(activity)) == 1 and _inbox(activity)[0]["read_at"] is None


@pytest.mark.parametrize("kind", ["post", "surf_plan", "looking_for_buddy"])
def test_repost_notifies_original_author_and_undo_removes_only_that_activity(activity, kind):
    path = f"/api/v1/social/posts/{kind}/reposts"
    assert activity.client.post(path, headers=_headers("guest")).status_code == 200
    item = _inbox(activity)[0]
    assert (item["type"], item["post_id"]) == ("repost", kind)
    assert item["message"] == ("reposted your post." if kind == "post" else "reposted your event.")
    activity.client.post("/api/v1/social/notifications/read", headers=_headers("host"),
                         json={"notification_ids": [item["id"]]})
    before = _inbox(activity)
    activity.client.post(path, headers=_headers("guest"))
    assert _inbox(activity) == before
    # Distinct people are separate real activity, not a single shared alert.
    activity.client.post(path, headers=_headers("other"))
    assert len(_inbox(activity)) == 2
    activity.client.delete(path, headers=_headers("guest"))
    assert [n["actor_handle"] for n in _inbox(activity)] == ["other"]
    saved = json.loads(activity.store.state_file.read_text())
    assert len(saved["social_notifications"]) == 1


def test_hosts_never_notify_themselves_or_double_count_own_join(activity):
    activity.client.post("/api/v1/social/posts/surf_plan/rsvp", headers=_headers("host"))
    activity.client.delete("/api/v1/social/posts/surf_plan/rsvp", headers=_headers("host"))
    activity.client.post("/api/v1/social/posts/post/reposts", headers=_headers("host"))
    assert _inbox(activity) == []
    assert activity.store.rsvp_user_ids_by_post["surf_plan"] == {activity.users["host"].id}


@pytest.mark.parametrize("action", ["rsvp", "reposts"])
def test_private_and_blocked_targets_cannot_be_used_to_notify_or_join(activity, action):
    post = activity.store.posts[1]
    path = f"/api/v1/social/posts/{post.id}/{action}"
    post.visibility = "followers"
    assert activity.client.post(path, headers=_headers("guest")).status_code == 404
    post.visibility = "public"
    for blocker, blocked in (("host", "guest"), ("guest", "host")):
        activity.blocks[activity.users[blocker].id].add(activity.users[blocked].id)
        assert activity.client.post(path, headers=_headers("guest")).status_code == 404
        activity.blocks[activity.users[blocker].id].clear()
    assert _inbox(activity) == []
    assert activity.store.reposts == []
    assert activity.store.rsvp_user_ids_by_post == {}


@pytest.mark.parametrize("action", ["rsvp", "reposts"])
def test_failed_json_save_rolls_back_action_and_notification(activity, monkeypatch, action):
    monkeypatch.setattr(activity.store, "_save_state", lambda: (_ for _ in ()).throw(OSError("disk unavailable")))
    path = f"/api/v1/social/posts/surf_plan/{action}"
    assert activity.client.post(path, headers=_headers("guest")).status_code == 500
    assert _inbox(activity) == []
    assert activity.store.reposts == []
    assert activity.store.rsvp_user_ids_by_post == {}


@pytest.mark.parametrize("action", ["rsvp", "reposts"])
def test_failed_json_undo_keeps_the_confirmed_action_and_alert(activity, monkeypatch, action):
    path = f"/api/v1/social/posts/surf_plan/{action}"
    assert activity.client.post(path, headers=_headers("guest")).status_code == 200
    before = _inbox(activity)
    monkeypatch.setattr(activity.store, "_save_state", lambda: (_ for _ in ()).throw(OSError("disk unavailable")))
    assert activity.client.delete(path, headers=_headers("guest")).status_code == 500
    assert _inbox(activity) == before
    if action == "rsvp":
        assert activity.users["guest"].id in activity.store.rsvp_user_ids_by_post["surf_plan"]
    else:
        assert [item.post_id for item in activity.store.reposts] == ["surf_plan"]


@pytest.fixture
def activity_sql(monkeypatch):
    connection = LocalSqlConnection()
    connection.db.executescript("""
        DROP TABLE social_reposts;
        CREATE TABLE social_reposts (user_id TEXT, post_id TEXT, created_at TEXT,
            PRIMARY KEY(user_id, post_id));
        CREATE TABLE social_notifications (id TEXT PRIMARY KEY, recipient_user_id TEXT,
            actor_user_id TEXT, payload TEXT, created_at TEXT, updated_at TEXT);
    """)
    repository = object.__new__(PostgresSocialRepository)
    monkeypatch.setattr(repository, "_connect", lambda: connection)
    monkeypatch.setattr(repository, "_jsonb", json.dumps)
    yield repository, connection
    connection.db.close()


def _notification(kind):
    return SocialNotification(id=f"notif-{kind}", recipient_user_id="host", actor_user_id="guest",
                              actor_name="Guest", type=kind, message="Real activity", post_id="event",
                              created_at=datetime.now(timezone.utc))


@pytest.mark.parametrize("kind,table", [("event", "social_rsvps"), ("repost", "social_reposts")])
def test_sql_action_and_alert_are_atomic_and_retry_preserves_read(activity_sql, kind, table):
    repository, connection = activity_sql
    action = repository.set_rsvp if kind == "event" else repository.set_repost
    item = _notification(kind)
    action("guest", "event", True, notification=item)
    saved = connection.execute("SELECT payload FROM social_notifications").fetchone()["payload"]
    saved["read_at"] = datetime.now(timezone.utc).isoformat()
    connection.execute("UPDATE social_notifications SET payload = ?", (json.dumps(saved),))
    connection.db.commit()
    action("guest", "event", True, notification=_notification(kind))
    assert connection.execute("SELECT COUNT(*) AS count FROM social_notifications").fetchone()["count"] == 1
    assert connection.execute("SELECT payload FROM social_notifications").fetchone()["payload"] == saved
    assert connection.execute(f"SELECT COUNT(*) AS count FROM {table}").fetchone()["count"] == 1
    connection.db.executescript("""
        CREATE TRIGGER fail_alert_delete BEFORE DELETE ON social_notifications
        BEGIN SELECT RAISE(ABORT, 'notification unavailable'); END;
    """)
    with pytest.raises(sqlite3.IntegrityError):
        action("guest", "event", False, notification=item)
    assert connection.execute(f"SELECT COUNT(*) AS count FROM {table}").fetchone()["count"] == 1
    connection.db.execute("DROP TRIGGER fail_alert_delete")
    action("guest", "event", False, notification=item)
    assert connection.execute("SELECT COUNT(*) AS count FROM social_notifications").fetchone()["count"] == 0
    assert connection.execute(f"SELECT COUNT(*) AS count FROM {table}").fetchone()["count"] == 0
    connection.db.executescript("""
        CREATE TRIGGER fail_alert BEFORE INSERT ON social_notifications
        BEGIN SELECT RAISE(ABORT, 'notification unavailable'); END;
    """)
    with pytest.raises(sqlite3.IntegrityError):
        action("guest", "event", True, notification=item)
    assert connection.execute(f"SELECT COUNT(*) AS count FROM {table}").fetchone()["count"] == 0

