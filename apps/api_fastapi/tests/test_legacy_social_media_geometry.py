from dataclasses import replace
import hashlib
from pathlib import Path
import struct
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core import social_media_dimensions as geometry
from app.core.bunny_stream import BunnyVideo
from app.core.media_storage import R2MediaStorage
from app.core.media_uploads import MediaUploadLedger
from app.core.video_metadata import (
    MP4_DIMENSION_MAX_METADATA_BYTES,
    MP4_DIMENSION_MAX_TOP_LEVEL_BOXES,
    mp4_display_dimensions,
)
from test_social_media_geometry import attachment, png, post, reservation, use_ledger


VIDEO_ID = "ba583569-9f03-4c8b-8ce3-d742f9167c30"
MEDIA_ID = "media_aabbcc0011223344"


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    geometry._backoff.clear()
    geometry._in_flight.clear()
    geometry.api_rate_limiter.clear()
    monkeypatch.setenv("BUNNY_STREAM_CDN_HOSTNAME", "public.b-cdn.net")
    monkeypatch.setenv("BUNNY_STREAM_LIBRARY_ID", "111111")
    monkeypatch.setenv("CHAT_BUNNY_STREAM_CDN_HOSTNAME", "private.b-cdn.net")
    monkeypatch.setenv("CHAT_BUNNY_STREAM_LIBRARY_ID", "222222")
    monkeypatch.setenv("CLOUDFLARE_R2_PUBLIC_URL", "https://media.example")
    monkeypatch.setenv("CLOUDFLARE_R2_BUCKET", "public-photos")
    monkeypatch.setenv("CHAT_R2_PRIVATE_BUCKET", "private-message-photos")
    monkeypatch.setenv("CLOUDFLARE_R2_PREFIX", "uploads")
    monkeypatch.setattr(geometry, "upload_ledger", MediaUploadLedger())
    yield
    geometry._backoff.clear()
    geometry._in_flight.clear()
    geometry.api_rate_limiter.clear()


def legacy_video(url=None):
    return attachment().model_copy(update={"id": MEDIA_ID,
        "url": url or f"https://public.b-cdn.net/{VIDEO_ID}/playlist.m3u8"})


@pytest.mark.parametrize("leaf", ["playlist.m3u8", "play_240p.mp4", "play_360p.mp4", "play_480p.mp4", "play_720p.mp4", "play_1080p.mp4"])
def test_legacy_bunny_only_fixed_public_library_api_is_used(monkeypatch, leaf):
    current = post(legacy_video(f"https://public.b-cdn.net/{VIDEO_ID}/{leaf}"))
    calls = []
    patches = []
    class Provider:
        def get_video(self, identifier):
            calls.append(identifier)
            return BunnyVideo(identifier, 3, 18, width=1920, height=1080)
    monkeypatch.setattr(geometry, "BunnyStreamClient", Provider)
    monkeypatch.setattr(geometry.store, "update_post_media_dimensions",
                        lambda *a, **k: patches.append((a, k)) or True)
    result = geometry.resolve_post_media_dimensions(current, "viewer")
    assert result["media"][0]["dimensions_verified"] is True
    assert (result["media"][0]["width"], result["media"][0]["height"]) == (1920, 1080)
    assert calls == [VIDEO_ID]
    assert patches[0][0][3] == current.media[0].url


