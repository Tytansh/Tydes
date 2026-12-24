"""Opt-in community rooms with member-only media. No room-wide push grants."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import tempfile
from threading import RLock

from fastapi import HTTPException

from app.core.database import database_connection
from app.core.direct_messages import JsonDirectMessageRepository

ROOMS = {"uluwatu": {"id": "uluwatu", "name": "Uluwatu", "region": "Bali",
    "description": "Meet local surfers and travellers. Make plans, not spam.",
    "rules_version": "1", "retention_days": 30}}


def room_metadata(room_id: str) -> dict:
    if room_id not in ROOMS:
        raise HTTPException(404, "Community not found.")
    return dict(ROOMS[room_id])


@lru_cache(maxsize=1)
def _guide_base() -> dict:
    return json.loads((Path(__file__).parents[1] / "data" / "community_guide.json").read_text())


def guide() -> dict:
    from app.core.community_lineups import apply_lineups
    return apply_lineups(_guide_base())


def message_id(room_id: str, user_id: str, client_id: str) -> str:
    return "community_" + hashlib.sha256(f"{room_id}\0{user_id}\0{client_id}".encode()).hexdigest()[:32]


def _claim_attachment(room_id, user, attachment_id, identifier, client_id, connection=None):
    if attachment_id is None:
        return None
    from app.core.media_uploads import upload_ledger
    try:
        row = upload_ledger.claim_chat_media(user.id, "community", room_id,
            [attachment_id], identifier, client_id, connection=connection)[0]
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    return {"id": row.id, "media_type": row.media_type}


def _cleanup_attachments(room_id, rows, connection=None):
    identifiers = [row["id"] for row in rows if row.get("attachment")]
    if identifiers:
        from app.core.media_uploads import upload_ledger
        upload_ledger.queue_chat_message_deletion("community", room_id, identifiers, connection=connection)


class JsonCommunityRepository:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = RLock()

    @contextmanager
    def state(self, write=False):
        import fcntl
        with self.lock, self.path.with_suffix(".lock").open("a+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                data = json.loads(self.path.read_text()) if self.path.exists() else {"rooms": {}, "deleted": []}
                yield data
                if write:
                    name = None
                    try:
                        with tempfile.NamedTemporaryFile(mode="w", dir=self.path.parent, delete=False) as handle:
                            name = handle.name
                            json.dump(data, handle, ensure_ascii=False)
                            handle.flush()
                            os.fsync(handle.fileno())
                        os.replace(name, self.path)
                        name = None
                    finally:
                        if name is not None:
                            Path(name).unlink(missing_ok=True)
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def _room(self, data, room_id, user_id):
        if hashlib.sha256(user_id.encode()).hexdigest() in data["deleted"]:
            raise HTTPException(403, "Account unavailable.")
        return data["rooms"].setdefault(room_id, {"members": [], "messages": [], "sequence": 0})

    def membership(self, room_id, user_id, joined=None):
        with self.state(write=joined is not None) as data:
            room = self._room(data, room_id, user_id)
            if joined is True and user_id not in room["members"]:
                room["members"].append(user_id)
            if joined is False:
                room["members"] = [item for item in room["members"] if item != user_id]
            return {"joined": user_id in room["members"], "member_count": len(room["members"])}

    def page(self, room_id, user_id, before, limit, blocked, author_lookup):
        with self.state() as data:
            room = self._room(data, room_id, user_id)
            if user_id not in room["members"]:
                raise HTTPException(403, "Join this community to read messages.")
            cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
            authors = {}
            rows = []
            for row in reversed(room["messages"]):
                if (row["created_at"] < cutoff or row.get("hidden") or row["user_id"] in blocked
                        or (before is not None and row["sequence"] >= before)):
                    continue
                if row["user_id"] not in authors:
                    authors[row["user_id"]] = author_lookup(row["user_id"])
                author = authors[row["user_id"]]
                if author is None or author.banned:
                    continue
                rows.append({**row, "author_name": author.display_name, "author_handle": author.handle,
                             "author_avatar_url": author.avatar_url})
                if len(rows) > limit:
                    break
            return rows[:limit], len(rows) > limit

    def send(self, room_id, user, text, client_id, attachment_id=None):
        with self.state(write=True) as data:
            room = self._room(data, room_id, user.id)
            if user.id not in room["members"]:
                raise HTTPException(403, "Join this community before posting.")
            identifier = message_id(room_id, user.id, client_id)
            previous = next((m for m in room["messages"] if m["id"] == identifier), None)
            if previous is not None:
                if (previous["text"] != text or previous.get("hidden")
                        or (previous.get("attachment") or {}).get("id") != attachment_id):
                    raise HTTPException(409, "This message ID was already used.")
                return previous
            attachment = _claim_attachment(room_id, user, attachment_id, identifier, client_id)
            room["sequence"] += 1
            row = {"id": identifier, "sequence": room["sequence"], "user_id": user.id,
                   "text": text, "attachment": attachment,
                   "created_at": datetime.now(timezone.utc).isoformat()}
            room["messages"].append(row)
            cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
            retained = [m for m in room["messages"] if m["created_at"] >= cutoff][-1000:]
            keep = {m["id"] for m in retained}
            removed = [m for m in room["messages"] if m["id"] not in keep]
            room["messages"] = retained
        _cleanup_attachments(room_id, removed)
        return row

    def get_message(self, room_id, identifier):
        with self.state() as data:
            return next((dict(m) for m in data["rooms"].get(room_id, {}).get("messages", []) if m["id"] == identifier and not m.get("hidden")), None)

    def hide(self, room_id, user_id, identifier, admin=False):
        with self.state(write=True) as data:
            row = next((m for m in data["rooms"].get(room_id, {}).get("messages", []) if m["id"] == identifier), None)
            if row is None or (not admin and row["user_id"] != user_id):
                raise HTTPException(404, "Message not found.")
            row.update(text="", hidden=True)
        _cleanup_attachments(room_id, [row])

    def delete_user(self, user_id):
        with self.state(write=True) as data:
            marker = hashlib.sha256(user_id.encode()).hexdigest()
            if marker not in data["deleted"]:
                data["deleted"].append(marker)
            for room in data["rooms"].values():
                room["members"] = [item for item in room["members"] if item != user_id]
                room["messages"] = [m for m in room["messages"] if m["user_id"] != user_id]


class PostgresCommunityRepository:
    def __init__(self, database_url):
        self.database_url = database_url
        with self.connect() as c:
            # Multiple API workers may discover the new schema simultaneously.
            c.execute("SELECT pg_advisory_xact_lock(812740231)")
            c.execute("""CREATE TABLE IF NOT EXISTS community_memberships (
                room_id TEXT NOT NULL, user_id TEXT NOT NULL,
                account_email TEXT NOT NULL REFERENCES auth_accounts(email) ON DELETE CASCADE,
                joined BOOLEAN NOT NULL DEFAULT TRUE, rules_version TEXT NOT NULL DEFAULT '1',
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), PRIMARY KEY(room_id,user_id))""")
            c.execute("""CREATE TABLE IF NOT EXISTS community_messages (
                sequence BIGSERIAL PRIMARY KEY, id TEXT UNIQUE NOT NULL, room_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                account_email TEXT NOT NULL REFERENCES auth_accounts(email) ON DELETE CASCADE,
                text TEXT NOT NULL CHECK (char_length(text)<=600), hidden BOOLEAN NOT NULL DEFAULT FALSE,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""")
            c.execute("CREATE INDEX IF NOT EXISTS community_room_sequence_idx ON community_messages(room_id,sequence DESC)")
            c.execute("CREATE INDEX IF NOT EXISTS community_joined_room_idx ON community_memberships(room_id) WHERE joined")
            c.execute("CREATE INDEX IF NOT EXISTS community_message_user_idx ON community_messages(user_id)")
            c.execute("ALTER TABLE community_messages ADD COLUMN IF NOT EXISTS attachment JSONB")

    def connect(self):
        return database_connection(self.database_url, autocommit=False)

    def membership(self, room_id, user_id, joined=None, email=None):
        with self.connect() as c:
            if joined is not None:
                c.execute("""INSERT INTO community_memberships(room_id,user_id,account_email,joined)
                    VALUES (%s,%s,%s,%s) ON CONFLICT(room_id,user_id)
                    DO UPDATE SET joined=EXCLUDED.joined,updated_at=NOW()""", (room_id,user_id,email,joined))
            row = c.execute("SELECT joined FROM community_memberships WHERE room_id=%s AND user_id=%s", (room_id,user_id)).fetchone()
            count = c.execute("SELECT COUNT(*) AS count FROM community_memberships WHERE room_id=%s AND joined", (room_id,)).fetchone()
            return {"joined": bool(row and row["joined"]), "member_count": int(count["count"])}

    def _require_member(self, c, room_id, user_id):
        row = c.execute("SELECT joined FROM community_memberships WHERE room_id=%s AND user_id=%s FOR UPDATE", (room_id,user_id)).fetchone()
        if row is None or not row["joined"]:
            raise HTTPException(403, "Join this community first.")

    def page(self, room_id, user_id, before, limit, blocked, author_lookup):
        with self.connect() as c:
            self._require_member(c,room_id,user_id)
            rows = c.execute("""SELECT m.id,m.sequence,m.user_id,m.text,m.attachment,m.created_at,
                a.user_payload->>'display_name' AS author_name,
                a.user_payload->>'handle' AS author_handle,
                a.user_payload->>'avatar_url' AS author_avatar_url
                FROM community_messages m JOIN auth_accounts a ON a.email=m.account_email
                WHERE m.room_id=%s AND NOT m.hidden AND m.created_at>=NOW()-INTERVAL '30 days'
                AND (%s::bigint IS NULL OR m.sequence<%s)
                AND NOT COALESCE((a.user_payload->>'banned')::boolean,FALSE)
                AND NOT EXISTS (SELECT 1 FROM social_blocks b WHERE
                    (b.user_id=%s AND b.blocked_user_id=m.user_id) OR
                    (b.blocked_user_id=%s AND b.user_id=m.user_id))
                ORDER BY m.sequence DESC LIMIT %s""", (room_id,before,before,user_id,user_id,limit+1)).fetchall()
            return [dict(row) for row in rows[:limit]], len(rows)>limit

    def send(self, room_id, user, text, client_id, attachment_id=None):
        identifier = message_id(room_id,user.id,client_id)
        with self.connect() as c:
            self._require_member(c,room_id,user.id)
            row = c.execute("SELECT id,sequence,user_id,text,attachment,created_at,hidden FROM community_messages WHERE id=%s", (identifier,)).fetchone()
            if row is not None:
                if (row["text"] != text or row["hidden"]
                        or (row["attachment"] or {}).get("id") != attachment_id):
                    raise HTTPException(409,"This message ID was already used.")
                return dict(row)
            attachment = _claim_attachment(room_id, user, attachment_id, identifier, client_id, c)
            from psycopg.types.json import Jsonb
            row = c.execute("""INSERT INTO community_messages(id,room_id,user_id,account_email,text,attachment)
                VALUES (%s,%s,%s,%s,%s,%s)
                RETURNING id,sequence,user_id,text,attachment,created_at,hidden""",
                (identifier,room_id,user.id,user.email.strip().lower(),text,Jsonb(attachment) if attachment else None)).fetchone()
            if row is None:
                raise HTTPException(409,"This message ID was already used.")
            if row["sequence"] % 20 == 0:
                removed = c.execute("""DELETE FROM community_messages WHERE room_id=%s AND
                    (created_at<NOW()-INTERVAL '30 days' OR sequence <
                     (SELECT sequence FROM community_messages WHERE room_id=%s ORDER BY sequence DESC OFFSET 999 LIMIT 1))
                     RETURNING id,attachment""",(room_id,room_id)).fetchall()
                _cleanup_attachments(room_id, removed, c)
            return dict(row)

    def get_message(self, room_id, identifier):
        with self.connect() as c:
            row = c.execute("SELECT id,user_id,text,attachment,created_at,hidden FROM community_messages WHERE room_id=%s AND id=%s AND NOT hidden",(room_id,identifier)).fetchone()
            return dict(row) if row else None

    def hide(self, room_id, user_id, identifier, admin=False):
        with self.connect() as c:
            row = c.execute("""UPDATE community_messages SET text='',hidden=TRUE
                WHERE room_id=%s AND id=%s AND (user_id=%s OR %s) RETURNING id,attachment""", (room_id,identifier,user_id,admin)).fetchone()
            if not row:
                raise HTTPException(404,"Message not found.")
            _cleanup_attachments(room_id, [row], c)

    def delete_user(self, user_id):
        with self.connect() as c:
            c.execute("DELETE FROM community_messages WHERE user_id=%s",(user_id,))
            c.execute("DELETE FROM community_memberships WHERE user_id=%s",(user_id,))


class CommunityService:
    def __init__(self, store, repository):
        self.store, self.repository = store, repository

    def member(self, room_id, user, joined=None):
        room = room_metadata(room_id)
        kwargs = {"email": user.email.strip().lower()} if isinstance(self.repository,PostgresCommunityRepository) else {}
        return {"user_id":user.id, "room":room, **self.repository.membership(room_id,user.id,joined,**kwargs)}

    def authorize_media(self, room_id, user, sender_user_id=None):
        if not self.member(room_id, user)["joined"]:
            raise HTTPException(403, "Join this community first.")
        if sender_user_id is not None:
            sender = self.store.get_auth_user_by_id(sender_user_id)
            if sender is None or sender.banned or self._blocked(user.id, sender_user_id):
                raise HTTPException(404, "Attachment not found.")

    def _blocked(self, user_id, sender_id):
        if isinstance(self.repository, PostgresCommunityRepository):
            with self.repository.connect() as c:
                return c.execute("""SELECT 1 FROM social_blocks WHERE
                    (user_id=%s AND blocked_user_id=%s) OR
                    (user_id=%s AND blocked_user_id=%s) LIMIT 1""",
                    (user_id,sender_id,sender_id,user_id)).fetchone() is not None
        blocked = JsonDirectMessageRepository(Path(self.store.state_file).with_name("direct_messages.json")).blocked_users_either_direction(user_id)
        return (sender_id in blocked or sender_id in self.store._blocked_user_ids_for(user_id)
                or user_id in self.store._blocked_user_ids_for(sender_id))

    def attachment_message_exists(self, room_id, identifier, attachment_id, sender_id):
        row = self.repository.get_message(room_id, identifier)
        return bool(row and row["user_id"] == sender_id
                    and (row.get("attachment") or {}).get("id") == attachment_id
                    and datetime.fromisoformat(str(row["created_at"])) >= datetime.now(timezone.utc)-timedelta(days=30))

    def page(self, room_id, user, before, limit):
        room_metadata(room_id)
        blocked = set()
        if isinstance(self.repository,JsonCommunityRepository):
            blocked = JsonDirectMessageRepository(Path(self.store.state_file).with_name("direct_messages.json")).blocked_users_either_direction(user.id)
            blocked.update(self.store._blocked_user_ids_for(user.id))
        rows, more = self.repository.page(room_id,user.id,before,limit,blocked,self.store.get_auth_user_by_id)
        return {"user_id":user.id,"room_id":room_id,"messages":list(reversed(rows)),
                "next_before":int(rows[-1]["sequence"]) if more and rows else None}


_services, _lock = {}, RLock()


def community_service_for(store):
    database_url = os.getenv("DATABASE_URL", "").strip()
    key = (database_url,str(store.state_file),id(store))
    with _lock:
        if key not in _services:
            try:
                repository = PostgresCommunityRepository(database_url) if database_url else JsonCommunityRepository(Path(store.state_file).with_name("community.json"))
            except Exception:
                raise HTTPException(503,"Community chat is temporarily unavailable.") from None
            _services[key] = CommunityService(store,repository)
        return _services[key]


def get_community_service():
    from app.core.store import store
    return community_service_for(store)
