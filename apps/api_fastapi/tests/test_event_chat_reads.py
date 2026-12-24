from datetime import datetime, timedelta, timezone

from app.core.models import EventChatMessage, SocialNotification
from test_event_chat_controls import room, _headers  # noqa: F401


def seed(room):
    now = datetime.now(timezone.utc)
    room.store.event_chat_messages = [EventChatMessage(
        id=f"message-{i}", post_id=room.post.id, user_id=room.users["host"].id,
        author_name="Host", text="Private fixture", created_at=now + timedelta(seconds=i),
    ) for i in range(2)]
    room.store.social_notifications = [SocialNotification(
        id=f"notice-{name}-{i}", recipient_user_id=room.users[name].id,
        actor_user_id=room.users["host"].id, actor_name="Host", type="message",
        message="sent a message in an event chat", post_id=room.post.id,
        source_message_id=f"message-{i}", created_at=now + timedelta(seconds=i),
    ) for name in ("guest", "other") for i in range(2)]


def read(room, name="guest", identifier="message-1", **extra):
    return room.client.post(f"/api/v1/social/posts/{room.post.id}/chat/read",
        headers=_headers(name), json={"last_message_id": identifier, **extra})


def test_read_is_private_durable_account_scoped_and_monotonic(room):
    seed(room)
    response = read(room)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    assert response.json()["user_id"] == room.users["guest"].id
    assert all(n.read_at is not None for n in room.store.social_notifications
               if n.recipient_user_id == room.users["guest"].id)
    assert all(n.read_at is None for n in room.store.social_notifications
               if n.recipient_user_id == room.users["other"].id)
    assert read(room, identifier="message-0").status_code == 200
    owner = room.users["guest"].id
    assert room.store.event_chat_reads[owner][room.post.id][1] == "message-1"
    room.store.event_chat_reads = {}
    with room.store.request_user_context(room.users["guest"]):
        room.store._load_state()
    assert room.store.event_chat_reads[owner][room.post.id][1] == "message-1"


def test_read_rejects_nonmembers_left_blocked_unverified_and_forged_account(room):
    seed(room)
    assert read(room, name="outsider").status_code == 403
    assert read(room, recipient_user_id=room.users["other"].id).status_code == 422
    room.users["guest"].email_verified = False
    assert read(room).status_code == 403
    room.users["guest"].email_verified = True
    room.client.post(f"/api/v1/social/posts/{room.post.id}/chat/leave", headers=_headers("guest"))
    assert read(room).status_code == 403
    room.client.post(f"/api/v1/social/posts/{room.post.id}/chat/join", headers=_headers("guest"))
    room.blocks[room.users["host"].id].add(room.users["guest"].id)
    assert read(room).status_code == 403


def test_read_cannot_claim_unknown_or_other_room_message(room):
    seed(room)
    assert read(room, identifier="missing").status_code == 404
    room.store.event_chat_messages[1].post_id = "another-event"
    assert read(room).status_code == 404
    assert room.store.event_chat_reads == {}


def test_failed_read_persistence_rolls_back_without_marking_notices(room, monkeypatch):
    seed(room)
    monkeypatch.setattr(room.store, "_save_state", lambda: (_ for _ in ()).throw(OSError("fixture failure")))
    assert read(room).status_code == 500
    assert room.store.event_chat_reads == {}
    assert all(n.read_at is None for n in room.store.social_notifications)


def test_deleting_event_removes_its_local_read_markers(room):
    seed(room)
    assert read(room).status_code == 200
    with room.store.request_user_context(room.users["host"]):
        room.store.delete_post(room.post.id, room.users["host"].id)
    assert room.store.event_chat_reads == {}
