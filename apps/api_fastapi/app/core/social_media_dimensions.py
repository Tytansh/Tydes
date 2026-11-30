"""Bounded, on-demand geometry repair for older social attachments.

Normal feed reads never contact a media provider. Successful repairs patch the
post once; unavailable headers/provider metadata get a bounded failure backoff.
"""
from __future__ import annotations

from collections import OrderedDict
from threading import Lock
import time

import httpx

from app.core.bunny_stream import BunnyStreamClient
from app.core.image_metadata import IMAGE_HEADER_MAX_BYTES, image_display_dimensions
from app.core.media_storage import R2MediaStorage, configured_media_storage
from app.core.media_uploads import upload_ledger
from app.core.models import SocialMediaAttachment, SocialPost
from app.core.rate_limit import RateLimitRule, api_rate_limiter
from app.core.store import store


RETRY_AFTER_SECONDS = 300
_MAX_BACKOFF_ENTRIES = 2048
_backoff: OrderedDict[tuple[str, str, str], float] = OrderedDict()
_in_flight: set[tuple[str, str, str]] = set()
_lock = Lock()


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
        if (row is None or row.purpose != "social" or row.status not in {"complete", "used"}
                or row.media_type != item.media_type or row.public_url != item.url
                or row.thumbnail_public_url != item.thumbnail_url):
            return None
        size = _valid_size(row.media_width, row.media_height)
        if size is None:
            # Limits are paid only when an actual external probe is needed.
            # A successful repair is persisted and bypasses these next time.
            api_rate_limiter.enforce(
                RateLimitRule("social:media-dimensions:user", viewer_id, 60, 60),
                RateLimitRule("social:media-dimensions:object", row.id, 6, 3600),
                RateLimitRule("social:media-dimensions:global", "all", 1200, 3600),
            )
            if row.storage_provider == "bunny_stream" and row.media_type == "video":
                bunny = BunnyStreamClient()
                bunny.timeout = httpx.Timeout(3.0, connect=2.0)
                video = bunny.get_video(row.external_id or row.final_name)
                if not video.ready or video.failed:
                    return None
                size = _valid_size(video.width, video.height)
            elif row.storage_provider == "r2" and row.media_type == "photo":
                if not isinstance(configured_media_storage(), R2MediaStorage):
                    return None
                if row.expected_bytes <= 0:
                    return None
                probe = R2MediaStorage(metadata_probe=True)
                header = probe.read_object_range(
                    row.final_name, 0, min(IMAGE_HEADER_MAX_BYTES, row.expected_bytes) - 1,
                )
                size = image_display_dimensions(header, row.content_type)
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
