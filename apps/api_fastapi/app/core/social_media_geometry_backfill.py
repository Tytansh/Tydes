"""One bounded, nonblocking metadata repair pass per server startup.

No cron, feed request hook, media-byte migration, user/account scan or public
data export is involved. Verified post dimensions make later passes no-ops.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import time

from app.core.models import SocialMediaAttachment, SocialPost
from app.core.social_media_dimensions import resolve_post_media_dimensions
from app.core.store import store


logger = logging.getLogger(__name__)
STARTUP_GEOMETRY_POST_LIMIT = 50
STARTUP_GEOMETRY_WORKERS = 2
STARTUP_GEOMETRY_BUDGET_SECONDS = 30.0


async def backfill_recent_media_geometry() -> None:
    repository = store.postgres_social
    if repository is None:
        return
    deadline = time.monotonic() + STARTUP_GEOMETRY_BUDGET_SECONDS
    try:
        async with asyncio.timeout(STARTUP_GEOMETRY_BUDGET_SECONDS):
            sources = await asyncio.to_thread(
                repository.list_unverified_single_media_sources,
                limit=STARTUP_GEOMETRY_POST_LIMIT,
            )
            queue = asyncio.Queue()
            for source in sources[:STARTUP_GEOMETRY_POST_LIMIT]:
                queue.put_nowait(source)

            async def worker() -> None:
                while time.monotonic() < deadline:
                    try:
                        source = queue.get_nowait()
                    except asyncio.QueueEmpty:
                        return
                    try:
                        item = SocialMediaAttachment.model_validate(source["media"])
                        if item.dimensions_verified:
                            continue
                        # This internal projection intentionally has no account
                        # profile, caption or follower list; the resolver uses
                        # only persisted post/owner IDs and the stored asset.
                        post = SocialPost(
                            id=source["id"], user_id=source["user_id"],
                            author_name="", post_type="general", body="",
                            created_at=datetime.now(timezone.utc), media=[item],
                        )
                        await asyncio.to_thread(
                            resolve_post_media_dimensions, post,
                            "system:startup-media-geometry",
                        )
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        # Failure affects only this metadata candidate. Do not
                        # log provider URLs, request data or private captions.
                        continue

            await asyncio.gather(*(worker() for _ in range(STARTUP_GEOMETRY_WORKERS)))
    except asyncio.CancelledError:
        raise
    except TimeoutError:
        # Stops scheduling after 30 seconds. At most two already-started probes
        # may finish their existing bounded provider/DB work in the background.
        return
    except Exception:
        logger.warning("Startup media geometry repair deferred")
