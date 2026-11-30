from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import struct
import sys
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core import social_media_dimensions as geometry
from app.core.auth import require_authenticated_user
from app.core.bunny_stream import BunnyVideo
from app.core.image_metadata import IMAGE_HEADER_MAX_BYTES, image_display_dimensions
from app.core.media_storage import R2MediaStorage
from app.core.media_uploads import MediaUploadLedger, UploadLimits, UploadReservation
from app.core.models import SocialMediaAttachment, SocialPost, User
from app.core.postgres_social import PostgresSocialRepository
from app.core.rate_limit import api_rate_limiter
from app.core.store import store
from app.modules.social import router as social_router


def attachment(**changes):
    return SocialMediaAttachment(id="media_fixture", media_type="video",
        url="https://video.example/video/playlist.m3u8",
        thumbnail_url="https://video.example/video/thumbnail.jpg", **changes)


def post(item=None):
    return SocialPost(id="post_geometry", user_id="alice", author_name="Alice",
        post_type="general", visibility="public", body="Geometry fixture",
        created_at=datetime.now(timezone.utc), media=[item or attachment()])


def reservation(**changes):
    row = UploadReservation(id="media_fixture", user_id="alice", client_ip_hash="fixture",
        media_type="video", content_type="video/mp4", thumbnail_content_type=None,
        expected_bytes=100, expected_thumbnail_bytes=0, pending_name="pending-fixture",
        final_name="fixture", pending_thumbnail_name=None, final_thumbnail_name=None,
        public_url="https://video.example/video/playlist.m3u8",
        thumbnail_public_url="https://video.example/video/thumbnail.jpg",
        status="used", created_at=datetime.now(timezone.utc),
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        storage_provider="bunny_stream", external_id="fixture")
    return replace(row, **changes)


@pytest.fixture(autouse=True)
def reset_geometry_state():
    geometry._backoff.clear()
    geometry._in_flight.clear()
    api_rate_limiter.clear()
    yield
    geometry._backoff.clear()
    geometry._in_flight.clear()
    api_rate_limiter.clear()


def use_ledger(monkeypatch, row):
    ledger = MediaUploadLedger()
    ledger.reserve(row, UploadLimits.from_env())
    monkeypatch.setattr(geometry, "upload_ledger", ledger)
    return ledger


def test_known_ledger_size_repairs_legacy_metadata_without_provider_request(monkeypatch):
    use_ledger(monkeypatch, reservation(media_width=1920, media_height=1080))
    patched = []
    monkeypatch.setattr(geometry.store, "update_post_media_dimensions",
                        lambda *args, **kwargs: patched.append((args, kwargs)) or True)
    monkeypatch.setattr(geometry, "BunnyStreamClient", lambda: pytest.fail("No provider probe"))
    result = geometry.resolve_post_media_dimensions(post(attachment(width=300, height=400)), "viewer")
    assert result == {"post_id": "post_geometry", "media": [{"id": "media_fixture", "width": 1920,
        "height": 1080, "dimensions_verified": True}], "retry_after_seconds": None}
    assert patched[0][1] == {"width": 1920, "height": 1080}


def test_provider_size_repairs_once_then_verified_post_avoids_provider(monkeypatch):
    use_ledger(monkeypatch, reservation())
    current = post()
    calls = []
    class Provider:
        def get_video(self, identifier):
            calls.append(identifier)
            assert self.timeout.read == 3 and self.timeout.connect == 2
            return BunnyVideo(identifier, 3, 18, width=1080, height=1920)
    def save(*args, width, height):
        current.media[0].width, current.media[0].height = width, height
        current.media[0].dimensions_verified = True
        return True
    monkeypatch.setattr(geometry, "BunnyStreamClient", Provider)
    monkeypatch.setattr(geometry.store, "update_post_media_dimensions", save)
    first = geometry.resolve_post_media_dimensions(current, "viewer")
    second = geometry.resolve_post_media_dimensions(current, "viewer")
    assert first == second
    assert first["media"][0]["dimensions_verified"] is True
    assert calls == ["fixture"]


