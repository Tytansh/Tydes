"""No live requests in tests. Runtime imports only official, dated public data."""
from datetime import datetime, timedelta, timezone
import json

import pytest

from app.core.community import _guide_base
from app.core.community_lineups import (
    SOURCES, apply_lineups, enabled, fetch_official, parse_hatch,
    parse_savaya, refresh_public_lineups,
)

NOW = datetime(2026, 12, 17, 12, tzinfo=timezone.utc)


def savaya(title="A guest DJ", day=19):
    return f'''<a href="/event-calendar/december-{day}-2026" class="_w-upcoming-event-title-date homepage w-inline-block">
      <div class="event-day">Saturday</div><div class="event-num">{day}</div><div class="event-month">December</div>
      <h2 class="upcoming-event-title">{title}</h2><div>Do not import marketing copy or sold-out placeholders</div></a>'''


def hatch():
    cells = "".join(f'''<div class="bg-zinc-950 min-h-[120px] p-2"><span class="text-sm">{day}</span>
      <p class="text-xs truncate">{'Guest &amp; Guest' if day == 18 else 'Games Night'}</p>
      <p class="text-[10px] truncate">Every Tuesday from 5 pm</p></div>''' for day in range(1, 32))
    return '<span class="min-w-[140px] text-center">December 2026</span>' + cells


def fetch(url):
    return savaya() if url == SOURCES["savaya"] else hatch()


def test_dates_and_titles_are_structural_not_guessed():
    rows = parse_savaya(savaya("New Artist &amp; Guest"), NOW)
    assert rows == [{"date": "2026-12-19", "title": "New Artist & Guest", "source_url": "https://www.savaya.com/event-calendar/december-19-2026"}]
    assert parse_hatch(hatch(), NOW)[8]["date"]  # bounded current-month entries
    assert next(r for r in parse_hatch(hatch(), NOW) if r["date"] == "2026-12-18")["title"] == "Guest & Guest"
    for parser, html in ((parse_savaya, '<a href="https://evil.example/event-calendar/december-19-2026">Wrong site</a>'),
                         (parse_savaya, savaya().replace('upcoming-event-title"', 'changed"')),
                         (parse_hatch, hatch().replace('min-h-[120px]', 'changed'))):
        with pytest.raises(ValueError):
            parser(html, NOW)
    with pytest.raises(ValueError):
        parse_savaya(savaya("One") + savaya("Other"), NOW)
    with pytest.raises(ValueError):
        parse_savaya(savaya().replace('2026', '2025'), NOW)


def test_snapshot_refresh_deduplication_removals_and_source_attribution(tmp_path):
    path = tmp_path / "lineups.json"
    seen = []
    def counting(url):
        seen.append(url)
        return fetch(url)
    result = refresh_public_lineups(path, now=NOW, fetch=counting)
    assert all(r["state"] == "current" for r in result.values())
    assert len(seen) == 2
    assert refresh_public_lineups(path, now=NOW+timedelta(hours=1), fetch=counting)["state"] == "cached"
    assert len(seen) == 2
    updated = apply_lineups(_guide_base(), path, now=NOW)
    venue = next(v for v in updated["venues"] if v["id"] == "savaya")
    assert len(venue["overrides"]) == 1  # no append of old static DJ titles
    assert venue["overrides"][0]["lineup_checked_at"] == NOW.isoformat()
    assert venue["overrides"][0]["title"] == "A guest DJ"
    assert "lineup_updates" not in _guide_base()  # no mutation of the curated base
    assert all(s["state"] == "current" for s in updated["lineup_updates"])


def test_failed_fetch_does_not_renew_old_data_or_erase_other_sources(tmp_path):
    path = tmp_path / "lineups.json"
    refresh_public_lineups(path, now=NOW, fetch=fetch)
    def partial(url):
        if url == SOURCES["savaya"]:
            raise OSError("No connection")
        return hatch()
    refresh_public_lineups(path, now=NOW+timedelta(hours=7), fetch=partial)
    state = json.loads(path.read_text())
    assert state["sources"]["savaya"]["checked_at"] == NOW.isoformat()
    updated = apply_lineups(_guide_base(), path, now=NOW+timedelta(hours=7))
    assert {s["venue_id"]: s["state"] for s in updated["lineup_updates"]} == {"hatch": "current", "savaya": "delayed"}
    expired = apply_lineups(_guide_base(), path, now=NOW+timedelta(hours=25))
    sav = next(v for v in expired["venues"] if v["id"] == "savaya")
    assert sav["overrides"] == []  # do not resurrect older seeded DJ names


def test_only_fixed_https_sources_and_render_default(monkeypatch):
    for url in ("http://www.savaya.com/", "https://evil.example/", "http://169.254.169.254/", "https://www.savaya.com/event-calendar/private"):
        with pytest.raises(ValueError):
            fetch_official(url)
    monkeypatch.delenv("RENDER_SERVICE_ID", raising=False)
    monkeypatch.delenv("COMMUNITY_LINEUP_UPDATES_ENABLED", raising=False)
    assert not enabled()
    monkeypatch.setenv("RENDER_SERVICE_ID", "existing-service")
    assert enabled()
    monkeypatch.setenv("COMMUNITY_LINEUP_UPDATES_ENABLED", "false")
    assert not enabled()
