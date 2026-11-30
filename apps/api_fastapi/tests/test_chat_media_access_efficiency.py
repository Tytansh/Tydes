"""Private media reads authorize once, without loading full DM histories."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.core import chat_media, direct_messages
from app.core.direct_messages import (
    DirectMessageService, JsonDirectMessageRepository, PostgresDirectMessageRepository,
)
from test_chat_media import fixture, upload
from test_direct_messages import Accounts


# The shared fake-provider fixture replaces these hooks for protocol-only tests.
# This module deliberately restores real authorization for end-to-end checks.
_authorize_context = chat_media.authorize_context
_message_exists = chat_media._message_exists


class _Rows:
    def __init__(self, value):
        self.value = value

    def fetchone(self):
        return self.value

    def fetchall(self):
        return self.value


class _MediaConnection:
    def __init__(self):
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, sql, parameters):
        self.calls.append((sql, parameters))
        if "SELECT t.id, t.user_a, t.user_b" in sql:
            assert parameters[0] == "thread"
            return _Rows({"id": "thread", "user_a": "alice", "user_b": "bob"}
                         if parameters[1] in {"alice", "bob"} else None)
        if "SELECT user_id, accepted, declined" in sql:
            assert parameters == ("thread",)
            return _Rows([{"user_id": user, "accepted": True, "declined": False}
                          for user in ("alice", "bob")])
        if "SELECT EXISTS" in sql:
            assert parameters == ("thread", "bob", "message", "attachment")
            return _Rows({"present": True})
        pytest.fail("Media authorization must not query history or unread counts")


def test_postgres_media_context_needs_two_metadata_queries_and_one_membership_query():
    connection = _MediaConnection()
    repository = object.__new__(PostgresDirectMessageRepository)
    repository.social = SimpleNamespace(_connect=lambda: connection)
    accounts = Accounts()
    service = DirectMessageService(accounts, repository)
    context, peer = service.authorize_media(accounts.users["bob"], "thread")
    assert peer.id == "alice"
    assert set(context) == {"id", "user_a", "user_b", "participants"}
    assert len(connection.calls) == 2
    assert repository.attachment_message_exists("thread", "bob", "message", "attachment")
    assert len(connection.calls) == 3
    assert not any("COUNT(*)" in sql or "SELECT * FROM direct_messages" in sql
                   for sql, _ in connection.calls)
    connection.calls.clear()
    assert repository.get_media_context("thread", "carol") is None
    assert len(connection.calls) == 1


@pytest.fixture
def authorized_attachment(fixture, tmp_path, monkeypatch):
    owner, ledger, _, _ = fixture
    accounts = Accounts()
    repository = JsonDirectMessageRepository(tmp_path / "messages.json")
    service = DirectMessageService(accounts, repository)
    thread = repository.ensure_thread("alice", "bob", True)["id"]
    identifier = upload(fixture, scope=thread)["id"]
    chat_media.complete(owner, identifier)
    message = repository.send(thread, "alice", "A private photo", "client", None, 100,
                              attachment={"id": identifier, "media_type": "photo"})
    ledger.claim_chat_media(owner.id, "direct", thread, [identifier], message["id"], "client")
    monkeypatch.setattr(chat_media, "authorize_context", _authorize_context)
    monkeypatch.setattr(chat_media, "_message_exists", _message_exists)
    monkeypatch.setattr(direct_messages, "get_direct_message_service", lambda: service)
    return accounts, repository, service, thread, identifier


def test_access_authorizes_once_each_request_and_never_loads_history(authorized_attachment, monkeypatch):
    accounts, repository, service, thread, identifier = authorized_attachment
    reads = []
    original = repository.get_media_context

    def metadata(scope, user):
        reads.append((scope, user))
        return original(scope, user)

    monkeypatch.setattr(repository, "get_media_context", metadata)
    monkeypatch.setattr(repository, "get_thread", lambda *_: pytest.fail("No history on media reads"))
    monkeypatch.setattr(service, "attachment_message_exists",
                        lambda *_: pytest.fail("No repeated service authorization"))
    for count in (1, 2):
        result = chat_media.access(accounts.users["bob"], identifier, "direct", thread)
        assert result["id"] == identifier and result["expires_at"]
        assert reads == [(thread, "bob")] * count
    # Membership metadata is detached from durable state, not a mutable cache.
    context = original(thread, "bob")
    assert "messages" not in context
    context["participants"]["bob"]["accepted"] = False
    assert original(thread, "bob")["participants"]["bob"]["accepted"] is True


@pytest.mark.parametrize("restriction", [
    "unverified", "banned", "peer_banned", "sender_blocks", "recipient_blocks",
    "unaccepted", "declined", "cleared", "deleted_message", "third_account",
])
def test_metadata_only_access_still_checks_all_private_boundaries(authorized_attachment, restriction):
    accounts, repository, _, thread, identifier = authorized_attachment
    user = accounts.users["bob"]
    if restriction == "unverified":
        user = user.model_copy(update={"email_verified": False})
    elif restriction == "banned":
        user = user.model_copy(update={"banned": True})
    elif restriction == "peer_banned":
        accounts.users["alice"] = accounts.users["alice"].model_copy(update={"banned": True})
    elif restriction == "sender_blocks":
        accounts.relationships["alice"]["blocked_user_ids"].append("bob")
    elif restriction == "recipient_blocks":
        accounts.relationships["bob"]["blocked_user_ids"].append("alice")
    elif restriction == "unaccepted":
        repository.set_request(thread, "bob", False, None)
    elif restriction == "declined":
        repository.set_request(thread, "alice", None, True)
    elif restriction == "cleared":
        repository.clear_thread(thread, "bob")
    elif restriction == "deleted_message":
        with repository._state(True) as state:
            state["threads"][thread]["messages"] = []
    elif restriction == "third_account":
        user = accounts.users["carol"]
    with pytest.raises(HTTPException) as error:
        chat_media.access(user, identifier, "direct", thread)
    assert error.value.status_code in {403, 404}


def test_access_rechecks_changed_consent_instead_of_caching_authorization(authorized_attachment):
    accounts, repository, _, thread, identifier = authorized_attachment
    user = accounts.users["bob"]
    assert chat_media.access(user, identifier, "direct", thread)["id"] == identifier
    repository.set_request(thread, "bob", None, True)
    with pytest.raises(HTTPException) as error:
        chat_media.access(user, identifier, "direct", thread)
    assert error.value.status_code == 403


def test_event_access_retains_sender_specific_second_authorization(fixture, monkeypatch):
    user, ledger, _, _ = fixture
    identifier = upload(fixture)["id"]
    chat_media.complete(user, identifier)
    row = ledger.get(identifier, user.id)
    # Match a durable event binding without contacting any actual event service.
    from dataclasses import replace
    ledger.memory._memory[identifier] = replace(row, scope_type="event", scope_id="event")
    ledger.claim_chat_media(user.id, "event", "event", [identifier], "message", "retry")
    calls = []
    monkeypatch.setattr(chat_media, "authorize_context", lambda *args, **kwargs: calls.append((args, kwargs)))
    assert chat_media.access(user, identifier, "event", "event")["id"] == identifier
    assert len(calls) == 2
    assert calls[0] == ((user, "event", "event"), {})
    assert calls[1] == ((user, "event", "event"), {"sender_user_id": user.id})