@pytest.mark.parametrize("changes", [
    {"purpose": "chat"}, {"user_id": "mallory"}, {"status": "deleted"},
    {"status": "pending"}, {"public_url": "https://attacker.invalid/file"},
    {"thumbnail_public_url": "https://attacker.invalid/thumbnail"}, {"media_type": "photo"},
])
def test_resolution_never_probes_unowned_private_or_mismatched_objects(monkeypatch, changes):
    use_ledger(monkeypatch, reservation(**changes))
    monkeypatch.setattr(geometry, "BunnyStreamClient", lambda: pytest.fail("No provider probe"))
    monkeypatch.setattr(geometry.store, "update_post_media_dimensions", lambda *a, **k: pytest.fail("No patch"))
    result = geometry.resolve_post_media_dimensions(post(), "viewer")
    assert result["media"][0]["dimensions_verified"] is False
    assert result["retry_after_seconds"] == 300


def test_failure_backoff_is_bounded_and_does_not_break_media(monkeypatch):
    use_ledger(monkeypatch, reservation())
    calls = []
    class Provider:
        def get_video(self, identifier):
            calls.append(identifier)
            raise TimeoutError("private provider error must not escape")
    monkeypatch.setattr(geometry, "BunnyStreamClient", Provider)
    current = post(attachment(width=640, height=360))
    first = geometry.resolve_post_media_dimensions(current, "viewer")
    assert geometry.resolve_post_media_dimensions(current, "another-viewer") == first
    assert first["media"][0]["width"] == 640
    assert calls == ["fixture"]
    for index in range(geometry._MAX_BACKOFF_ENTRIES + 1):
        missing = current.model_copy(update={"id": f"missing_{index}"})
        geometry._resolve_one(missing,
            attachment().model_copy(update={"id": "not-in-ledger"}), "viewer")
    assert len(geometry._backoff) == geometry._MAX_BACKOFF_ENTRIES


def test_batch_enrichment_is_one_ledger_read_and_no_provider_request(monkeypatch):
    calls = []
    row = reservation(media_width=1920, media_height=1080)
    monkeypatch.setattr(geometry, "upload_ledger", SimpleNamespace(
        get_completed_social_batch=lambda ids: calls.append(ids) or [row]))
    monkeypatch.setattr(geometry, "BunnyStreamClient", lambda: pytest.fail("No provider request"))
    original = post()
    results = geometry.with_verified_upload_dimensions([original, original])
    assert len(calls) == 1
    assert all(item.media[0].dimensions_verified and item.media[0].width == 1920 for item in results)
    assert original.media[0].width is None
    wrong = original.model_copy(update={"user_id": "mallory"})
    assert geometry.with_verified_upload_dimensions([wrong])[0].media[0].width is None


def test_legacy_photo_uses_tight_bounded_header_probe_and_not_supplied_urls(monkeypatch):
    row = reservation(media_type="photo", content_type="image/png", storage_provider="r2",
                      expected_bytes=5 * 1024 * 1024)
    use_ledger(monkeypatch, row)
    calls = []
    class Probe:
        def read_object_range(self, name, start, end):
            calls.append((name, start, end))
            return png(1200, 800)
    # Preserve the isinstance target before replacing the probe constructor.
    storage_type = R2MediaStorage
    probe = object.__new__(storage_type)
    probe.read_object_range = Probe().read_object_range
    class ProbeFactory(storage_type):
        def __new__(cls, *, metadata_probe=False):
            assert metadata_probe is True
            return probe
    monkeypatch.setattr(geometry, "configured_media_storage", lambda: object.__new__(ProbeFactory))
    monkeypatch.setattr(geometry, "R2MediaStorage", ProbeFactory)
    monkeypatch.setattr(geometry.store, "update_post_media_dimensions", lambda *a, **k: True)
    current = post(attachment().model_copy(update={"media_type": "photo"}))
    result = geometry.resolve_post_media_dimensions(current, "viewer")
    assert result["media"][0] == {"id": "media_fixture", "width": 1200,
                                  "height": 800, "dimensions_verified": True}
    assert calls == [(row.final_name, 0, IMAGE_HEADER_MAX_BYTES - 1)]


