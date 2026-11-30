import asyncio
from contextlib import contextmanager
from pathlib import Path
import sys
from threading import Lock
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient
from starlette.requests import Request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import main
from app.core import social_media_geometry_backfill as backfill
from app.core import social_media_dimensions as geometry
from app.core.media_uploads import MediaUploadLedger
from app.core.postgres_social import PostgresSocialRepository
from app.modules.social import router as social_router
from test_legacy_social_media_geometry import legacy_video
from test_social_media_geometry import post


def source(index=0, *, verified=False):
    item = legacy_video().model_copy(update={"dimensions_verified": verified})
    return {"id": f"post_{index}", "user_id": "alice", "media": item.model_dump(mode="json")}


def test_startup_query_is_bounded_single_unverified_media_metadata_only():
    statements = []
    row = source()
    class Connection:
        def execute(self, query, params):
            statements.append((query, params))
            return SimpleNamespace(fetchall=lambda: [row])
    @contextmanager
    def connect(): yield Connection()
    repository = object.__new__(PostgresSocialRepository)
    repository._connect = connect
    assert repository.list_unverified_single_media_sources(limit=500) == [row]
    query, params = statements[0]
    assert params == (50,)
    assert "ORDER BY created_at DESC,id DESC LIMIT %s" in query
    assert "jsonb_array_length(payload->'media') ELSE 0 END=1" in query
    assert "dimensions_verified" in query
    for forbidden in ["auth_accounts", "user_payload", "visibility", "author_name", "body", "SELECT payload", "SELECT *"]:
        assert forbidden not in query


def test_startup_pass_limits_work_to_50_sources_and_two_workers(monkeypatch):
    requested = []
    rows = [source(index) for index in range(100)]
    monkeypatch.setattr(backfill.store, "postgres_social", SimpleNamespace(
        list_unverified_single_media_sources=lambda **kwargs: requested.append(kwargs) or rows))
    lock = Lock()
    active, maximum, calls = 0, 0, []
    def resolve(current, viewer):
        nonlocal active, maximum
        with lock:
            active += 1
            maximum = max(maximum, active)
            calls.append((current, viewer))
        time.sleep(0.002)
        with lock: active -= 1
    monkeypatch.setattr(backfill, "resolve_post_media_dimensions", resolve)
    asyncio.run(backfill.backfill_recent_media_geometry())
    assert requested == [{"limit": 50}]
    assert len(calls) == 50 and maximum == 2
    assert all(current.body == "" and current.author_name == "" for current, _ in calls)
    assert all(viewer == "system:startup-media-geometry" for _, viewer in calls)


def test_total_budget_stops_scheduling_remaining_sources(monkeypatch):
    monkeypatch.setattr(backfill.store, "postgres_social", SimpleNamespace(
        list_unverified_single_media_sources=lambda **kwargs: [source(index) for index in range(50)]))
    monkeypatch.setattr(backfill, "STARTUP_GEOMETRY_BUDGET_SECONDS", 0.015)
    calls = []
    def resolve(current, viewer):
        calls.append(current.id)
        time.sleep(0.04)
    monkeypatch.setattr(backfill, "resolve_post_media_dimensions", resolve)
    asyncio.run(backfill.backfill_recent_media_geometry())
    assert len(calls) == 2


def test_verified_malformed_or_failed_candidates_never_break_the_pass(monkeypatch):
    rows = [source(0, verified=True), {"bad": "record"}, source(2), source(3)]
    monkeypatch.setattr(backfill.store, "postgres_social", SimpleNamespace(
        list_unverified_single_media_sources=lambda **kwargs: rows))
    calls = []
    def resolve(current, viewer):
        calls.append(current.id)
        if current.id == "post_2": raise ValueError("fixture metadata unavailable")
    monkeypatch.setattr(backfill, "resolve_post_media_dimensions", resolve)
    asyncio.run(backfill.backfill_recent_media_geometry())
    assert sorted(calls) == ["post_2", "post_3"]


def test_local_mode_has_no_database_or_provider_backfill(monkeypatch):
    monkeypatch.setattr(backfill.store, "postgres_social", None)
    monkeypatch.setattr(backfill, "resolve_post_media_dimensions", lambda *a: (_ for _ in ()).throw(AssertionError()))
    asyncio.run(backfill.backfill_recent_media_geometry())


def test_lifespan_does_not_wait_for_backfill_and_health_stays_responsive(monkeypatch):
    started, cancelled = [], []
    async def blocked_backfill():
        started.append(True)
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.append(True)
    async def idle_cleanup():
        await asyncio.Event().wait()
    monkeypatch.setattr(main, "backfill_recent_media_geometry", blocked_backfill)
    monkeypatch.setattr(main, "_media_cleanup_loop", idle_cleanup)
    with TestClient(main.app) as client:
        assert client.get("/health").status_code == 200
        assert started == [True]
        assert client.get("/health").status_code == 200
        assert started == [True]
    assert cancelled == [True]


def test_normal_post_reads_do_not_run_backfill_or_call_providers(monkeypatch):
    monkeypatch.setattr(geometry, "upload_ledger", MediaUploadLedger())
    monkeypatch.setattr(geometry, "BunnyStreamClient", lambda: (_ for _ in ()).throw(AssertionError("No provider read")))
    monkeypatch.setattr(geometry, "configured_media_storage", lambda: (_ for _ in ()).throw(AssertionError("No storage read")))
    original = post(legacy_video())
    monkeypatch.setattr(social_router.store, "list_posts", lambda **kwargs: [original])
    request = Request({"type": "http", "client": ("127.0.0.1", 9000), "headers": []})
    returned = social_router.list_posts(request, limit=25)
    assert returned[0].media[0].dimensions_verified is False
