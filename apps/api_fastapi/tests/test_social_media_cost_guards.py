"""Local fault/concurrency tests: no storage, Bunny, or production requests."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
import io
import re
from pathlib import Path
import sys
from threading import Barrier, Event
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from starlette.requests import Request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core import media_cleanup, social_video_ingest as ingest
from app.core.bunny_stream import BunnyStreamClient, BunnyVideo, BunnyFetchRejected
from app.core.media_storage import R2MediaStorage, StoredObjectMetadata
from app.core.media_uploads import MediaUploadLedger, UploadLimits, UploadQuotaExceeded, UploadReservation, retained_upload_bytes
from app.core.rate_limit import api_rate_limiter
from app.core.video_metadata import mp4_bounded_metadata
from app.modules.social import router
from app.modules.users import router as users_router


VIDEO_ID = "01234567-89ab-cdef-0123-456789abcdef"
ETAG = '"' + "a" * 32 + '"'
NOW = lambda: datetime.now(timezone.utc)


def row(**changes):
    base = UploadReservation(id="media_0123456789abcdef", user_id="alice", client_ip_hash="fixture",
        media_type="photo", content_type="image/png", thumbnail_content_type="image/png",
        expected_bytes=100, expected_thumbnail_bytes=10,
        pending_name="pending/alice/photo.png", final_name="media/alice/photo.png",
        pending_thumbnail_name="pending/alice/thumb.png", final_thumbnail_name="media/alice/thumb.png",
        public_url="https://media.invalid/media/alice/photo.png", thumbnail_public_url="https://media.invalid/media/alice/thumb.png",
        status="pending", created_at=NOW(), expires_at=NOW() + timedelta(minutes=5))
    return replace(base, **changes)


def video_row(**changes):
    base = row(media_type="video", content_type="video/mp4", thumbnail_content_type=None,
        expected_bytes=ingest.MAX_SOCIAL_VIDEO_STORAGE_BYTES, expected_thumbnail_bytes=0,
        pending_name="pending/alice/clip.mp4", final_name="pending/alice/clip.mp4",
        pending_thumbnail_name=None, final_thumbnail_name=None, public_url="", thumbnail_public_url="",
        storage_provider="bunny_stream", chat_source_name="pending/alice/clip.mp4",
        chat_source_bytes=1024, chat_import_state="staged")
    return replace(base, **changes)


def ledger_with(reservation):
    ledger = MediaUploadLedger()
    ledger.reserve(reservation, UploadLimits.from_env())
    return ledger


class Storage(R2MediaStorage):
    def __init__(self):
        self.deleted = []
        self.copies = []
        self.signed = []
        self.meta = StoredObjectMetadata(1024, "video/mp4", ETAG)

    def object_metadata(self, name):
        return self.meta

    def signed_read_url(self, name, **kwargs):
        self.signed.append((name, kwargs))
        return "https://r2.invalid/pending.mp4?signature=fixture"

    def delete_object(self, name):
        if name:
            self.deleted.append(name)

    def promote_object(self, pending, final, **kwargs):
        self.copies.append((pending, final))


class Bunny:
    def __init__(self):
        self.fetches = []
        self.deleted = []
        self.resolves = []
        self.resolve = VIDEO_ID
        self.video = BunnyVideo(VIDEO_ID, 3, 18, storage_size=4096, encode_progress=100,
                                width=1920, height=1080)

    def fetch_validated_source(self, url, title, **kwargs):
        self.fetches.append((url, title, kwargs))

    def resolve_imported_video(self, title):
        self.resolves.append(title)
        return self.resolve

    def get_video(self, identifier):
        return self.video

    def delete_video(self, identifier):
        if identifier:
            self.deleted.append(identifier)

    def playlist_url(self, identifier):
        return f"https://video.invalid/{identifier}/playlist.m3u8"

    def thumbnail_url(self, identifier):
        return f"https://video.invalid/{identifier}/thumbnail.jpg"


@pytest.fixture(autouse=True)
def limits():
    api_rate_limiter.clear()
    yield
    api_rate_limiter.clear()


@pytest.mark.parametrize("status", ["complete", "used"])
def test_cancel_cannot_release_attached_or_complete_bytes(monkeypatch, status):
    saved = row(status=status)
    ledger = ledger_with(saved)
    monkeypatch.setattr(router, "upload_ledger", ledger)
    before = retained_upload_bytes(saved)
    with pytest.raises(HTTPException) as caught:
        router.cancel_direct_media_upload(saved.id, SimpleNamespace(id="alice"))
    assert caught.value.status_code == 409
    assert ledger.get(saved.id, "alice") == saved
    assert retained_upload_bytes(ledger.get(saved.id, "alice")) == before > 0


def test_cancel_waits_for_put_grant_and_successful_provider_deletion(monkeypatch):
    saved, storage = row(), Storage()
    ledger = ledger_with(saved)
    monkeypatch.setattr(media_cleanup, "upload_ledger", ledger)
    monkeypatch.setattr(media_cleanup, "configured_media_storage", lambda: storage)
    ledger.cancel_social_upload(saved.id, "alice")
    ledger.cancel_social_upload(saved.id, "alice")
    assert ledger.cancel_social_upload(saved.id, "mallory") is None
    assert media_cleanup.run_media_cleanup().deleted == 0
    assert storage.deleted == []
    assert retained_upload_bytes(ledger.get(saved.id, "alice")) == 220
    ledger._memory[saved.id] = replace(ledger.get(saved.id, "alice"), expires_at=NOW() - timedelta(seconds=1))
    original_delete = storage.delete_object
    storage.delete_object = lambda name: (_ for _ in ()).throw(RuntimeError("storage outage"))
    assert media_cleanup.run_media_cleanup().failed == 1
    assert retained_upload_bytes(ledger.get(saved.id, "alice")) == 220
    storage.delete_object = original_delete
    assert media_cleanup.run_media_cleanup().deleted == 1
    assert set(storage.deleted) == {saved.pending_name, saved.final_name, saved.pending_thumbnail_name, saved.final_thumbnail_name}
    assert retained_upload_bytes(ledger.get(saved.id, "alice")) == 0


def test_post_claim_is_atomic_and_stale_abandonment_cannot_delete():
    saved = row(status="complete", expires_at=NOW() - timedelta(seconds=1))
    ledger = ledger_with(saved)
    with pytest.raises(ValueError):
        ledger.mark_used("alice", [saved.id, "missing"])
    assert ledger.get(saved.id, "alice").status == "complete"
    with pytest.raises(ValueError):
        ledger.mark_used("mallory", [saved.id])
    ledger.mark_used("alice", [saved.id])
    ledger.mark_used("alice", [saved.id])
    assert not ledger.claim_social_cleanup(saved.id, "alice", "complete")
    assert ledger.get(saved.id, "alice").status == "used"
    ledger.set_status(saved.id, "alice", "deletion_pending")
    with pytest.raises(ValueError):
        ledger.mark_used("alice", [saved.id])


def test_attach_vs_cleanup_is_one_atomic_winner():
    for _ in range(10):
        saved = row(status="complete", expires_at=NOW() - timedelta(seconds=1))
        ledger, gate = ledger_with(saved), Barrier(2)
        def attach():
            gate.wait()
            try:
                ledger.mark_used("alice", [saved.id])
                return True
            except ValueError:
                return False
        def clean():
            gate.wait()
            return ledger.claim_social_cleanup(saved.id, "alice", "complete")
        with ThreadPoolExecutor(2) as pool:
            a, b = pool.submit(attach), pool.submit(clean)
            assert a.result() != b.result()


def test_failed_post_write_keeps_claimed_media_accounted(monkeypatch):
    saved = row(status="complete")
    ledger = ledger_with(saved)
    monkeypatch.setattr(router, "upload_ledger", ledger)
    monkeypatch.setattr(router, "configured_media_storage", lambda: Storage())
    monkeypatch.setattr(router.store, "count_user_posts_since", lambda *a: 0)
    monkeypatch.setattr(router.store, "add_post", lambda post: (_ for _ in ()).throw(RuntimeError("uncertain database commit")))
    user = SimpleNamespace(id="alice", display_name="Alice", handle="alice", avatar_url=None, premium=False)
    payload = router.SocialPostCreateRequest(body="Fixture", media=[dict(id=saved.id, media_type="photo",
        url=saved.public_url, thumbnail_url=saved.thumbnail_public_url)])
    with pytest.raises(RuntimeError, match="uncertain"):
        router.create_post(payload, user)
    assert ledger.get(saved.id, "alice").status == "used"
    assert retained_upload_bytes(ledger.get(saved.id, "alice")) == 220


def profile_payload(avatar, cover):
    return users_router.UpdateProfileRequest(display_name="Alice", handle="alice", bio="",
        surf_skill="pro", home_region="Bali", avatar_media_id=avatar.id, avatar_url=avatar.public_url,
        cover_media_id=cover.id, cover_url=cover.public_url)


@pytest.mark.parametrize("failure", ["invalid", "cleanup-race", "commit"])
def test_profile_claims_are_atomic_before_persistence(monkeypatch, failure):
    avatar = row(status="complete")
    cover = row(id="media_cover", status="pending" if failure == "invalid" else "complete",
                public_url="https://media.invalid/media/alice/cover.png")
    ledger, writes = ledger_with(avatar), []
    ledger.reserve(cover, UploadLimits.from_env())
    monkeypatch.setattr(users_router, "upload_ledger", ledger)
    monkeypatch.setattr(users_router.store, "handle_exists", lambda handle: False)
    monkeypatch.setattr(users_router, "queue_post_media_deletion", lambda *a: None)
    def update(**kwargs):
        writes.append(kwargs)
        assert all(ledger.get(id, "alice").status == "used" for id in [avatar.id, cover.id])
        raise RuntimeError("uncertain profile commit")
    monkeypatch.setattr(users_router.store, "update_profile", update)
    if failure == "cleanup-race":
        claim = ledger.mark_used
        def race(user, ids):
            ledger.set_status(cover.id, "alice", "deletion_pending")
            return claim(user, ids)
        monkeypatch.setattr(ledger, "mark_used", race)
    user = SimpleNamespace(id="alice", avatar_url=None, cover_url=None)
    with pytest.raises(RuntimeError if failure == "commit" else HTTPException):
        users_router.update_me(profile_payload(avatar, cover), user)
    if failure == "commit":
        assert len(writes) == 1 and ledger.get(avatar.id, "alice").status == "used"
        assert retained_upload_bytes(ledger.get(avatar.id, "alice")) == 220
    else:
        assert writes == [] and ledger.get(avatar.id, "alice").status == "complete"


def test_r2_promotion_keeps_immutable_source_for_retry_and_cleans_partial_final(monkeypatch):
    saved = row()
    ledger, storage = ledger_with(saved), Storage()
    calls = []
    def promote(row):
        calls.append(row.final_name)
        storage.promote_object(row.pending_name, row.final_name)
        if len(calls) == 1:
            raise RuntimeError("thumbnail copy failed after original copy")
        storage.promote_object(row.pending_thumbnail_name, row.final_thumbnail_name)
        return (1200, 800)
    with pytest.raises(RuntimeError):
        ledger.promote_social_upload(saved.id, "alice", promote)
    assert ledger.get(saved.id, "alice").status == "pending"
    assert storage.deleted == []
    completed = ledger.promote_social_upload(saved.id, "alice", promote)
    assert completed.status == "complete" and completed.media_width == 1200
    monkeypatch.setattr(media_cleanup, "upload_ledger", ledger)
    monkeypatch.setattr(media_cleanup, "configured_media_storage", lambda: storage)
    assert media_cleanup.run_media_cleanup().staged_sources == 0
    ledger._memory[saved.id] = replace(completed, expires_at=NOW() - timedelta(seconds=1))
    assert media_cleanup.run_media_cleanup().staged_sources == 1
    assert set(storage.deleted) == {saved.pending_name, saved.pending_thumbnail_name}
    assert retained_upload_bytes(ledger.get(saved.id, "alice")) == 110


def test_r2_promotion_and_cancellation_are_serialized():
    saved, entered, proceed = row(), Event(), Event()
    ledger = ledger_with(saved)
    def promote(row):
        entered.set()
        assert proceed.wait(2)
        return None
    with ThreadPoolExecutor(2) as pool:
        complete = pool.submit(ledger.promote_social_upload, saved.id, "alice", promote)
        assert entered.wait(2)
        canceled = pool.submit(ledger.cancel_social_upload, saved.id, "alice")
        proceed.set()
        assert complete.result().status == "complete"
        with pytest.raises(ValueError):
            canceled.result()


def test_abandoned_cleanup_does_not_release_bytes_when_staging_delete_failed(monkeypatch):
    saved, storage = row(status="complete", created_at=NOW() - timedelta(hours=3),
                         expires_at=NOW() - timedelta(hours=2)), Storage()
    ledger = ledger_with(saved)
    monkeypatch.setattr(media_cleanup, "upload_ledger", ledger)
    monkeypatch.setattr(media_cleanup, "configured_media_storage", lambda: storage)
    monkeypatch.setenv("MEDIA_ABANDONED_UPLOAD_GRACE_SECONDS", "3600")
    original = storage.delete_object
    def fail_source(name):
        if name == saved.pending_name:
            raise RuntimeError("source deletion unavailable")
        original(name)
    storage.delete_object = fail_source
    result = media_cleanup.run_media_cleanup()
    assert result.abandoned == 0 and result.failed >= 1
    assert ledger.get(saved.id, "alice").status == "deletion_pending"
    assert retained_upload_bytes(ledger.get(saved.id, "alice")) == 220
    storage.delete_object = original
    assert media_cleanup.run_media_cleanup().deleted == 1
    assert retained_upload_bytes(ledger.get(saved.id, "alice")) == 0


def test_r2_copy_does_not_delete_source_and_range_reads_are_bounded():
    copied, deleted = [], []
    body = io.BytesIO(b"x" * 100)
    storage = object.__new__(R2MediaStorage)
    storage.bucket, storage.prefix = "fixture", ""
    storage._client = SimpleNamespace(copy_object=lambda **kw: copied.append(kw),
        delete_object=lambda **kw: deleted.append(kw), get_object=lambda **kw: {"Body": body})
    storage.promote_object("pending", "final", content_type="image/png")
    assert copied and deleted == []
    with pytest.raises(ValueError, match="exceeded"):
        storage.read_object_range("pending", 0, 15)
    assert body.closed


def test_public_metadata_reader_is_same_origin_bucket_key_with_short_timeouts_and_etag(monkeypatch):
    import boto3
    calls = []
    created = []
    def client(service, **kwargs):
        created.append(kwargs)
        def get(**params):
            calls.append(params)
            return {"Body": io.BytesIO(b"x" * 16)}
        return SimpleNamespace(head_object=lambda **kw: {"ContentLength": 1024,
            "ContentType": "video/mp4", "ETag": ETAG}, get_object=get)
    monkeypatch.setattr(boto3, "client", client)
    monkeypatch.setenv("CLOUDFLARE_R2_ACCESS_KEY_ID", "synthetic-access")
    monkeypatch.setenv("CLOUDFLARE_R2_SECRET_ACCESS_KEY", "synthetic-secret")
    storage = object.__new__(R2MediaStorage)
    storage.bucket, storage.prefix, storage.public_url = "server-bucket", "server-prefix", "https://public.invalid"
    regular = SimpleNamespace(meta=SimpleNamespace(endpoint_url="https://server-origin.invalid"))
    storage._client = regular
    reader = storage.bounded_metadata_reader()
    assert reader is not storage and storage._client is regular
    assert reader.object_metadata("pending/clip.mp4").etag == ETAG
    reader.bind_metadata_version("pending/clip.mp4", ETAG)
    assert reader.read_object_range("pending/clip.mp4", 0, 15) == b"x" * 16
    assert created[0]["endpoint_url"] == "https://server-origin.invalid"
    assert created[0]["config"].connect_timeout == 2
    assert created[0]["config"].read_timeout == 3
    assert created[0]["config"].retries["total_max_attempts"] == 1
    assert calls == [{"Bucket": "server-bucket", "Key": "server-prefix/pending/clip.mp4",
                      "Range": "bytes=0-15", "IfMatch": ETAG}]
    with pytest.raises(ValueError, match="different object"):
        reader.read_object_range("pending/other.mp4", 0, 15)


def test_public_video_quota_precedes_signing_and_provider_work(monkeypatch):
    # Explicit tight operator budget must still reject before provider work.
    monkeypatch.setenv("MEDIA_USER_BYTES_PER_DAY", "734003200")
    ledger, storage, bunny = MediaUploadLedger(), Storage(), Bunny()
    signed = []
    storage.create_direct_upload_url = lambda name, **kw: signed.append((name, kw)) or "https://r2.invalid/?signed"
    monkeypatch.setattr(router, "upload_ledger", ledger)
    monkeypatch.setattr(router, "configured_media_storage", lambda: storage)
    monkeypatch.setattr(router, "bunny_stream_enabled", lambda: True)
    monkeypatch.setattr(router, "BunnyStreamClient", lambda: (_ for _ in ()).throw(AssertionError("no provider before quota")))
    user = SimpleNamespace(id="alice", email_verified=True, premium=False)
    request = Request({"type": "http", "client": ("127.0.0.1", 1), "headers": []})
    payload = router.DirectMediaUploadCreateRequest(media_type="video", content_type="video/mp4", size_bytes=250 * 1024 * 1024)
    target = router.create_direct_media_upload(payload, request, user)
    assert target.upload.protocol == "put" and target.upload.headers["If-None-Match"] == "*"
    assert signed[0][1]["content_length"] == payload.size_bytes
    saved = ledger.get(target.id, "alice")
    assert saved.expected_bytes == ingest.MAX_SOCIAL_VIDEO_STORAGE_BYTES
    assert saved.chat_source_bytes == payload.size_bytes and saved.external_id is None
    assert target.thumbnail_upload is None
    for _ in range(11):
        with pytest.raises(HTTPException) as caught:
            router.create_direct_media_upload(payload, request, user)
        assert caught.value.status_code == 429
    with pytest.raises(HTTPException) as caught:
        router.create_direct_media_upload(payload, request, user)
    assert caught.value.status_code == 429 and len(signed) == 1
    assert len(ledger._memory) == 1


def test_public_video_import_is_single_fetch_and_accounts_actual_bytes(monkeypatch):
    saved, storage, bunny = video_row(), Storage(), Bunny()
    ledger = ledger_with(saved)
    monkeypatch.setattr(ingest, "mp4_bounded_metadata", lambda *a: (18.0, (1920, 1080)))
    result = ingest.complete_staged_video(saved, storage, ledger, bunny)
    assert result.status == "complete" and result.expected_bytes == 4096
    assert result.total_bytes == 4096 + saved.chat_source_bytes
    assert len(bunny.fetches) == 1 and bunny.fetches[0][2] == {"etag": ETAG}
    assert storage.signed[0][1]["etag"] == ETAG
    assert result.media_width == 1920


def test_ambiguous_import_is_not_resubmitted_and_missing_metadata_stays_pending(monkeypatch):
    saved, storage, bunny = video_row(), Storage(), Bunny()
    ledger = ledger_with(saved)
    monkeypatch.setattr(ingest, "mp4_bounded_metadata", lambda *a: (18.0, None))
    def timeout(*args, **kwargs):
        bunny.fetches.append(args)
        raise RuntimeError("response lost after provider accepted")
    bunny.fetch_validated_source = timeout
    with pytest.raises(HTTPException) as caught:
        ingest.complete_staged_video(saved, storage, ledger, bunny)
    assert caught.value.status_code == 425
    bunny.resolve = None
    for _ in range(3):
        with pytest.raises(HTTPException) as caught:
            ingest.complete_staged_video(ledger.get(saved.id, "alice"), storage, ledger, bunny)
        assert caught.value.status_code == 425
    assert len(bunny.fetches) == 1
    assert retained_upload_bytes(ledger.get(saved.id, "alice")) == saved.total_bytes
    bunny.resolve, bunny.video = VIDEO_ID, replace(bunny.video, encode_progress=20)
    with pytest.raises(HTTPException) as caught:
        ingest.complete_staged_video(ledger.get(saved.id, "alice"), storage, ledger, bunny)
    assert caught.value.status_code == 425
    assert ledger.get(saved.id, "alice").expected_bytes == saved.expected_bytes


def test_concurrent_public_completions_only_submit_one_import(monkeypatch):
    saved, storage, bunny = video_row(), Storage(), Bunny()
    ledger = ledger_with(saved)
    gate = Barrier(2)
    def metadata(*args):
        gate.wait(timeout=2)
        return 18.0, None
    monkeypatch.setattr(ingest, "mp4_bounded_metadata", metadata)
    bunny.resolve = None
    def complete():
        try:
            return ingest.complete_staged_video(saved, storage, ledger, bunny)
        except HTTPException as error:
            return error.status_code
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: complete(), range(2)))
    assert results == [425, 425]
    assert len(bunny.fetches) == 1
    assert ledger.get(saved.id, "alice").chat_import_state == "fetch_submitted"


@pytest.mark.parametrize("changes", [dict(size=1025), dict(content_type="image/png"), dict(etag=None)])
def test_public_video_source_mismatch_never_calls_provider(monkeypatch, changes):
    saved, storage, bunny = video_row(), Storage(), Bunny()
    ledger = ledger_with(saved)
    storage.meta = replace(storage.meta, **changes)
    monkeypatch.setattr(ingest, "mp4_bounded_metadata", lambda *a: (18.0, None))
    with pytest.raises(HTTPException) as caught:
        ingest.complete_staged_video(saved, storage, ledger, bunny)
    assert caught.value.status_code == 400
    assert bunny.fetches == [] and ledger.get(saved.id, "alice").status == "deletion_pending"


def test_oversize_encoded_output_remains_charged_until_grants_end_and_delete_succeeds(monkeypatch):
    saved, storage, bunny = video_row(), Storage(), Bunny()
    ledger = ledger_with(saved)
    bunny.video = replace(bunny.video, storage_size=ingest.MAX_SOCIAL_VIDEO_STORAGE_BYTES + 1)
    monkeypatch.setattr(ingest, "mp4_bounded_metadata", lambda *a: (18.0, None))
    with pytest.raises(HTTPException) as caught:
        ingest.complete_staged_video(saved, storage, ledger, bunny)
    assert caught.value.status_code == 413
    current = ledger.get(saved.id, "alice")
    assert current.status == "deletion_pending" and current.expected_bytes == bunny.video.storage_size
    monkeypatch.setattr(media_cleanup, "upload_ledger", ledger)
    monkeypatch.setattr(media_cleanup, "configured_media_storage", lambda: storage)
    monkeypatch.setattr(media_cleanup, "BunnyStreamClient", lambda: bunny)
    assert media_cleanup.run_media_cleanup().deleted == 0
    ledger._memory[saved.id] = replace(current, expires_at=NOW() - timedelta(seconds=1),
        chat_source_read_expires_at=NOW() - timedelta(seconds=1))
    bunny.delete_video = lambda _: (_ for _ in ()).throw(RuntimeError("provider unavailable"))
    assert media_cleanup.run_media_cleanup().failed == 1
    assert retained_upload_bytes(ledger.get(saved.id, "alice")) == bunny.video.storage_size
    bunny.delete_video = lambda identifier: bunny.deleted.append(identifier)
    assert media_cleanup.run_media_cleanup().deleted == 1
    assert bunny.deleted == [VIDEO_ID]
    assert retained_upload_bytes(ledger.get(saved.id, "alice")) == 0


def test_cleanup_never_releases_an_unknown_fetch(monkeypatch):
    saved, storage, bunny = video_row(status="deletion_pending", chat_import_state="fetch_started",
        expires_at=NOW() - timedelta(seconds=1), chat_source_read_expires_at=NOW() - timedelta(seconds=1)), Storage(), Bunny()
    ledger = ledger_with(saved)
    bunny.resolve = None
    monkeypatch.setattr(media_cleanup, "upload_ledger", ledger)
    monkeypatch.setattr(media_cleanup, "configured_media_storage", lambda: storage)
    monkeypatch.setattr(media_cleanup, "BunnyStreamClient", lambda: bunny)
    assert media_cleanup.run_media_cleanup().failed == 1
    assert retained_upload_bytes(ledger.get(saved.id, "alice")) == saved.expected_bytes
    bunny.resolve = VIDEO_ID
    assert media_cleanup.run_media_cleanup().deleted == 1
    assert bunny.deleted == [VIDEO_ID]
    assert retained_upload_bytes(ledger.get(saved.id, "alice")) == 0


def test_public_fetch_api_uses_fixed_endpoint_etag_and_exact_title(monkeypatch):
    client = object.__new__(BunnyStreamClient)
    client.library_id, client.api_key, client.timeout = "123", "fixture", 1
    calls = []
    def post(url, **kw):
        calls.append((url, kw))
        return httpx.Response(200, json={"success": True, "statusCode": 200}, request=httpx.Request("POST", url))
    monkeypatch.setattr("app.core.bunny_stream.httpx.post", post)
    client.fetch_validated_source("https://r2.invalid/object?signature=fixture", "TYDES social media_0123456789abcdef", etag=ETAG)
    assert calls[0][0] == "https://video.bunnycdn.com/library/123/videos/fetch"
    assert calls[0][1]["json"]["headers"] == {"If-Match": ETAG}
    with pytest.raises(ValueError):
        client.fetch_validated_source("https://r2.invalid/object?signature=fixture", "TYDES private chat_media_" + "a" * 32, etag=ETAG)
    assert len(calls) == 1
    with pytest.raises(RuntimeError, match="protected R2"):
        client.create_upload("unbounded grant", expires_seconds=3600)


def test_bounded_duration_probe_never_reads_video_samples():
    mvhd = (28).to_bytes(4, "big") + b"mvhd" + b"\0" * 12 + (1000).to_bytes(4, "big") + (18000).to_bytes(4, "big")
    moov = (len(mvhd) + 8).to_bytes(4, "big") + b"moov" + mvhd
    mdat_size, calls = 250 * 1024 * 1024, []
    def read(name, start, end):
        calls.append((start, end))
        if start == 0:
            return mdat_size.to_bytes(4, "big") + b"mdat" + b"\0" * 8
        return moov[:end - start + 1]
    duration, _ = mp4_bounded_metadata(SimpleNamespace(read_object_range=read), "clip", mdat_size + len(moov))
    assert duration == 18 and sum(end - start + 1 for start, end in calls) < 1024


class RowDatabase:
    """Transactional row-codec/SQL-transition fake; never connects to a DB."""
    def __init__(self, *rows):
        self.rows = {row.id: asdict(row) for row in rows}
        self.statements = []
        self.fail_commit = False

    @contextmanager
    def connect(self):
        before = deepcopy(self.rows)
        try:
            yield self
            if self.fail_commit:
                raise OSError("simulated commit failure")
        except BaseException:
            self.rows = before
            raise

    @contextmanager
    def transaction(self):
        yield

    def execute(self, sql, params=()):
        self.statements.append((sql, params))
        query, one, many = " ".join(sql.split()), None, []
        if query.startswith("SELECT *") and "id=ANY" in query:
            ids, user = params
            many = [deepcopy(self.rows[id]) for id in sorted(ids)
                    if id in self.rows and self.rows[id]["user_id"] == user]
        elif query.startswith("SELECT *"):
            identifier, user = params
            if identifier in self.rows and self.rows[identifier]["user_id"] == user:
                one = deepcopy(self.rows[identifier])
        elif query.startswith("UPDATE") and "status='used'" in query:
            ids, user = params
            for id in ids:
                if id in self.rows and self.rows[id]["user_id"] == user:
                    self.rows[id]["status"] = "used"
        elif query.startswith("UPDATE") and "SET status='deletion_pending'" in query:
            identifier, user = params[:2]
            current = self.rows.get(identifier)
            if current and current["user_id"] == user:
                if len(params) == 5:
                    allowed = (current["status"] == params[2] and current["purpose"] == "social"
                        and current["expires_at"] <= params[3]
                        and (current["chat_source_read_expires_at"] or current["expires_at"]) <= params[4])
                else:
                    allowed = True
                if allowed:
                    current["status"] = "deletion_pending"
                    one = deepcopy(current)
        elif query.startswith("UPDATE"):
            identifier, user = params[-2:]
            if identifier in self.rows and self.rows[identifier]["user_id"] == user:
                assignments = re.findall(r"(\w+)=%s", query.split("WHERE", 1)[0])
                assert len(assignments) == len(params) - 2
                self.rows[identifier].update(zip(assignments, params[:-2]))
        else:
            raise AssertionError(query)
        return SimpleNamespace(fetchone=lambda: one, fetchall=lambda: many)


def sql_ledger(database):
    ledger = object.__new__(MediaUploadLedger)
    ledger.database_url = "postgresql://fixture.invalid/not-connected"
    ledger._connect = database.connect
    return ledger


def test_postgres_import_intent_commit_failure_cannot_trigger_fetch(monkeypatch):
    saved, database, storage, bunny = video_row(), RowDatabase(video_row()), Storage(), Bunny()
    ledger = sql_ledger(database)
    monkeypatch.setattr(ingest, "mp4_bounded_metadata", lambda *a: (18.0, None))
    database.fail_commit = True
    with pytest.raises(HTTPException) as caught:
        ingest.complete_staged_video(saved, storage, ledger, bunny)
    assert caught.value.status_code == 425 and bunny.fetches == []
    database.fail_commit = False
    assert ledger.get(saved.id, "alice").chat_import_state == "staged"
    result = ingest.complete_staged_video(ledger.get(saved.id, "alice"), storage, ledger, bunny)
    assert result.status == "complete" and result.expected_bytes == 4096
    restarted = sql_ledger(database).get(saved.id, "alice")
    assert restarted.total_bytes == 5120 and restarted.external_id == VIDEO_ID
    assert restarted.chat_source_read_expires_at is not None
    assert any("FOR UPDATE" in sql for sql, _ in database.statements)


def test_postgres_promotion_commit_failure_retries_immutable_copies():
    saved, database = row(), RowDatabase(row())
    ledger, copies = sql_ledger(database), []
    def promote(row):
        copies.append(row.final_name)
        return 1200, 800
    database.fail_commit = True
    with pytest.raises(OSError):
        ledger.promote_social_upload(saved.id, "alice", promote)
    database.fail_commit = False
    assert ledger.get(saved.id, "alice").status == "pending"
    assert ledger.promote_social_upload(saved.id, "alice", promote).status == "complete"
    assert len(copies) == 2


def test_postgres_attach_set_is_atomic_and_cancel_cannot_release_used_bytes():
    saved = row(status="complete", expires_at=NOW() - timedelta(seconds=1))
    database = RowDatabase(saved)
    ledger = sql_ledger(database)
    with pytest.raises(ValueError):
        ledger.mark_used("alice", [saved.id, "missing"])
    assert ledger.get(saved.id, "alice").status == "complete"
    ledger.mark_used("alice", [saved.id])
    assert ledger.get(saved.id, "alice").status == "used"
    with pytest.raises(ValueError):
        ledger.cancel_social_upload(saved.id, "alice")
    assert not ledger.claim_social_cleanup(saved.id, "alice", "complete")
    assert retained_upload_bytes(ledger.get(saved.id, "alice")) == 220


def test_public_video_transitions_never_accept_private_message_rows():
    saved = video_row(purpose="chat", storage_provider="chat_bunny")
    for ledger in (ledger_with(saved), sql_ledger(RowDatabase(saved))):
        with pytest.raises(ValueError, match="unavailable"):
            ledger.bind_social_video_import(saved.id, "alice", VIDEO_ID, "public", "public")
        assert ledger.cancel_social_upload(saved.id, "alice") is None
        assert ledger.get(saved.id, "alice") == saved