def test_resolution_coalesces_in_flight_attempts(monkeypatch):
    use_ledger(monkeypatch, reservation())
    nested = []
    class Provider:
        def get_video(self, identifier):
            nested.append(geometry.resolve_post_media_dimensions(post(), "second-viewer"))
            return BunnyVideo(identifier, 3, 18, width=1920, height=1080)
    monkeypatch.setattr(geometry, "BunnyStreamClient", Provider)
    monkeypatch.setattr(geometry.store, "update_post_media_dimensions", lambda *a, **k: True)
    result = geometry.resolve_post_media_dimensions(post(), "viewer")
    assert result["media"][0]["dimensions_verified"] is True
    assert len(nested) == 1 and nested[0]["media"][0]["dimensions_verified"] is False
    assert not geometry._in_flight


def test_metadata_route_requires_verified_auth_and_visible_post_before_probe(monkeypatch):
    api = FastAPI()
    api.include_router(social_router.router)
    calls = []
    monkeypatch.setattr(social_router, "resolve_post_media_dimensions", lambda *args: calls.append(args) or {})
    with TestClient(api) as client:
        assert client.post("/social/posts/post_geometry/media-dimensions").status_code == 401
        user = User(id="viewer", email="viewer@example.com", display_name="Viewer",
                    home_region="Bali", locale="en", email_verified=True)
        api.dependency_overrides[require_authenticated_user] = lambda: user
        monkeypatch.setattr(social_router.store, "get_visible_post", lambda pid, uid: None)
        assert client.post("/social/posts/post_geometry/media-dimensions").status_code == 404
        assert not calls
        monkeypatch.setattr(social_router.store, "get_visible_post", lambda pid, uid: post())
        response = client.post("/social/posts/post_geometry/media-dimensions")
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "private, no-store"
        assert calls[0][1] == "viewer"


@pytest.mark.parametrize("media_type,ledger_size,client_size,expected_verified", [
    ("video", (1920, 1080), (None, None), True),
    ("video", (1920, 1080), (300, 400), True),
    ("photo", (1080, 1920), (400, 300), True),
    ("video", (None, None), (400, 300), False),
])
def test_create_uses_canonical_dimensions_not_client_claims(monkeypatch, media_type, ledger_size, client_size, expected_verified):
    row = reservation(media_type=media_type, media_width=ledger_size[0], media_height=ledger_size[1])
    ledger = use_ledger(monkeypatch, row)
    monkeypatch.setattr(social_router, "upload_ledger", ledger)
    monkeypatch.setattr(social_router, "configured_media_storage", lambda: object.__new__(R2MediaStorage))
    monkeypatch.setattr(social_router.store, "count_user_posts_since", lambda *a: 0)
    monkeypatch.setattr(social_router.store, "add_post", lambda value: value)
    user = User(id="alice", email="alice@example.com", display_name="Alice",
                home_region="Bali", locale="en", email_verified=True)
    item = attachment(width=client_size[0], height=client_size[1], dimensions_verified=True)
    item.media_type = media_type
    created = social_router.create_post(social_router.SocialPostCreateRequest(media=[item]), user)
    saved = created.media[0]
    assert (saved.width, saved.height) == (ledger_size if expected_verified else client_size)
    assert saved.dimensions_verified is expected_verified


def test_local_create_cannot_claim_server_verified_dimensions(monkeypatch):
    monkeypatch.setattr(social_router, "configured_media_storage", object)
    monkeypatch.setattr(social_router.store, "count_user_posts_since", lambda *a: 0)
    monkeypatch.setattr(social_router.store, "add_post", lambda value: value)
    monkeypatch.setattr(social_router.upload_ledger, "mark_used", lambda *a: None)
    user = User(id="alice", email="alice@example.com", display_name="Alice",
                home_region="Bali", locale="en", email_verified=True)
    created = social_router.create_post(social_router.SocialPostCreateRequest(
        media=[attachment(width=300, height=400, dimensions_verified=True)]), user)
    assert created.media[0].dimensions_verified is False


def png(width=640, height=360):
    return b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + struct.pack(">II", width, height) + b"\x08\x02\x00\x00\x00" + b"\x00" * 4


def jpeg(orientation=1):
    tiff = b"II\x2a\x00\x08\x00\x00\x00\x01\x00\x12\x01\x03\x00\x01\x00\x00\x00" + bytes([orientation, 0, 0, 0])
    exif = b"Exif\x00\x00" + tiff
    app1 = b"\xff\xe1" + (len(exif) + 2).to_bytes(2, "big") + exif
    sof = b"\xff\xc0\x00\x11\x08" + struct.pack(">HH", 360, 640) + b"\x03\x01\x11\x00\x02\x11\x00\x03\x11\x00"
    return b"\xff\xd8" + app1 + sof + b"\xff\xda"


