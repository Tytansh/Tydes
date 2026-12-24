"""Actual SQL integration in an isolated test schema; never production DATABASE_URL."""
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.core.community import PostgresCommunityRepository
from app.core.models import build_seed


@pytest.fixture
def pg_room(monkeypatch):
    url = os.getenv("TYDES_TEST_POSTGRES_URL", "").strip()
    if not url:
        pytest.skip("Requires disposable CI PostgreSQL service")
    import psycopg
    from psycopg import sql
    from psycopg.rows import dict_row
    from psycopg.types.json import Jsonb
    schema = "community_test_" + uuid4().hex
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
                c.execute("CREATE TABLE social_blocks(user_id TEXT,blocked_user_id TEXT)")
            users = {name: build_seed()["user"].model_copy(update={"id": name, "email": name+"@example.com", "banned": False}) for name in ("a", "b", "c")}
            with connect() as c:
                for user in users.values():
                    c.execute("INSERT INTO auth_accounts VALUES(%s,%s)", (user.email, Jsonb(user.model_dump(mode="json"))))
            monkeypatch.setattr(PostgresCommunityRepository, "connect", lambda self: connect())
            repository = PostgresCommunityRepository("test-only")
            yield SimpleNamespace(repo=repository, users=users, connect=connect)
        finally:
            control.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def test_sql_membership_idempotency_paging_and_two_way_blocks(pg_room):
    r, users = pg_room.repo, pg_room.users
    for user in users.values():
        r.membership("uluwatu", user.id, True, email=user.email)
    assert r.membership("uluwatu", "a")["member_count"] == 3
    def send(_):
        return r.send("uluwatu", users["a"], "One message", "same")["id"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert len(set(pool.map(send, range(8)))) == 1
    r.send("uluwatu", users["b"], "Hello", "other")
    rows, more = r.page("uluwatu", "c", None, 1, set(), None)
    assert rows[0]["user_id"] == "b" and more
    assert "account_email" not in rows[0]
    before, _ = r.page("uluwatu", "c", rows[0]["sequence"], 5, set(), None)
    assert before[0]["user_id"] == "a"
    with pg_room.connect() as c:
        c.execute("INSERT INTO social_blocks VALUES('a','c')")
        c.execute("INSERT INTO social_blocks VALUES('c','b')")
    assert r.page("uluwatu", "c", None, 10, set(), None)[0] == []
    r.membership("uluwatu", "a", False, email=users["a"].email)
    with pytest.raises(HTTPException):
        r.send("uluwatu", users["a"], "No longer a member", "late")


def test_sql_media_claim_retry_rollback_and_deletion(pg_room, monkeypatch):
    from dataclasses import replace
    from app.core.media_uploads import MediaUploadLedger, UploadLimits
    from test_media_uploads import _reservation
    import app.core.media_uploads as uploads
    monkeypatch.setattr(MediaUploadLedger, '_connect', lambda self: pg_room.connect())
    ledger = MediaUploadLedger('test-only')
    monkeypatch.setattr(uploads, 'upload_ledger', ledger)
    r, user = pg_room.repo, pg_room.users['a']
    r.membership('uluwatu', user.id, True, email=user.email)
    def reserve(index):
        row = replace(_reservation(index, media_type='photo'), user_id=user.id,
            purpose='chat', scope_type='community', scope_id='uluwatu',
            storage_provider='chat_r2', status='complete', public_url='', thumbnail_public_url='')
        ledger.reserve(row, UploadLimits.from_env())
        return row.id
    identifier = reserve(1)
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(lambda _: r.send('uluwatu',user,'','same',identifier), range(8)))
    assert len({row['id'] for row in rows}) == 1
    assert rows[0]['attachment'] == {'id': identifier, 'media_type': 'photo'}
    assert ledger.get(identifier,user.id).message_id == rows[0]['id']
    with pytest.raises(HTTPException):
        r.send('uluwatu',user,'Changed','same',identifier)
    with pytest.raises(HTTPException):
        r.send('uluwatu',user,'','reuse',identifier)
    assert len(r.page('uluwatu',user.id,None,10,set(),None)[0]) == 1
    r.hide('uluwatu',user.id,rows[0]['id'])
    assert ledger.get(identifier,user.id).status == 'deletion_pending'
    # Force failure after claim, before message persistence: both must roll back.
    second = reserve(2)
    with pg_room.connect() as c:
        c.execute("ALTER TABLE community_messages ADD CONSTRAINT reject_test CHECK(text <> 'fail')")
    with pytest.raises(Exception):
        r.send('uluwatu',user,'fail','rollback',second)
    assert ledger.get(second,user.id).status == 'complete'
    assert ledger.get(second,user.id).message_id is None
    r.membership('uluwatu',user.id,False,email=user.email)
    with pytest.raises(HTTPException):
        r.send('uluwatu',user,'','left',second)
    assert ledger.get(second,user.id).status == 'complete'


def test_sql_deletion_moderation_expiry_and_account_cascade(pg_room):
    r, user = pg_room.repo, pg_room.users["a"]
    r.membership("uluwatu", user.id, True, email=user.email)
    message = r.send("uluwatu", user, "Old", "old")
    with pg_room.connect() as c:
        c.execute("UPDATE community_messages SET created_at=NOW()-INTERVAL '31 days'")
    assert r.page("uluwatu", user.id, None, 10, set(), None)[0] == []
    new = r.send("uluwatu", user, "New", "new")
    with pytest.raises(HTTPException):
        r.hide("uluwatu", "b", new["id"])
    r.hide("uluwatu", "b", new["id"], admin=True)
    assert r.get_message("uluwatu", new["id"]) is None
    with pytest.raises(HTTPException):
        r.send("uluwatu", user, "New", "new")
    # FK cascade also covers an in-flight send racing account deletion.
    with pg_room.connect() as c:
        c.execute("DELETE FROM auth_accounts WHERE email=%s", (user.email,))
    with pg_room.connect() as c:
        assert c.execute("SELECT COUNT(*) AS n FROM community_messages").fetchone()["n"] == 0
        assert c.execute("SELECT COUNT(*) AS n FROM community_memberships").fetchone()["n"] == 0
    with pytest.raises(HTTPException):
        r.send("uluwatu", user, "Deleted account", "late")