@pytest.mark.parametrize("url", [
    f"https://private.b-cdn.net/{VIDEO_ID}/playlist.m3u8",
    f"https://public.b-cdn.net.attacker.invalid/{VIDEO_ID}/playlist.m3u8",
    f"http://public.b-cdn.net/{VIDEO_ID}/playlist.m3u8",
    f"https://attacker.invalid/{VIDEO_ID}/playlist.m3u8",
    f"https://public.b-cdn.net:443/{VIDEO_ID}/playlist.m3u8",
    f"https://account@public.b-cdn.net/{VIDEO_ID}/playlist.m3u8",
    f"https://public.b-cdn.net/{VIDEO_ID}/playlist.m3u8?token=anything",
    f"https://public.b-cdn.net/{VIDEO_ID}/playlist.m3u8#fragment",
    f"https://public.b-cdn.net/{VIDEO_ID}/../{VIDEO_ID}/playlist.m3u8",
    f"https://public.b-cdn.net/%2e%2e/{VIDEO_ID}/playlist.m3u8",
    f"https://public.b-cdn.net//{VIDEO_ID}/playlist.m3u8",
    f"https://public.b-cdn.net/{VIDEO_ID}/playlist.m3u8/",
    f"https://public.b-cdn.net/{VIDEO_ID}/original",
    "https://public.b-cdn.net/arbitrary-id/playlist.m3u8",
])
def test_legacy_bunny_rejects_private_or_arbitrary_urls_without_network(monkeypatch, url):
    monkeypatch.setattr(geometry, "BunnyStreamClient", lambda: pytest.fail("No provider calls"))
    monkeypatch.setattr(geometry, "configured_media_storage", lambda: pytest.fail("No storage calls"))
    assert geometry._legacy_public_asset(post(), legacy_video(url)) is None
    assert geometry.resolve_post_media_dimensions(post(legacy_video(url)), "viewer")["media"][0]["dimensions_verified"] is False


@pytest.mark.parametrize("collision", ["host", "library"])
def test_bunny_public_private_configuration_collision_fails_closed(monkeypatch, collision):
    monkeypatch.setenv("CHAT_BUNNY_STREAM_CDN_HOSTNAME" if collision == "host" else "CHAT_BUNNY_STREAM_LIBRARY_ID",
                       "public.b-cdn.net" if collision == "host" else "111111")
    assert geometry._legacy_public_asset(post(), legacy_video()) is None


@pytest.mark.parametrize("modern", [True, False])
def test_legacy_r2_photo_is_bound_to_generated_attachment_filename_and_owner(monkeypatch, modern):
    owner = hashlib.sha256(b"alice").hexdigest()[:16]
    relative = f"media/{owner}/{MEDIA_ID}.png" if modern else f"{MEDIA_ID}.png"
    item = legacy_video(f"https://media.example/uploads/{relative}").model_copy(update={"media_type": "photo"})
    calls = []
    class Storage(R2MediaStorage):
        def __init__(self, *, metadata_probe=False):
            self.metadata_probe = metadata_probe
        def object_metadata(self, name):
            assert self.metadata_probe is True
            calls.append(("head", name))
            return SimpleNamespace(size=100, content_type="image/png")
        def read_object_range(self, name, start, end):
            calls.append(("range", name, start, end))
            return png(1920, 1080)
    monkeypatch.setattr(geometry, "configured_media_storage", Storage)
    monkeypatch.setattr(geometry, "R2MediaStorage", Storage)
    monkeypatch.setattr(geometry.store, "update_post_media_dimensions", lambda *a, **k: True)
    result = geometry.resolve_post_media_dimensions(post(item), "viewer")
    assert result["media"][0]["dimensions_verified"] is True
    assert calls == [("head", relative), ("range", relative, 0, 99)]
    if modern:
        assert geometry._legacy_public_asset(post(item).model_copy(update={"user_id": "mallory"}), item) is None


@pytest.mark.parametrize("path", [
    "pending/media_aabbcc0011223344.png", "chat/media_aabbcc0011223344.png",
    "media/media_aabbcc0011223344.png", "media_aabbcc0011223344_thumb.png",
    "media_aabbcc0011223345.png", "arbitrary.png", "../media_aabbcc0011223344.png",
    "media_aabbcc0011223344.png?download=1", "media_aabbcc0011223344.png#private",
])
def test_legacy_r2_rejects_unregistered_or_private_key_patterns_without_network(path):
    item = legacy_video(f"https://media.example/uploads/{path}").model_copy(update={"media_type": "photo"})
    assert geometry._legacy_public_asset(post(item), item) is None


def test_r2_shared_private_bucket_configuration_is_rejected(monkeypatch):
    monkeypatch.setenv("CHAT_R2_PRIVATE_BUCKET", "public-photos")
    item = legacy_video(f"https://media.example/uploads/{MEDIA_ID}.png").model_copy(update={"media_type": "photo"})
    assert geometry._legacy_public_asset(post(item), item) is None


def atom(kind, payload):
    return struct.pack(">I4s", len(payload) + 8, kind) + payload