@pytest.mark.parametrize("orientation,expected", [(1, (640, 360)), (3, (640, 360)), (6, (360, 640)), (8, (360, 640))])
def test_header_dimensions_respect_exif_orientation(orientation, expected):
    assert image_display_dimensions(jpeg(orientation), "image/jpeg") == expected
    assert image_display_dimensions(png(), "image/png") == (640, 360)


def test_truncated_oversized_or_hidden_exif_headers_do_not_invent_dimensions():
    with pytest.raises(ValueError):
        image_display_dimensions(jpeg()[:-2], "image/jpeg")
    with pytest.raises(ValueError):
        image_display_dimensions(png(0, 360), "image/png")
    canvas = b"\x08\x00\x00\x00" + (639).to_bytes(3, "little") + (359).to_bytes(3, "little")
    vp8 = b"\x00\x00\x00\x9d\x01\x2a" + struct.pack("<HH", 640, 360)
    webp = b"RIFF\x00\x00\x00\x00WEBPVP8X\x0a\x00\x00\x00" + canvas
    webp += b"VP8 " + (IMAGE_HEADER_MAX_BYTES + 10).to_bytes(4, "little") + vp8
    with pytest.raises(ValueError):
        image_display_dimensions(webp, "image/webp")


def test_photo_completion_saves_header_size_and_unsupported_header_remains_compatible(monkeypatch):
    for header, expected in [(png(), (640, 360)), (b"unsupported-large-header", (None, None))]:
        row = reservation(media_type="photo", content_type="image/png", storage_provider="r2", status="pending")
        ledger = MediaUploadLedger()
        ledger.reserve(row, UploadLimits.from_env())
        reads = []
        class Storage(R2MediaStorage):
            def __init__(self): pass
            def object_metadata(self, name):
                return SimpleNamespace(size=row.expected_bytes, content_type=row.content_type)
            def read_object_range(self, name, start, end):
                reads.append((name, start, end))
                return header
            def promote_object(self, *args, **kwargs): pass
        monkeypatch.setattr(social_router, "upload_ledger", ledger)
        monkeypatch.setattr(social_router, "configured_media_storage", Storage)
        completed = social_router.complete_direct_media_upload(row.id, SimpleNamespace(id="alice"))
        assert (completed.width, completed.height) == expected
        assert completed.dimensions_verified == (expected[0] is not None)
        assert ledger.get(row.id, "alice").status == "complete"
        assert reads == [(row.pending_name, 0, row.expected_bytes - 1)]


def test_local_dimension_patch_is_scoped_and_rollback_safe(monkeypatch):
    current = post()
    monkeypatch.setattr(store, "postgres_social", None)
    monkeypatch.setattr(store, "posts", [current])
    monkeypatch.setattr(store, "_save_state", lambda: (_ for _ in ()).throw(OSError("fixture-save-failure")))
    assert not store.update_post_media_dimensions(current.id, "mallory", "media_fixture",
        current.media[0].url, width=1920, height=1080)
    with pytest.raises(OSError):
        store.update_post_media_dimensions(current.id, "alice", "media_fixture",
            current.media[0].url, width=1920, height=1080)
    assert current.media[0].width is None and current.media[0].dimensions_verified is False


def test_postgres_patch_uses_locked_current_payload_and_only_changes_geometry():
    payload = post().model_dump(mode="json")
    payload["body"] = "Newer concurrently-edited caption"
    statements = []
    class Connection:
        @contextmanager
        def transaction(self): yield
        def execute(self, query, params):
            statements.append((query, params))
            return SimpleNamespace(fetchone=lambda: {"payload": deepcopy(payload)})
    @contextmanager
    def connect(): yield Connection()
    repo = object.__new__(PostgresSocialRepository)
    repo._connect, repo._jsonb = connect, lambda value: value
    assert repo.update_post_media_dimensions("post_geometry", "alice", "media_fixture",
        payload["media"][0]["url"], width=1920, height=1080)
    assert "FOR UPDATE" in statements[0][0]
    updated = statements[1][1][0]
    assert updated["body"] == payload["body"]
    assert updated["media"][0]["dimensions_verified"] is True
    assert updated["media"][0]["width"] == 1920
