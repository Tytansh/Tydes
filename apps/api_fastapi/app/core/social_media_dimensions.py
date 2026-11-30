"""Bounded, on-demand geometry repair for older social attachments.

Normal feed reads never contact a media provider. Successful repairs patch the
post once; unavailable headers/provider metadata get a bounded failure backoff.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import os
import re
from threading import Lock
import time
from urllib.parse import urlsplit
from uuid import UUID

import httpx

from app.core.bunny_stream import BunnyStreamClient
from app.core.image_metadata import IMAGE_HEADER_MAX_BYTES, image_display_dimensions
from app.core.media_storage import R2MediaStorage, configured_media_storage
from app.core.media_uploads import upload_ledger
from app.core.models import SocialMediaAttachment, SocialPost
from app.core.rate_limit import RateLimitRule, api_rate_limiter
from app.core.store import store
from app.core.video_metadata import mp4_display_dimensions


RETRY_AFTER_SECONDS = 300
_MAX_BACKOFF_ENTRIES = 2048
_backoff: OrderedDict[tuple[str, str, str], float] = OrderedDict()
_in_flight: set[tuple[str, str, str]] = set()
_lock = Lock()


@dataclass(frozen=True)
class _PublicAsset:
    provider: str
    identifier: str


def with_verified_upload_dimensions(posts: list[SocialPost]) -> list[SocialPost]:
    """Use known durable ledger sizes in one batch, without external probes."""
    candidates = [item.id for post in posts for item in post.media
                  if not item.dimensions_verified or _valid_size(item.width, item.height) is None]
    if not candidates:
        return posts
    try:
        rows = {row.id: row for row in upload_ledger.get_completed_social_batch(candidates)}
    except Exception:
        return posts
    result = []
    for post in posts:
        media = []
        for item in post.media:
            row = rows.get(item.id)
            size = _valid_size(row.media_width, row.media_height) if row is not None else None
            if (size is not None and row.user_id == post.user_id and row.media_type == item.media_type
                    and row.public_url == item.url and row.thumbnail_public_url == item.thumbnail_url):
                item = item.model_copy(update={"width": size[0], "height": size[1], "dimensions_verified": True})
            media.append(item)
        result.append(post.model_copy(update={"media": media}))
    return result


def resolve_post_media_dimensions(post: SocialPost, viewer_id: str) -> dict[str, object]:
    resolved = []
    for item in post.media[:3]:
        size = _valid_size(item.width, item.height)
        verified = bool(item.dimensions_verified and size is not None)
        if not verified:
            measured = _resolve_one(post, item, viewer_id)
            if measured is not None:
                size, verified = measured, True
        resolved.append({
            "id": item.id,
            "width": size[0] if size is not None else None,
            "height": size[1] if size is not None else None,
            "dimensions_verified": verified,
        })
    return {
        "post_id": post.id,
        "media": resolved,
        "retry_after_seconds": RETRY_AFTER_SECONDS if any(
            not item["dimensions_verified"] for item in resolved
        ) else None,
    }


def _resolve_one(post: SocialPost, item: SocialMediaAttachment, viewer_id: str) -> tuple[int, int] | None:
    key = post.id, item.id, item.url
    with _lock:
        until = _backoff.get(key)
        if until is not None:
            if until > time.monotonic():
                _backoff.move_to_end(key)
                return None
            del _backoff[key]
        if key in _in_flight:
            return None
        _in_flight.add(key)
    succeeded = False
    try:
        row = upload_ledger.get(item.id, post.user_id)
        if row is not None and (row.purpose != "social" or row.status not in {"complete", "used"}
                               or row.media_type != item.media_type or row.public_url != item.url
                               or row.thumbnail_public_url != item.thumbnail_url):
            return None
        asset = None if row is not None else _legacy_public_asset(post, item)
        if row is None and asset is None:
            return None
        size = _valid_size(row.media_width, row.media_height) if row is not None else None
        if size is None:
            # Limits are paid only when an actual external probe is needed.
            # A successful repair is persisted and bypasses these next time.
            api_rate_limiter.enforce(
                RateLimitRule("social:media-dimensions:user", viewer_id, 60, 60),
                RateLimitRule("social:media-dimensions:object", item.id, 6, 3600),
                RateLimitRule("social:media-dimensions:global", "all", 1200, 3600),
            )
            provider = row.storage_provider if row is not None else asset.provider
            identifier = (row.external_id or row.final_name) if row is not None else asset.identifier
            if provider == "bunny_stream" and item.media_type == "video":
                bunny = BunnyStreamClient()
                bunny.timeout = httpx.Timeout(3.0, connect=2.0)
                video = bunny.get_video(identifier)
                if not video.ready or video.failed:
                    return None
                size = _valid_size(video.width, video.height)
            elif provider == "r2":
                if not isinstance(configured_media_storage(), R2MediaStorage):
                    return None
                probe = R2MediaStorage(metadata_probe=True)
                object_name = row.final_name if row is not None else identifier
                # A completed ledger already verified these fields. Pre-ledger
                # assets need one HEAD against our own public bucket first.
                metadata = None if row is not None else probe.object_metadata(object_name)
                object_bytes = row.expected_bytes if row is not None else metadata.size
                content_type = row.content_type if row is not None else metadata.content_type.split(";", 1)[0].lower()
                if object_bytes <= 0 or object_bytes > 250 * 1024 * 1024:
                    return None
                if item.media_type == "photo" and content_type in {"image/jpeg", "image/png", "image/webp"}:
                    header = probe.read_object_range(
                        object_name, 0, min(IMAGE_HEADER_MAX_BYTES, object_bytes) - 1,
                    )
                    size = image_display_dimensions(header, content_type)
                elif item.media_type == "video" and content_type in {"video/mp4", "video/quicktime", "video/x-m4v"}:
                    size = mp4_display_dimensions(probe, object_name, object_bytes)
        if size is None:
            return None
        succeeded = store.update_post_media_dimensions(
            post.id, post.user_id, item.id, item.url, width=size[0], height=size[1],
        )
        return size if succeeded else None
    except Exception:
        # Metadata failure must not break feed playback or leak provider error
        # bodies/credentials. A future bounded attempt can retry the repair.
        return None
    finally:
        with _lock:
            _in_flight.discard(key)
            if succeeded:
                _backoff.pop(key, None)
            else:
                _backoff[key] = time.monotonic() + RETRY_AFTER_SECONDS
                _backoff.move_to_end(key)
                while len(_backoff) > _MAX_BACKOFF_ENTRIES:
                    _backoff.popitem(last=False)


def _valid_size(width: object, height: object) -> tuple[int, int] | None:
    if (type(width) is int and type(height) is int
            and 0 < width <= 32768 and 0 < height <= 32768):
        return width, height
    return None


def _legacy_public_asset(post: SocialPost, item: SocialMediaAttachment) -> _PublicAsset | None:
    """Recognize only generated assets on our configured PUBLIC providers.

    This is invoked only for a persisted, visibility-checked post with no ledger
    row. It never performs an HTTP GET to a caller's URL: Bunny uses its fixed
    public-library API and R2 uses a generated key in its fixed public bucket.
    """
    try:
        url = urlsplit(item.url)
        if (url.scheme != "https" or not url.hostname or url.netloc.lower() != url.hostname.lower()
                or url.query or url.fragment or "%" in url.path or "\\" in url.path
                or any(part in {".", ".."} for part in url.path.split("/"))):
            return None
        public_bunny = os.getenv("BUNNY_STREAM_CDN_HOSTNAME", "").strip().strip("/").lower()
        private_bunny = os.getenv("CHAT_BUNNY_STREAM_CDN_HOSTNAME", "").strip().strip("/").lower()
        if item.media_type == "video" and public_bunny and url.hostname.lower() == public_bunny:
            public_library = os.getenv("BUNNY_STREAM_LIBRARY_ID", "").strip()
            private_library = os.getenv("CHAT_BUNNY_STREAM_LIBRARY_ID", "").strip()
            if public_bunny == private_bunny or (public_library and public_library == private_library):
                return None
            parts = url.path.strip("/").split("/")
            if len(parts) != 2 or parts[1] not in {"playlist.m3u8", "play_240p.mp4", "play_360p.mp4",
                                                  "play_480p.mp4", "play_720p.mp4", "play_1080p.mp4"}:
                return None
            identifier = str(UUID(parts[0]))
            if identifier != parts[0] or url.path != f"/{identifier}/{parts[1]}":
                return None
            return _PublicAsset("bunny_stream", identifier)

        public_url = os.getenv("CLOUDFLARE_R2_PUBLIC_URL", "").strip().rstrip("/")
        public_bucket = os.getenv("CLOUDFLARE_R2_BUCKET", "").strip()
        private_bucket = os.getenv("CHAT_R2_PRIVATE_BUCKET", "").strip()
        if (not public_url or not public_bucket or public_bucket == private_bucket
                or not item.url.startswith(public_url + "/")):
            return None
        base = urlsplit(public_url)
        if base.scheme != "https" or base.query or base.fragment or base.netloc != url.netloc:
            return None
        key = item.url[len(public_url) + 1:]
        prefix = os.getenv("CLOUDFLARE_R2_PREFIX", "uploads").strip("/")
        if prefix:
            if not key.startswith(prefix + "/"):
                return None
            key = key[len(prefix) + 1:]
        if not re.fullmatch(r"media_[0-9a-f]{10,32}", item.id):
            return None
        extensions = r"(?:jpg|jpeg|png|webp)" if item.media_type == "photo" else r"(?:mp4|mov|m4v)"
        filename = re.escape(item.id) + r"\." + extensions
        owner_path = hashlib.sha256(post.user_id.encode("utf-8")).hexdigest()[:16]
        if (re.fullmatch(filename, key) is None
                and re.fullmatch(r"media/" + owner_path + r"/" + filename, key) is None):
            return None
        return _PublicAsset("r2", key)
    except (ValueError, TypeError):
        return None