def movie(width=1920, height=1080, *, rotation=0, version=0, handler=b"vide"):
    prefix = bytes([version, 0, 0, 7]) + b"\x00" * (36 if version == 0 else 48)
    a, b, c, d = {
        0: (65536, 0, 0, 65536),
        90: (0, 65536, -65536, 0),
        180: (-65536, 0, 0, -65536),
        270: (0, -65536, 65536, 0),
    }[rotation]
    matrix = struct.pack(">9i", a, b, 0, c, d, 0, 0, 0, 1 << 30)
    tkhd = atom(b"tkhd", prefix + matrix + struct.pack(">II", width << 16, height << 16))
    hdlr = atom(b"hdlr", b"\x00" * 8 + handler + b"\x00" * 12)
    return atom(b"moov", atom(b"trak", tkhd + atom(b"mdia", hdlr)))


class RangeStorage:
    def __init__(self, values):
        self.values = values
        self.reads = []
    def read_object_range(self, name, start, end):
        self.reads.append((name, start, end))
        if end - start + 1 > MP4_DIMENSION_MAX_METADATA_BYTES:
            pytest.fail("Attempted full video download")
        return self.values[start:end + 1]


@pytest.mark.parametrize("version", [0, 1])
@pytest.mark.parametrize("rotation,expected", [(0, (1920, 1080)), (90, (1080, 1920)), (180, (1920, 1080)), (270, (1080, 1920))])
def test_mp4_dimensions_are_video_track_display_oriented_with_bounded_range_reads(version, rotation, expected):
    # A large mdat must be skipped by its header, never read or decoded.
    ftyp = atom(b"ftyp", b"isom\x00\x00\x00\x01isom")
    mdat = atom(b"mdat", b"\x00" * (2 * 1024 * 1024))
    data = ftyp + mdat + movie(rotation=rotation, version=version)
    storage = RangeStorage(data)
    assert mp4_display_dimensions(storage, "asset.mp4", len(data)) == expected
    assert len(storage.reads) == 4
    assert all(end - start < 16 for _, start, end in storage.reads[:-1])
    assert storage.reads[-1][1] == len(ftyp) + len(mdat)


def test_mp4_rejects_audio_only_invalid_or_oversized_metadata_without_video_download():
    for data in [movie(handler=b"soun"), b"malformed", movie(width=0),
                 atom(b"moov", b"\x00" * MP4_DIMENSION_MAX_METADATA_BYTES)]:
        storage = RangeStorage(data)
        assert mp4_display_dimensions(storage, "asset.mp4", len(data)) is None
    storage = RangeStorage(atom(b"free", b"") * (MP4_DIMENSION_MAX_TOP_LEVEL_BOXES + 5))
    assert mp4_display_dimensions(storage, "asset.mp4", len(storage.values)) is None
    assert len(storage.reads) == MP4_DIMENSION_MAX_TOP_LEVEL_BOXES


@pytest.mark.parametrize("with_ledger", [True, False])
def test_legacy_r2_video_repair_uses_mp4_headers_with_or_without_ledger(monkeypatch, with_ledger):
    data = atom(b"ftyp", b"isom") + movie(1920, 1080)
    relative = f"{MEDIA_ID}.mp4"
    item = legacy_video(f"https://media.example/uploads/{relative}")
    if with_ledger:
        row = replace(reservation(), id=item.id, storage_provider="r2", public_url=item.url,
                      final_name=relative, expected_bytes=len(data))
        use_ledger(monkeypatch, row)
    reads = []
    class Storage(R2MediaStorage):
        def __init__(self, *, metadata_probe=False): pass
        def object_metadata(self, name):
            assert not with_ledger
            return SimpleNamespace(size=len(data), content_type="video/mp4")
        def read_object_range(self, name, start, end):
            reads.append((name, start, end))
            return data[start:end + 1]
    monkeypatch.setattr(geometry, "configured_media_storage", Storage)
    monkeypatch.setattr(geometry, "R2MediaStorage", Storage)
    monkeypatch.setattr(geometry.store, "update_post_media_dimensions", lambda *a, **k: True)
    result = geometry.resolve_post_media_dimensions(post(item), "viewer")
    assert result["media"][0]["dimensions_verified"] is True
    assert (result["media"][0]["width"], result["media"][0]["height"]) == (1920, 1080)
    assert len(reads) == 3
