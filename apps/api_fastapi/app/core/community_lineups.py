"""Bounded, public, official-calendar imports. Never uses social credentials or AI.

The existing Render process refreshes shared data, including while no browser is
open. Requests to /community/guide only read the atomic cache; they never scrape.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import tempfile
import time
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx

from app.core.runtime import data_dir_path

SOURCES = {
    "savaya": "https://www.savaya.com/",
    "hatch": "https://hatchuluwatu.com/events/calendar",
}
USER_AGENT = "TYDESCommunity/1.0 (+https://tydes.io)"
INTERVAL_SECONDS = 6 * 60 * 60
MAX_AGE = timedelta(hours=24)
MONTHS = {name.lower(): i for i, name in enumerate((
    "January", "February", "March", "April", "May", "June", "July", "August",
    "September", "October", "November", "December"), 1)}


def cache_path() -> Path:
    return data_dir_path() / "community_lineups.json"


def enabled() -> bool:
    default = "true" if os.getenv("RENDER_SERVICE_ID") else "false"
    return os.getenv("COMMUNITY_LINEUP_UPDATES_ENABLED", default).lower() in {"true", "1"}


class Node:
    def __init__(self, tag="", attrs=()):
        self.tag, self.attrs, self.children = tag, dict(attrs), []

    def text(self):
        return " ".join(" ".join(c.text() if isinstance(c, Node) else c for c in self.children).split())

    def walk(self):
        yield self
        for child in self.children:
            if isinstance(child, Node):
                yield from child.walk()


class CalendarHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node()
        self.stack = [self.root]
        self.nodes = 0

    def handle_starttag(self, tag, attrs):
        self.nodes += 1
        if self.nodes > 50_000 or len(self.stack) > 100:
            raise ValueError("Calendar markup exceeds bounds")
        node = Node(tag, attrs)
        self.stack[-1].children.append(node)
        if tag not in {"img", "input", "meta", "link", "br", "hr", "source", "wbr", "area", "base", "embed", "param", "col", "track"}:
            self.stack.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack)-1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                break

    def handle_data(self, value):
        if not any(n.tag in {"script", "style", "template", "noscript"} for n in self.stack):
            self.stack[-1].children.append(value)


def _title(value):
    value = " ".join(value.split())
    if not value or len(value) > 160 or re.search(r"https?://|[\x00-\x1f]", value):
        raise ValueError("Invalid programme title")
    return value


def _in_window(event_date, now):
    today = (now + timedelta(hours=8)).date()
    return today - timedelta(days=7) <= event_date <= today + timedelta(days=90)


def parse_savaya(html: str, now: datetime) -> list[dict]:
    parser = CalendarHTML()
    parser.feed(html)
    events = {}
    for node in parser.root.walk():
        if node.tag != "a" or "_w-upcoming-event-title-date" not in node.attrs.get("class", "").split():
            continue
        match = re.fullmatch(r"/event-calendar/([a-z]+)-(\d{1,2})-(\d{4})/?", node.attrs.get("href", ""))
        if not match or match[1] not in MONTHS:
            continue
        event_date = date(int(match[3]), MONTHS[match[1]], int(match[2]))
        headings = [n for n in node.walk() if n.tag == "h2" and "upcoming-event-title" in n.attrs.get("class", "").split()]
        if len(headings) != 1 or not _in_window(event_date, now):
            continue
        title = _title(headings[0].text())
        key = event_date.isoformat()
        if key in events and events[key]["title"] != title:
            raise ValueError("Conflicting dated programmes")
        events[key] = {"date": key, "title": title, "source_url": "https://www.savaya.com" + node.attrs["href"]}
    if not events:
        raise ValueError("Official calendar structure unavailable")
    return sorted(events.values(), key=lambda r: r["date"])[:50]


def parse_hatch(html: str, now: datetime) -> list[dict]:
    parser = CalendarHTML()
    parser.feed(html)
    nodes = list(parser.root.walk())
    headings = [n.text() for n in nodes if n.tag == "span" and "min-w-[140px]" in n.attrs.get("class", "").split()]
    months = [re.fullmatch(r"([A-Za-z]+) (\d{4})", t) for t in headings]
    months = [m for m in months if m and m[1].lower() in MONTHS]
    if len(months) != 1:
        raise ValueError("Calendar month unavailable")
    month, year = MONTHS[months[0][1].lower()], int(months[0][2])
    seen, events = set(), {}
    for cell in nodes:
        if "min-h-[120px]" not in cell.attrs.get("class", "").split():
            continue
        spans = [n.text() for n in cell.walk() if n.tag == "span"]
        numbers = [int(t) for t in spans if re.fullmatch(r"\d{1,2}", t)]
        if len(numbers) != 1:
            continue
        event_date = date(year, month, numbers[0])
        seen.add(numbers[0])
        titles = [n.text() for n in cell.walk() if n.tag == "p"
                  and {"truncate", "text-xs"}.issubset(n.attrs.get("class", "").split())]
        if len(titles) != 1 or not titles[0] or not _in_window(event_date, now):
            continue
        key = event_date.isoformat()
        title = _title(titles[0])
        if key in events and events[key]["title"] != title:
            raise ValueError("Conflicting dated programmes")
        events[key] = {"date": key, "title": title, "source_url": SOURCES["hatch"]}
    if len(seen) < 28 or not events:
        raise ValueError("Incomplete official calendar")
    return sorted(events.values(), key=lambda r: r["date"])[:31]


def _fetch(client, url, max_bytes=2_000_000):
    deadline = time.monotonic() + 12
    with client.stream("GET", url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,text/plain"}) as response:
        if response.status_code == 404:
            return None
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError("Unexpected calendar response")
        chunks, total = [], 0
        for part in response.iter_bytes(16_384):
            total += len(part)
            if total > max_bytes or time.monotonic() > deadline:
                raise ValueError("Calendar fetch exceeds bounds")
            chunks.append(part)
        return b"".join(chunks).decode("utf-8", errors="replace")


def fetch_official(url):
    # Fixed HTTPS sources only. Redirects cannot turn this into an arbitrary URL
    # fetcher; server credentials, cookies and visitor headers are never attached.
    if url not in SOURCES.values():
        raise ValueError("Unsupported calendar source")
    origin = urlparse(url)
    with httpx.Client(timeout=httpx.Timeout(8, connect=3), follow_redirects=False) as client:
        robots_url = f"{origin.scheme}://{origin.netloc}/robots.txt"
        robots = _fetch(client, robots_url, 64_000)
        if robots is not None:
            rules = RobotFileParser()
            rules.parse(robots.splitlines())
            if not rules.can_fetch(USER_AGENT, url):
                raise ValueError("Source disallows calendar imports")
        html = _fetch(client, url)
        if html is None:
            raise ValueError("Calendar unavailable")
        return html


def _read(path):
    try:
        if path.stat().st_size > 300_000:
            return {}
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) and isinstance(data.get('sources', {}), dict) else {}
    except (OSError, ValueError):
        return {}


def refresh_public_lineups(path=None, *, now=None, fetch=fetch_official, force=False):
    import fcntl
    now = now or datetime.now(timezone.utc)
    path = Path(path) if path else cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a+") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"state": "already_refreshing"}
        try:
            previous = _read(path)
            try:
                checked = datetime.fromisoformat(previous.get("attempted_at", "1970-01-01T00:00:00+00:00"))
                if checked.tzinfo is None:
                    raise ValueError("Missing timestamp timezone")
            except (ValueError, TypeError):
                checked = datetime(1970, 1, 1, tzinfo=timezone.utc)
            if not force and timedelta(0) <= now - checked < timedelta(seconds=INTERVAL_SECONDS):
                return {"state": "cached"}
            result = {"attempted_at": now.isoformat(), "sources": {}}
            for venue, url in SOURCES.items():
                old = previous.get("sources", {}).get(venue, {})
                if not isinstance(old, dict):
                    old = {}
                try:
                    rows = (parse_savaya if venue == "savaya" else parse_hatch)(fetch(url), now)
                    result["sources"][venue] = {"state": "current", "checked_at": now.isoformat(), "events": rows}
                except Exception:
                    # Keep last success timestamp, never renew stale data on error.
                    result["sources"][venue] = {**old, "state": "delayed"}
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as handle:
                    temporary = handle.name
                    json.dump(result, handle, ensure_ascii=False)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, path)
                temporary = None
            finally:
                if temporary:
                    Path(temporary).unlink(missing_ok=True)
            return {venue: {"state": row["state"], "event_count": len(row.get("events", []))} for venue, row in result["sources"].items()}
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def apply_lineups(base, path=None, *, now=None):
    data = deepcopy(base)
    now = now or datetime.now(timezone.utc)
    cached = _read(Path(path) if path else cache_path())
    statuses = []
    for venue in data["venues"]:
        if venue["id"] not in SOURCES:
            continue
        source = cached.get("sources", {}).get(venue["id"], {})
        if not isinstance(source, dict):
            source = {}
        try:
            checked = datetime.fromisoformat(source["checked_at"])
            fresh = timedelta(0) <= now - checked <= MAX_AGE
        except (KeyError, ValueError, TypeError):
            fresh = False
        state = source.get("state", "pending") if fresh else "unavailable"
        statuses.append({"venue_id": venue["id"], "state": state, "checked_at": source.get("checked_at"), "interval_hours": 6})
        if not fresh:
            if source.get("checked_at"):
                # Never resurrect an older manually-seeded DJ after the live
                # provider has superseded it and subsequently gone stale.
                venue["overrides"] = []
            continue
        # A successful provider snapshot replaces its dated listings rather than
        # appending to them, so removed/cancelled titles cannot linger forever.
        rows = []
        for row in source.get("events", [])[:50]:
            try:
                day = date.fromisoformat(row["date"])
                title = _title(row["title"])
                if not _in_window(day, now):
                    continue
                url = row["source_url"]
                parsed = urlparse(url)
                if parsed.scheme != "https" or parsed.netloc != urlparse(SOURCES[venue["id"]]).netloc:
                    continue
                rows.append({"date": day.isoformat(), "title": title, "lineup_source_url": url,
                             "lineup_checked_at": source["checked_at"], "lineup_state": state})
            except (KeyError, ValueError, TypeError):
                continue
        venue["overrides"] = rows
    data["lineup_updates"] = statuses
    return data
