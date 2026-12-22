"""Community consent, isolation, moderation and bounded storage. No real messages."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import importlib
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("TYDES_DATA_DIR", tempfile.mkdtemp(prefix="tydes-community-"))

from app.core.community import CommunityService, JsonCommunityRepository, guide, get_community_service
from app.core.models import build_seed
from app.core.rate_limit import api_rate_limiter
from app.core.store import DemoStore
from app.main import app


@pytest.fixture
def room(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("TYDES_ADMIN_EMAILS", "host@example.com")
    monkeypatch.setattr("app.core.store.state_file_path", lambda: tmp_path / "state.json")
    data = DemoStore()
    users = {name: build_seed()["user"].model_copy(update={
        "id": "community-" + name, "email": name + "@example.com", "handle": name,
        "email_verified": name != "unverified", "banned": False,
    }) for name in ("host", "guest", "other", "unverified")}
    data.auth_accounts = {u.email: {"user": u.model_dump(mode="json")} for u in users.values()}
    blocks = {u.id: set() for u in users.values()}
    monkeypatch.setattr(data, "get_auth_user_by_id", lambda uid: next((u for u in users.values() if u.id == uid), None))
    monkeypatch.setattr(data, "_blocked_user_ids_for", lambda uid: blocks[uid])
    monkeypatch.setattr(data, "resolve_session_user", lambda token: users.get(token))
    monkeypatch.setattr(importlib.import_module("app.core.store"), "store", data)
    monkeypatch.setattr(importlib.import_module("app.main"), "store", data)
    monkeypatch.setattr(importlib.import_module("app.modules.admin.router"), "store", data)
    repository = JsonCommunityRepository(tmp_path / "community.json")
    service = CommunityService(data, repository)
    app.dependency_overrides[get_community_service] = lambda: service
    api_rate_limiter.clear()
    yield SimpleNamespace(client=TestClient(app, raise_server_exceptions=False), service=service,
                          repo=repository, users=users, store=data, blocks=blocks)
    app.dependency_overrides.pop(get_community_service, None)
    api_rate_limiter.clear()


def request(room, method, suffix="", user="host", **kwargs):
    return room.client.request(method, "/api/v1/community/rooms/uluwatu" + suffix,
        headers={"Authorization": "Bearer " + user}, **kwargs)


def join(room, user="host"):
    return request(room, "POST", "/join", user, json={"accept_rules": True})


def send(room, user="host", text="Hello Uluwatu", key="message_1"):
    return request(room, "POST", "/messages", user, json={"text": text, "client_message_id": key})


def test_authenticated_verified_and_explicit_consent(room):
    assert room.client.get("/api/v1/community/guide").status_code == 401
    assert request(room, "GET", user="unverified").status_code == 403
    assert request(room, "GET").json()["joined"] is False
    assert request(room, "GET", "/messages").status_code == 403
    assert send(room).status_code == 403
    assert request(room, "POST", "/join", json={"accept_rules": False}).status_code == 422
    assert request(room, "POST", "/join", json={"accept_rules": True, "user_id": "other"}).status_code == 422
    response = join(room)
    assert response.status_code == 200
    assert response.json()["member_count"] == 1
    assert join(room).json()["member_count"] == 1
    assert request(room, "GET").headers["cache-control"] == "private, no-store"
    assert room.client.get("/api/v1/community/rooms/siargao", headers={"Authorization": "Bearer host"}).status_code == 404


def test_idempotency_membership_and_private_payload(room):
    join(room)
    first = send(room).json()["message"]
    assert send(room).json()["message"]["id"] == first["id"]
    assert send(room, text="Different content").status_code == 409
    join(room, "guest")
    assert send(room, "guest").json()["message"]["id"] != first["id"]
    page = request(room, "GET", "/messages").json()
    assert len(page["messages"]) == 2
    assert "email" not in json.dumps(page)
    assert page["messages"][0]["author_handle"] == "host"
    assert request(room, "POST", "/leave").json()["joined"] is False
    assert request(room, "GET", "/messages").status_code == 403
    assert send(room, key="after_leave").status_code == 403
    assert request(room, "GET", user="guest").json()["member_count"] == 1
    assert join(room).json()["member_count"] == 2
    assert len(request(room, "GET", "/messages").json()["messages"]) == 2


def test_pagination_ownership_blocking_and_reports(room):
    join(room); join(room, "guest")
    for i in range(5):
        assert send(room, key=f"page_{i}").status_code == 200
    latest = request(room, "GET", "/messages?limit=2").json()
    assert [m["sequence"] for m in latest["messages"]] == [4, 5]
    older = request(room, "GET", f"/messages?limit=2&before={latest['next_before']}").json()
    assert [m["sequence"] for m in older["messages"]] == [2, 3]
    assert request(room, "GET", "/messages?limit=100").status_code == 422
    message = latest["messages"][0]["id"]
    assert request(room, "DELETE", f"/messages/{message}", "guest").status_code == 404
    assert request(room, "POST", f"/messages/{message}/report", "other", json={"reason": "Spam"}).status_code == 403
    assert request(room, "POST", f"/messages/{message}/report", "guest", json={"reason": "   "}).status_code == 422
    assert request(room, "POST", f"/messages/{message}/report", "guest", json={"reason": "Spam"}).status_code == 200
    assert room.store.social_reports[0].reporter_user_id == room.users["guest"].id
    room.blocks[room.users["guest"].id].add(room.users["host"].id)
    assert request(room, "GET", "/messages", "guest").json()["messages"] == []
    room.blocks[room.users["guest"].id].clear()
    assert request(room, "DELETE", f"/messages/{message}").status_code == 200
    assert message not in [m["id"] for m in request(room, "GET", "/messages").json()["messages"]]
    assert room.repo.get_message("uluwatu", message) is None


def test_validation_and_rate_limits(room):
    join(room)
    for text in ("   ", "a" * 601):
        assert send(room, text=text).status_code == 422
    assert send(room, key="bad/key").status_code == 422
    for i in range(20):
        assert send(room, key=f"rate_{i}").status_code == 200
    assert send(room, key="rate_extra").status_code == 429


def test_admin_queue_can_review_and_remove_community_content(room):
    join(room, "guest"); join(room, "other")
    message = send(room, "guest").json()["message"]["id"]
    request(room, "POST", f"/messages/{message}/report", "other", json={"reason": "Please review"})
    queue = room.client.get("/api/v1/admin/dashboard/reports", headers={"Authorization": "Bearer host"})
    assert queue.status_code == 200
    report = next(r for r in queue.json()["reports"] if r["target_id"] == message)
    assert report["target_preview"] == "Hello Uluwatu"
    assert report["reported_user_id"] == room.users["guest"].id
    assert room.client.get("/api/v1/admin/dashboard/reports", headers={"Authorization": "Bearer guest"}).status_code == 403


def test_json_two_way_blocks_hide_room_messages(room):
    from app.core.direct_messages import JsonDirectMessageRepository
    join(room); join(room, "guest")
    send(room)
    blocks = JsonDirectMessageRepository(room.repo.path.with_name("direct_messages.json"))
    blocks.set_block(room.users["host"].id, room.users["guest"].id, True)
    assert request(room, "GET", "/messages", "guest").json()["messages"] == []


def test_moderator_authorization(room):
    join(room, "guest")
    message = send(room, "guest").json()["message"]["id"]
    path = f"/api/v1/community/admin/rooms/uluwatu/messages/{message}"
    assert room.client.delete(path, headers={"Authorization": "Bearer guest"}).status_code == 403
    assert room.client.delete(path, headers={"Authorization": "Bearer host"}).status_code == 200
    assert request(room, "GET", "/messages", "guest").json()["messages"] == []


def test_atomic_duplicate_sends_retention_and_account_erasure(room):
    user = room.users["host"]
    room.repo.membership("uluwatu", user.id, True)
    # Distinct repository instances exercise the process file lock too.
    def write(_):
        repo = JsonCommunityRepository(room.repo.path)
        return repo.send("uluwatu", user, "Once", "same")["id"]
    with ThreadPoolExecutor(max_workers=6) as pool:
        assert len(set(pool.map(write, range(12)))) == 1
    with room.repo.state(write=True) as state:
        state["rooms"]["uluwatu"]["messages"][0]["created_at"] = (datetime.now(timezone.utc)-timedelta(days=31)).isoformat()
    assert room.service.page("uluwatu", user, None, 30)["messages"] == []
    room.repo.send("uluwatu", user, "New", "new")
    with room.repo.state() as state:
        assert len(state["rooms"]["uluwatu"]["messages"]) == 1
    room.repo.delete_user(user.id)
    with room.repo.state() as state:
        assert state["rooms"]["uluwatu"]["messages"] == []
        assert state["rooms"]["uluwatu"]["members"] == []
        assert user.id not in state["deleted"]
    with pytest.raises(HTTPException):
        room.repo.send("uluwatu", user, "Late send", "late")
    with pytest.raises(HTTPException):
        room.repo.membership("uluwatu", user.id, True)


def test_guide_sources_dates_and_location_caveats():
    data = guide()
    assert data["area"] == "Uluwatu" and data["timezone"] == "Asia/Makassar"
    for row in data["venues"] + data["explore"]:
        assert row["source_url"].startswith("https://")
        assert row["verification"]
    mexicola = next(v for v in data["venues"] if v["id"] == "mexicola")
    assert mexicola["nights"] == []
    assert "unconfirmed" in mexicola["verification"]
    assert mexicola["recommended_days"] == [1, 4, 5, 6]
    hostels = {v["id"]: v for v in data["venues"] if v["category"] == "Hostel"}
    assert set(hostels) == {
        "lay-day", "mad-monkey", "lazy-lama", "rapture-padang-padang", "dreamsea-uluwatu"
    }
    assert hostels["dreamsea-uluwatu"]["stay_style"] == "Cliffside surf stay"
    assert hostels["rapture-padang-padang"]["nights"] == []
    assert len({v["id"] for v in data["venues"]}) == len(data["venues"])
    for venue in data["venues"]:
        if "recommended_days" in venue:
            assert venue["category"] == "Nightlife"
            assert all(day in range(1, 8) for day in venue["recommended_days"])
    assert all("Uluwatu" not in row["area"] for row in data["explore"])
    assert next(v for v in data["explore"] if v["id"] == "blue-lagoon")["kind"] == "Viewpoint only"
