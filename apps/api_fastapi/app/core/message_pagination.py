"""Small account/thread-scoped selectors for progressive private messaging."""
from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import re

MESSAGE_PAGE_MAX_SIZE = 50
MESSAGE_CURSOR_MAX_LENGTH = 1024


def _decode(cursor: str, keys: set[str]) -> dict:
    if not cursor or len(cursor) > MESSAGE_CURSOR_MAX_LENGTH or not re.fullmatch(r"[A-Za-z0-9_-]+", cursor):
        raise ValueError
    data = json.loads(base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True))
    if not isinstance(data, dict) or set(data) != keys or type(data["v"]) is not int or data["v"] != 1:
        raise ValueError
    return data


def _encode(data: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(data, separators=(",", ":")).encode()).decode().rstrip("=")


@dataclass(frozen=True)
class MessageWindow:
    snapshot: int | None = None
    before: int | None = None


def decode_message_cursor(cursor: str | None, user_id: str, thread_id: str) -> MessageWindow:
    if cursor is None:
        return MessageWindow()
    try:
        data = _decode(cursor, {"v", "u", "t", "s", "b"})
        if data["u"] != user_id or data["t"] != thread_id:
            raise ValueError
        if any(type(data[key]) is not int or not 0 < data[key] <= 2**63 - 1 for key in ("s", "b")) or data["b"] > data["s"]:
            raise ValueError
        return MessageWindow(data["s"], data["b"])
    except (ValueError, TypeError, KeyError, OverflowError, binascii.Error, UnicodeDecodeError) as error:
        raise ValueError("Invalid conversation cursor. Reopen the conversation and try again.") from error


def message_cursor(user_id: str, thread_id: str, snapshot: int, before: int) -> str:
    return _encode({"v": 1, "u": user_id, "t": thread_id, "s": snapshot, "b": before})


@dataclass(frozen=True)
class InboxWindow:
    snapshot_at: datetime
    after_at: datetime | None = None
    after_id: str | None = None


def decode_inbox_cursor(cursor: str | None, user_id: str) -> InboxWindow:
    now = datetime.now(timezone.utc)
    if cursor is None:
        return InboxWindow(now)
    try:
        data = _decode(cursor, {"v", "u", "s", "a", "p"})
        if data["u"] != user_id or not isinstance(data["p"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", data["p"]):
            raise ValueError
        instants = []
        for key in ("s", "a"):
            if not isinstance(data[key], str) or len(data[key]) > 40:
                raise ValueError
            value = datetime.fromisoformat(data[key])
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError
            instants.append(value.astimezone(timezone.utc))
        snapshot, after = instants
        if snapshot > now + timedelta(seconds=5) or after > snapshot:
            raise ValueError
        return InboxWindow(snapshot, after, data["p"])
    except (ValueError, TypeError, KeyError, OverflowError, binascii.Error, UnicodeDecodeError) as error:
        raise ValueError("Invalid inbox cursor. Refresh messages and try again.") from error


def inbox_cursor(user_id: str, window: InboxWindow, thread: dict) -> str:
    return _encode({"v": 1, "u": user_id, "s": window.snapshot_at.isoformat(),
                    "a": thread["updated_at"], "p": thread["id"]})
