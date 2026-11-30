"""Private chat pagination preserves source history, consent and per-user clears."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from test_direct_messages import Accounts, fixture, api, auth, _Connection
from app.core.direct_messages import DirectMessageService, PostgresDirectMessageRepository, _thread_id
from app.core.message_pagination import InboxWindow, MessageWindow


class SqlMessages:
    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        self.db.create_function("GREATEST", -1, max)
        self.calls = []
        def row(cursor, values):
            result = dict(zip((column[0] for column in cursor.description), values))
            if isinstance(result.get("attachment"), str):
                result["attachment"] = json.loads(result["attachment"])
            return result
        self.db.row_factory = row
        self.db.executescript("""
            CREATE TABLE direct_message_threads(id TEXT PRIMARY KEY,user_a TEXT,user_b TEXT,
                created_by_user_id TEXT,created_at TEXT,updated_at TEXT);
            CREATE TABLE direct_message_participants(thread_id TEXT,user_id TEXT,accepted BOOLEAN,
                declined BOOLEAN,read_sequence INTEGER,cleared_sequence INTEGER,muted BOOLEAN);
            CREATE TABLE direct_messages(id TEXT PRIMARY KEY,thread_id TEXT,sequence INTEGER,
                sender_user_id TEXT,text TEXT,client_message_id TEXT,shared_post_id TEXT,created_at TEXT,attachment TEXT);
        """)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def execute(self, query, parameters=()):
        self.calls.append((query, parameters))
        return self.db.execute(query.replace("%s", "?"), tuple(
            value.isoformat() if isinstance(value, datetime) else value for value in parameters))

    def put(self, thread):
        self.execute("INSERT INTO direct_message_threads VALUES(%s,%s,%s,%s,%s,%s)", tuple(thread[key] for key in
                     ("id", "user_a", "user_b", "created_by_user_id", "created_at", "updated_at")))
        for user_id, participant in thread["participants"].items():
            self.execute("INSERT INTO direct_message_participants VALUES(%s,%s,%s,%s,%s,%s,%s)",
                         (thread["id"], user_id, *(participant[key] for key in
                          ("accepted", "declined", "read_sequence", "cleared_sequence", "muted"))))
        for message in thread["messages"]:
            self.message(thread["id"], message)

    def message(self, thread_id, message):
        self.execute("INSERT INTO direct_messages VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                     (message["id"], thread_id, message["sequence"], message["sender_user_id"], message["text"],
                      message["client_message_id"], message.get("shared_post_id"), message["created_at"],
                      json.dumps(message["attachment"]) if message.get("attachment") else None))


def thread_record(peer="bob", count=155, *, instant=None):
    instant = instant or datetime.now(timezone.utc) - timedelta(hours=1)
    identifier = _thread_id("alice", peer)
    participant = {"accepted": True, "declined": False, "read_sequence": 0, "cleared_sequence": 0, "muted": False}
    return {"id": identifier, "user_a": min("alice", peer), "user_b": max("alice", peer),
            "created_by_user_id": "alice", "created_at": instant.isoformat(), "updated_at": instant.isoformat(),
            "participants": {"alice": deepcopy(participant), peer: deepcopy(participant)},
            "messages": [{"id": f"message_{identifier}_{index:04d}", "sender_user_id": peer,
                          "text": f"Message {index}", "created_at": instant.isoformat(),
                          "client_message_id": f"client_{index}", "shared_post_id": None, "sequence": index,
                          **({"attachment": {"id": f"media_{index}", "media_type": "photo"}} if index % 10 == 0 else {})}
                         for index in range(1, count + 1)]}


@pytest.fixture(params=["json", "sql"])
def history(request, fixture):
    accounts, repository, service = fixture
    thread = thread_record()
    sql = None
    if request.param == "sql":
        sql = SqlMessages()
        repository = object.__new__(PostgresDirectMessageRepository)
        repository.social = SimpleNamespace(_connect=lambda: sql)
        service = DirectMessageService(accounts, repository)
        sql.put(thread)
    else:
        with repository._state(True) as state:
            state["threads"][thread["id"]] = deepcopy(thread)
    yield accounts, repository, service, thread, sql
    if sql:
        sql.db.close()


def test_progressive_history_reaches_every_message_beyond_old_hundred_cap(history):
    accounts, _, service, thread, _ = history
    cursor, batches = None, []
    while True:
        page = service.history_page(accounts.users["alice"], thread["id"], cursor=cursor)
        assert page["user_id"] == "alice" and len(page["messages"]) <= 30
        batches.append(page["messages"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
    messages = [message for batch in reversed(batches) for message in batch]
    assert [message["sequence"] for message in messages] == list(range(1, 156))
    assert len({message["id"] for message in messages}) == 155
    assert batches[0][0]["sequence"] == 126 and batches[-1][0]["sequence"] == 1
    assert sum("attachment" in message for message in messages) == 15


def test_history_snapshot_excludes_new_arrivals_but_fresh_poll_includes_them(history):
    accounts, repository, service, thread, sql = history
    first = service.history_page(accounts.users["alice"], thread["id"])
    arrival = {**deepcopy(thread["messages"][-1]), "id": "new_message", "sequence": 156,
               "client_message_id": "new_client", "text": "New arrival"}
    if sql:
        sql.message(thread["id"], arrival)
    else:
        with repository._state(True) as state:
            state["threads"][thread["id"]]["messages"].append(arrival)
    older = service.history_page(accounts.users["alice"], thread["id"], cursor=first["next_cursor"])
    assert max(message["sequence"] for message in older["messages"]) == 125
    fresh = service.history_page(accounts.users["alice"], thread["id"])
    assert fresh["messages"][-1]["id"] == "new_message"


def test_old_cursor_cannot_restore_history_cleared_by_this_participant(history):
    accounts, repository, service, thread, sql = history
    first = service.history_page(accounts.users["alice"], thread["id"])
    if sql:
        sql.execute("UPDATE direct_message_participants SET cleared_sequence=%s WHERE thread_id=%s AND user_id=%s",
                    (155, thread["id"], "alice"))
    else:
        repository.clear_thread(thread["id"], "alice")
    older = service.history_page(accounts.users["alice"], thread["id"], cursor=first["next_cursor"])
    assert older["messages"] == [] and older["next_cursor"] is None and older["cleared"]
    assert len(service.history_page(accounts.users["bob"], thread["id"])["messages"]) == 30


def test_history_permissions_and_cursor_identity_are_rechecked(history):
    accounts, _, service, thread, _ = history
    first = service.history_page(accounts.users["alice"], thread["id"])
    with pytest.raises(HTTPException) as caught:
        service.history_page(accounts.users["carol"], thread["id"])
    assert caught.value.status_code == 404
    with pytest.raises(ValueError):
        service.history_page(accounts.users["bob"], thread["id"], cursor=first["next_cursor"])
    with pytest.raises(ValueError):
        service.history_page(accounts.users["alice"], "different_thread", cursor=first["next_cursor"])
    accounts.relationships["bob"]["blocked_user_ids"] = ["alice"]
    with pytest.raises(HTTPException) as caught:
        service.history_page(accounts.users["alice"], thread["id"], cursor=first["next_cursor"])
    assert caught.value.status_code == 404


def test_postgres_history_fetches_only_page_plus_lookahead_without_all_message_loading(history):
    accounts, _, service, thread, sql = history
    if not sql:
        pytest.skip("SQL-specific bound assertion")
    sql.calls.clear()
    service.history_page(accounts.users["alice"], thread["id"], limit=25)
    bodies = [(query, params) for query, params in sql.calls if query.startswith("SELECT * FROM direct_messages")]
    assert len(bodies) == 1
    assert "sequence>" in bodies[0][0] and "sequence<=" in bodies[0][0] and "LIMIT %s" in bodies[0][0]
    assert bodies[0][1][-1] == 26


def seed_inbox(accounts, repository, count=135):
    threads = []
    for index in range(count):
        peer_id = f"peer_{index:03d}"
        accounts.users[peer_id] = accounts.users["bob"].model_copy(update={"id": peer_id, "handle": peer_id})
        accounts.relationships[peer_id] = {"blocked_user_ids": [], "followed_user_ids": []}
        threads.append(thread_record(peer_id, count=1))
    with repository._state(True) as state:
        state["threads"] = {thread["id"]: thread for thread in threads}
    return threads


def test_inbox_has_progressive_access_past_old_hundred_thread_cap(fixture):
    accounts, repository, service = fixture
    threads = seed_inbox(accounts, repository)
    # Same update timestamp exercises the immutable thread-ID tie break.
    instant = threads[0]["updated_at"]
    with repository._state(True) as state:
        for thread in state["threads"].values():
            thread["updated_at"] = instant
    cursor, found = None, []
    while True:
        page = service.inbox_page(accounts.users["alice"], cursor=cursor)
        assert len(page["threads"]) <= 25 and page["user_id"] == "alice"
        assert all("messages" not in thread for thread in page["threads"])
        found.extend(thread["id"] for thread in page["threads"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert found == sorted((thread["id"] for thread in threads), reverse=True)
    assert len(set(found)) == 135


def test_inbox_filters_blocked_banned_declined_and_cleared_before_page_limit(fixture):
    accounts, repository, service = fixture
    threads = seed_inbox(accounts, repository, 40)
    for index in range(10):
        accounts.users[f"peer_{index:03d}"] = accounts.users[f"peer_{index:03d}"].model_copy(update={"banned": True})
    accounts.relationships["alice"]["blocked_user_ids"] = [f"peer_{index:03d}" for index in range(10, 20)]
    with repository._state(True) as state:
        for index, thread in enumerate(threads[20:30], start=20):
            state["threads"][thread["id"]]["participants"]["alice"]["declined"] = True
        state["threads"][threads[30]["id"]]["participants"]["alice"]["cleared_sequence"] = 1
        state["threads"][threads[31]["id"]]["participants"]["alice"]["accepted"] = False
    page = service.inbox_page(accounts.users["alice"])
    assert len(page["threads"]) == 9 and page["next_cursor"] is None
    request = next(thread for thread in page["threads"] if thread["id"] == threads[31]["id"])
    assert request["request_accepted"] is False


def test_postgres_inbox_cursor_filters_and_permissions_precede_bound_limit():
    connection = _Connection()
    repository = object.__new__(PostgresDirectMessageRepository)
    repository.social = SimpleNamespace(_connect=lambda: connection)
    instant = datetime.now(timezone.utc)
    assert repository.list_thread_page("alice", window=InboxWindow(instant, instant, "last_thread"), limit=26) == []
    assert len(connection.calls) == 1
    query, parameters = connection.calls[0]
    assert "t.updated_at<=%s" in query and "(t.updated_at,t.id)<(%s,%s)" in query
    assert query.index("social_blocks") < query.rindex("LIMIT %s")
    assert "ORDER BY t.updated_at DESC,t.id DESC LIMIT %s" in query
    assert parameters == ("alice",) * 5 + (instant, instant, "last_thread", 26)


def test_new_message_routes_require_auth_validate_cursors_and_keep_small_initial_pages(api, fixture):
    client, accounts, _ = api
    _, repository, _ = fixture
    thread = thread_record()
    with repository._state(True) as state:
        state["threads"][thread["id"]] = thread
    path = f"/api/v1/messages/threads/{thread['id']}/messages/page"
    assert client.get(path).status_code == 401
    response = client.get(path, headers=auth("alice"))
    assert response.status_code == 200 and len(response.json()["messages"]) == 30
    assert response.headers["cache-control"] == "private, no-store"
    assert client.get(path, headers=auth("carol")).status_code == 404
    assert client.get(path, headers=auth("alice"), params={"cursor": "invalid"}).status_code == 400
    assert client.get(path, headers=auth("alice"), params={"limit": 51}).status_code == 422
    inbox = client.get("/api/v1/messages/threads/page", headers=auth("alice"))
    assert inbox.status_code == 200 and inbox.json()["threads"][0]["id"] == thread["id"]
    assert client.get("/api/v1/messages/threads/page", headers=auth("alice"), params={"cursor": "invalid"}).status_code == 400


def test_ensure_and_mute_responses_do_not_reintroduce_hundred_message_preload(fixture):
    accounts, repository, service = fixture
    thread = thread_record()
    with repository._state(True) as state:
        state["threads"][thread["id"]] = thread
    ensured = service.create_thread(accounts.users["alice"], "bob")
    muted = service.set_muted(accounts.users["alice"], thread["id"], True)
    for response in (ensured, muted):
        assert len(response["messages"]) == 30 and response["next_cursor"]
        assert response["messages"][0]["sequence"] == 126
        older = service.history_page(accounts.users["alice"], thread["id"], cursor=response["next_cursor"])
        assert older["messages"][-1]["sequence"] == 125
