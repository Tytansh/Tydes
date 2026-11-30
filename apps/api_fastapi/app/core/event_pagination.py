"""Viewer/location-bound chronological event pages; cursors never grant access."""
from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import re

from pydantic import BaseModel, Field

from app.core.feed_pagination import FEED_CURSOR_MAX_LENGTH, feed_datetime
from app.core.models import SocialEngagementState, SocialPost


class EventPage(BaseModel):
    items: list[SocialPost]
    next_cursor: str | None = None
    total_count: int
    engagement: SocialEngagementState = Field(default_factory=SocialEngagementState)
    scoped_post_ids: list[str] = Field(default_factory=list)


@dataclass(frozen=True)
class EventPosition:
    day: date
    created_at: datetime
    post_id: str


@dataclass(frozen=True)
class EventWindow:
    snapshot_at: datetime
    today: date
    after: EventPosition | None = None


def event_scope(country: str | None, region: str | None, area: str | None) -> str:
    normalized = [value.strip().casefold() if value else "" for value in (country, region, area)]
    return hashlib.sha256(json.dumps(normalized, separators=(",", ":")).encode()).hexdigest()


def decode_event_cursor(cursor: str | None, viewer_id: str, scope: str) -> EventWindow:
    instant = datetime.now(timezone.utc)
    if cursor is None:
        return EventWindow(instant, instant.date())
    try:
        if not cursor or len(cursor) > FEED_CURSOR_MAX_LENGTH or not re.fullmatch(r"[A-Za-z0-9_-]+", cursor):
            raise ValueError
        data = json.loads(base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True))
        if not isinstance(data, dict) or set(data) != {"v", "u", "q", "s", "t", "d", "a", "p"}:
            raise ValueError
        if type(data["v"]) is not int or data["v"] != 1 or data["u"] != viewer_id or data["q"] != scope:
            raise ValueError
        if not isinstance(data["p"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", data["p"]):
            raise ValueError
        instants = []
        for key in ("s", "a"):
            if not isinstance(data[key], str) or len(data[key]) > 40:
                raise ValueError
            value = datetime.fromisoformat(data[key])
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError
            instants.append(feed_datetime(value))
        snapshot, activity = instants
        today, day = date.fromisoformat(data["t"]), date.fromisoformat(data["d"])
        if snapshot > instant + timedelta(seconds=5) or activity > snapshot or today != snapshot.date():
            raise ValueError
        return EventWindow(snapshot, today, EventPosition(day, activity, data["p"]))
    except (ValueError, TypeError, KeyError, OverflowError, binascii.Error, UnicodeDecodeError) as error:
        raise ValueError("Invalid event cursor. Refresh events and try again.") from error


def finish_event_page(posts: list[SocialPost], *, viewer_id: str, scope: str, window: EventWindow,
                      limit: int, total_count: int) -> EventPage:
    items = posts[:limit]
    cursor = None
    if len(posts) > limit:
        last = items[-1]
        data = {"v": 1, "u": viewer_id, "q": scope, "s": feed_datetime(window.snapshot_at).isoformat(),
                "t": window.today.isoformat(), "d": last.meetup_date.isoformat(),
                "a": feed_datetime(last.created_at).isoformat(), "p": last.id}
        cursor = base64.urlsafe_b64encode(json.dumps(data, separators=(",", ":")).encode()).decode().rstrip("=")
    return EventPage(items=items, next_cursor=cursor, total_count=total_count)
