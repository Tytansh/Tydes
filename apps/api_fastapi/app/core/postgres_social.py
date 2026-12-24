from __future__ import annotations

from datetime import date, datetime, timezone
import os
from typing import Any, Literal

from fastapi import HTTPException

from app.core.models import (
    DEMO_SOCIAL_USER_IDS,
    EventChatMessage,
    SocialComment,
    SocialEngagementState,
    SocialNotification,
    SocialPost,
    SocialReport,
    SocialRepost,
    User,
)
from app.core.feed_pagination import FeedEntry, FeedWindow, feed_datetime
from app.core.event_pagination import EventWindow


class PostgresSocialRepository:
    def __init__(self, database_url: str) -> None:
        self.database_url = database_url
        self._ensure_schema()

    @classmethod
    def from_env(cls) -> "PostgresSocialRepository | None":
        database_url = os.getenv("DATABASE_URL", "").strip()
        if not database_url:
            return None
        return cls(database_url)

    def bootstrap_from_state(
        self,
        *,
        posts: list[SocialPost],
        comments: list[SocialComment],
        engagement_state: SocialEngagementState,
        user_id: str,
    ) -> None:
        if self.post_count() > 0:
            return
        for post in posts:
            self.save_post(post)
        for comment in comments:
            if self.get_post(comment.post_id) is not None:
                self.save_comment(comment)
        for post_id in engagement_state.liked_post_ids:
            if self.get_post(post_id) is not None:
                self.set_post_like(user_id, post_id, True)
        for repost in engagement_state.reposts:
            if self.get_post(repost.post_id) is not None:
                self.set_repost(user_id, repost.post_id, True, repost.created_at)
        if not engagement_state.reposts:
            for post_id in engagement_state.reposted_post_ids:
                post = self.get_post(post_id)
                if post is not None:
                    self.set_repost(user_id, post_id, True, post.created_at)
        for comment_id in engagement_state.liked_comment_ids:
            if self.get_comment(comment_id) is not None:
                self.set_comment_like(user_id, comment_id, True)
        for post_id in engagement_state.rsvp_post_ids:
            if self.get_post(post_id) is not None:
                self.set_rsvp(user_id, post_id, True)

    def post_count(self) -> int:
        with self._connect() as connection:
            row = connection.execute("SELECT COUNT(*) AS count FROM social_posts").fetchone()
        return int(row["count"])

    def list_posts(
        self,
        limit: int | None = None,
        viewer_user_id: str | None = None,
        upcoming_events_since: date | None = None,
    ) -> list[SocialPost]:
        viewer_id = (viewer_user_id or "").strip()
        query = """
            SELECT
                posts.payload,
                COALESCE(likes.like_count, 0) AS like_count,
                COALESCE(reposts.repost_count, 0) AS repost_count,
                COALESCE(rsvps.rsvp_count, 0) AS rsvp_count
            FROM social_posts AS posts
            LEFT JOIN (
                SELECT post_id, COUNT(*) AS like_count
                FROM social_post_likes
                WHERE user_id <> %s
                GROUP BY post_id
            ) AS likes ON likes.post_id = posts.id
            LEFT JOIN (
                SELECT post_id, COUNT(*) AS repost_count
                FROM social_reposts
                WHERE user_id <> %s
                GROUP BY post_id
            ) AS reposts ON reposts.post_id = posts.id
            LEFT JOIN (
                SELECT rsvps.post_id, COUNT(*) AS rsvp_count
                FROM social_rsvps AS rsvps
                JOIN social_posts AS events ON events.id = rsvps.post_id
                WHERE rsvps.user_id <> events.user_id
                GROUP BY rsvps.post_id
            ) AS rsvps ON rsvps.post_id = posts.id
        """
        parameters: tuple[Any, ...] = (viewer_id, viewer_id)
        if upcoming_events_since is not None:
            query += """
                WHERE posts.payload->>'post_type' IN ('surf_plan', 'looking_for_buddy')
                  AND posts.payload->>'meetup_date' IS NOT NULL
                  AND COALESCE(posts.payload->>'meetup_end_date', posts.payload->>'meetup_date') >= %s
                  AND (
                    posts.payload->>'visibility' = 'public'
                    OR posts.user_id = %s
                    OR EXISTS (
                      SELECT 1 FROM social_follows
                      WHERE follower_user_id = %s AND followed_user_id = posts.user_id
                    )
                  )
                  AND NOT EXISTS (
                    SELECT 1 FROM social_blocks
                    WHERE (user_id = %s AND blocked_user_id = posts.user_id)
                       OR (blocked_user_id = %s AND user_id = posts.user_id)
                  )
                ORDER BY posts.payload->>'meetup_date', posts.created_at DESC
            """
            parameters += (upcoming_events_since.isoformat(), viewer_id, viewer_id, viewer_id, viewer_id)
        else:
            query += " ORDER BY posts.created_at DESC"
        if limit is not None:
            query += " LIMIT %s"
            parameters += (max(1, limit),)
        with self._connect() as connection:
            rows = connection.execute(query, parameters).fetchall()
        posts: list[SocialPost] = []
        for row in rows:
            payload = _payload_dict(row["payload"])
            payload["like_count"] = int(row["like_count"])
            payload["repost_count"] = int(row["repost_count"])
            payload["rsvp_count"] = int(row["rsvp_count"])
            posts.append(SocialPost.model_validate(payload))
        return posts

    def list_feed_entries(
        self, viewer_user_id: str, *, window: FeedWindow, limit: int,
        author_user_id: str | None = None,
    ) -> list[FeedEntry]:
        """Keyset-bound candidates first; count engagement for at most one page."""
        parameters: list[Any] = []

        def candidate(kind: str) -> str:
            activity = "posts.created_at" if kind == "post" else "activity.created_at"
            source = "social_posts AS posts" if kind == "post" else "social_reposts AS activity JOIN social_posts AS posts ON posts.id = activity.post_id"
            query = f"""
                SELECT posts.id AS post_id, posts.user_id, posts.payload,
                       {activity} AS activity_at, '{kind}' AS kind
                FROM {source}
                WHERE posts.created_at <= %s AND {activity} <= %s
                  AND (posts.payload->>'visibility' = 'public' OR posts.user_id = %s OR EXISTS (
                      SELECT 1 FROM social_follows
                      WHERE follower_user_id = %s AND followed_user_id = posts.user_id
                  ))
                  AND NOT EXISTS (
                      SELECT 1 FROM social_blocks
                      WHERE (user_id = %s AND blocked_user_id = posts.user_id)
                         OR (blocked_user_id = %s AND user_id = posts.user_id)
                  )
            """
            parameters.extend([window.snapshot_at, window.snapshot_at, viewer_user_id,
                               viewer_user_id, viewer_user_id, viewer_user_id])
            if kind == "repost":
                query += " AND activity.user_id = %s"
                parameters.append(viewer_user_id)
                if author_user_id is not None and author_user_id != viewer_user_id:
                    query += " AND FALSE"
            elif author_user_id is not None:
                query += " AND posts.user_id = %s"
                parameters.append(author_user_id)
            if window.after is not None:
                query += f" AND ({activity}, '{kind}', posts.id) < (%s, %s, %s)"
                parameters.extend([window.after.activity_at, window.after.kind, window.after.post_id])
            query += f" ORDER BY {activity} DESC, posts.id DESC LIMIT %s"
            parameters.append(limit)
            return query

        posts = candidate("post")
        reposts = candidate("repost")
        query = f"""
            WITH original_candidates AS ({posts}),
                 repost_candidates AS ({reposts}),
                 candidates AS (
                    SELECT * FROM (
                        SELECT * FROM original_candidates
                        UNION ALL
                        SELECT * FROM repost_candidates
                    ) AS activities
                    ORDER BY activity_at DESC, kind DESC, post_id DESC LIMIT %s
                 )
            SELECT candidates.payload, candidates.activity_at, candidates.kind,
                (SELECT COUNT(*) FROM social_post_likes
                 WHERE post_id = candidates.post_id AND user_id <> %s) AS like_count,
                (SELECT COUNT(*) FROM social_reposts
                 WHERE post_id = candidates.post_id AND user_id <> %s) AS repost_count,
                (SELECT COUNT(*) FROM social_rsvps
                 WHERE post_id = candidates.post_id AND user_id <> candidates.user_id) AS rsvp_count
            FROM candidates
            ORDER BY candidates.activity_at DESC, candidates.kind DESC, candidates.post_id DESC
        """
        parameters.extend([limit, viewer_user_id, viewer_user_id])
        with self._connect() as connection:
            rows = connection.execute(query, tuple(parameters)).fetchall()
        entries = []
        for row in rows:
            payload = _payload_dict(row["payload"])
            payload.update(like_count=int(row["like_count"]), repost_count=int(row["repost_count"]),
                           rsvp_count=int(row["rsvp_count"]))
            post = SocialPost.model_validate(payload)
            activity_at = row["activity_at"]
            if isinstance(activity_at, str):
                activity_at = datetime.fromisoformat(activity_at)
            entries.append(FeedEntry(entry_id=f"{row['kind']}:{post.id}", post=post,
                                     kind=row["kind"], activity_at=feed_datetime(activity_at)))
        return entries

    @staticmethod
    def _visible_page_where(viewer_id: str, snapshot_at: datetime) -> tuple[str, list[Any]]:
        return """posts.created_at <= %s
            AND (posts.payload->>'visibility'='public' OR posts.user_id=%s OR EXISTS (
                SELECT 1 FROM social_follows
                WHERE follower_user_id=%s AND followed_user_id=posts.user_id
            )) AND NOT EXISTS (
                SELECT 1 FROM social_blocks
                WHERE (user_id=%s AND blocked_user_id=posts.user_id)
                   OR (blocked_user_id=%s AND user_id=posts.user_id)
            )""", [snapshot_at, viewer_id, viewer_id, viewer_id, viewer_id]

    def count_profile_entries(self, viewer_id: str, author_id: str, *, snapshot_at: datetime) -> int:
        predicate, parameters = self._visible_page_where(viewer_id, snapshot_at)
        # Scope both branches before visibility/counting: a profile counter
        # must not materialize every visible post in the global feed.
        query = f"""WITH profile_candidates AS (
            SELECT posts.id,posts.user_id,posts.payload,posts.created_at
            FROM social_posts AS posts WHERE posts.user_id=%s
            UNION ALL
            SELECT posts.id,posts.user_id,posts.payload,posts.created_at
            FROM social_reposts AS activity JOIN social_posts AS posts ON posts.id=activity.post_id
            WHERE activity.user_id=%s AND activity.created_at<=%s AND %s=%s
        ) SELECT COUNT(*) AS count FROM profile_candidates AS posts WHERE {predicate}"""
        parameters = [author_id, author_id, snapshot_at, author_id, viewer_id, *parameters]
        with self._connect() as connection:
            row = connection.execute(query, tuple(parameters)).fetchone()
        return int(row["count"])

    def list_event_page(
        self, viewer_id: str, *, window: EventWindow, limit: int, spot_ids: set[str] | None,
    ) -> tuple[list[SocialPost], int]:
        predicate, parameters = self._visible_page_where(viewer_id, window.snapshot_at)
        predicate += """ AND posts.payload->>'post_type' IN ('surf_plan','looking_for_buddy')
            AND posts.payload->>'meetup_date' IS NOT NULL
            AND COALESCE(posts.payload->>'meetup_end_date',posts.payload->>'meetup_date') >= %s"""
        parameters.append(window.today.isoformat())
        if spot_ids is not None:
            if not spot_ids:
                return [], 0
            predicate += " AND posts.payload->>'spot_id' IN (" + ",".join("%s" for _ in spot_ids) + ")"
            parameters.extend(sorted(spot_ids))
        with self._connect() as connection:
            total = connection.execute(
                f"SELECT COUNT(*) AS count FROM social_posts AS posts WHERE {predicate}", tuple(parameters),
            ).fetchone()
            if window.after is not None:
                predicate += """ AND (posts.payload->>'meetup_date' > %s OR (
                    posts.payload->>'meetup_date'=%s AND (posts.created_at,posts.id)<(%s,%s)))"""
                parameters.extend([window.after.day.isoformat(), window.after.day.isoformat(),
                                   window.after.created_at, window.after.post_id])
            parameters.extend([limit, viewer_id, viewer_id])
            rows = connection.execute(f"""WITH candidates AS (
                SELECT posts.id,posts.user_id,posts.payload,posts.created_at FROM social_posts AS posts
                WHERE {predicate}
                ORDER BY posts.payload->>'meetup_date' ASC,posts.created_at DESC,posts.id DESC LIMIT %s
            ) SELECT candidates.payload,
                (SELECT COUNT(*) FROM social_post_likes WHERE post_id=candidates.id AND user_id<>%s) AS like_count,
                (SELECT COUNT(*) FROM social_reposts WHERE post_id=candidates.id AND user_id<>%s) AS repost_count,
                (SELECT COUNT(*) FROM social_rsvps WHERE post_id=candidates.id AND user_id<>candidates.user_id) AS rsvp_count
            FROM candidates
            ORDER BY candidates.payload->>'meetup_date' ASC,candidates.created_at DESC,candidates.id DESC""",
                tuple(parameters),
            ).fetchall()
        posts = []
        for row in rows:
            payload = _payload_dict(row["payload"])
            payload.update(like_count=int(row["like_count"]), repost_count=int(row["repost_count"]),
                           rsvp_count=int(row["rsvp_count"]))
            posts.append(SocialPost.model_validate(payload))
        return posts, int(total["count"])

    def list_public_events(self, today: date, limit: int = 100) -> list[tuple[SocialPost, User]]:
        # No viewer state, engagement aggregates or per-event author queries.
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT posts.payload, accounts.user_payload
                FROM social_posts AS posts
                JOIN auth_accounts AS accounts ON accounts.user_payload->>'id' = posts.user_id
                WHERE posts.payload->>'visibility' = 'public'
                  AND posts.payload->>'post_type' IN ('surf_plan', 'looking_for_buddy')
                  AND posts.payload->>'meetup_date' IS NOT NULL
                  AND COALESCE(posts.payload->>'meetup_end_date', posts.payload->>'meetup_date') >= %s
                  AND COALESCE(accounts.user_payload->>'banned', 'false') <> 'true'
                ORDER BY posts.payload->>'meetup_date', posts.id
                LIMIT %s
                """,
                (today.isoformat(), min(max(limit, 1), 100)),
            ).fetchall()
        return [(SocialPost.model_validate(_payload_dict(row["payload"])),
                 User.model_validate(_payload_dict(row["user_payload"]))) for row in rows]

    def count_user_posts_since(self, user_id: str, since: datetime) -> int:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT COUNT(*) AS count FROM social_posts
                WHERE user_id = %s AND created_at >= %s
                """,
                (user_id, since),
            ).fetchone()
        return int(row["count"])

    def get_post(self, post_id: str) -> SocialPost | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT posts.payload, (
                    SELECT COUNT(*) FROM social_rsvps AS rsvps
                    WHERE rsvps.post_id = posts.id AND rsvps.user_id <> posts.user_id
                ) AS rsvp_count
                FROM social_posts AS posts WHERE posts.id = %s
                """,
                (post_id,),
            ).fetchone()
        if row is None:
            return None
        payload = _payload_dict(row["payload"])
        payload["rsvp_count"] = int(row["rsvp_count"])
        return SocialPost.model_validate(payload)

    def update_post_media_dimensions(
        self, post_id: str, user_id: str, media_id: str, url: str,
        *, width: int, height: int,
    ) -> bool:
        """Patch only dimensions on the current row, preserving concurrent edits."""
        with self._connect() as connection, connection.transaction():
            row = connection.execute(
                "SELECT payload FROM social_posts WHERE id=%s AND user_id=%s FOR UPDATE",
                (post_id, user_id),
            ).fetchone()
            if row is None:
                return False
            payload = _payload_dict(row["payload"])
            media = payload.get("media", [])
            item = next((item for item in media if item.get("id") == media_id and item.get("url") == url), None)
            if item is None:
                return False
            item.update(width=width, height=height, dimensions_verified=True)
            connection.execute(
                "UPDATE social_posts SET payload=%s,updated_at=NOW() WHERE id=%s AND user_id=%s",
                (self._jsonb(payload), post_id, user_id),
            )
            return True

    def list_unverified_single_media_sources(self, *, limit: int = 50) -> list[dict[str, Any]]:
        """Metadata-only startup repair candidates, including followers posts."""
        bounded_limit = min(max(limit, 1), 50)
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT id,user_id,jsonb_build_object(
                    'id',payload #> '{media,0,id}',
                    'media_type',payload #> '{media,0,media_type}',
                    'url',payload #> '{media,0,url}',
                    'thumbnail_url',payload #> '{media,0,thumbnail_url}',
                    'width',payload #> '{media,0,width}',
                    'height',payload #> '{media,0,height}',
                    'dimensions_verified',COALESCE(payload #> '{media,0,dimensions_verified}','false'::jsonb)
                ) AS media
                FROM social_posts
                WHERE CASE WHEN jsonb_typeof(payload->'media')='array'
                    THEN jsonb_array_length(payload->'media') ELSE 0 END=1
                    AND COALESCE(payload #>> '{media,0,dimensions_verified}','false')<>'true'
                ORDER BY created_at DESC,id DESC LIMIT %s""",
                (bounded_limit,),
            ).fetchall()
        return [{"id": row["id"], "user_id": row["user_id"],
                 "media": _payload_dict(row["media"])} for row in rows]

    def list_event_chat_posts(self, user_id: str, limit: int = 200) -> list[SocialPost]:
        # Membership is the event ID itself; an empty room exists as soon as the
        # event exists. Do not derive the inbox from the latest 50 feed posts.
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT posts.payload FROM social_posts AS posts
                WHERE posts.payload->>'post_type' IN ('surf_plan', 'looking_for_buddy')
                  AND (posts.user_id = %s OR EXISTS (
                    SELECT 1 FROM social_rsvps
                    WHERE post_id = posts.id AND user_id = %s
                  ))
                  AND (posts.payload->>'visibility' = 'public' OR posts.user_id = %s OR EXISTS (
                    SELECT 1 FROM social_follows
                    WHERE follower_user_id = %s AND followed_user_id = posts.user_id
                  ))
                  AND NOT EXISTS (
                    SELECT 1 FROM social_blocks
                    WHERE (user_id = %s AND blocked_user_id = posts.user_id)
                       OR (blocked_user_id = %s AND user_id = posts.user_id)
                  )
                  AND NOT EXISTS (
                    SELECT 1 FROM social_event_chat_preferences AS preferences
                    WHERE preferences.user_id = %s AND preferences.post_id = posts.id
                      AND preferences.left_chat = TRUE
                  )
                ORDER BY posts.created_at DESC LIMIT %s
                """,
                (user_id, user_id, user_id, user_id, user_id, user_id, user_id, limit),
            ).fetchall()
        return [SocialPost.model_validate(_payload_dict(row["payload"])) for row in rows]

    def event_chat_activity(self, post_ids: list[str]) -> dict[str, datetime]:
        if not post_ids:
            return {}
        placeholders = ", ".join("%s" for _ in post_ids)
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT post_id, MAX(created_at) AS last_message_at FROM social_event_messages "
                f"WHERE post_id IN ({placeholders}) GROUP BY post_id", tuple(post_ids),
            ).fetchall()
        return {row["post_id"]: row["last_message_at"] for row in rows}

    def event_chat_preferences(self, user_id: str, post_ids: list[str]) -> dict[str, dict[str, bool]]:
        if not post_ids:
            return {}
        placeholders = ", ".join("%s" for _ in post_ids)
        with self._connect() as connection:
            rows = connection.execute(
                f"""
                SELECT post_id, muted, left_chat FROM social_event_chat_preferences
                WHERE user_id = %s AND post_id IN ({placeholders})
                """,
                (user_id, *post_ids),
            ).fetchall()
        return {row["post_id"]: {"muted": bool(row["muted"]), "left": bool(row["left_chat"])} for row in rows}

    def set_event_chat_preferences(
        self, user_id: str, post_id: str, *, muted: bool | None = None, left: bool | None = None,
    ) -> dict[str, bool]:
        # Each operation changes only its supplied field. Concurrent mute/leave
        # requests must not overwrite the other preference with an old default.
        with self._connect() as connection:
            row = connection.execute(
                """
                INSERT INTO social_event_chat_preferences (user_id, post_id, muted, left_chat)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (user_id, post_id) DO UPDATE
                SET muted = COALESCE(%s, social_event_chat_preferences.muted),
                    left_chat = COALESCE(%s, social_event_chat_preferences.left_chat),
                    updated_at = NOW()
                RETURNING muted, left_chat
                """,
                (user_id, post_id, muted if muted is not None else False,
                 left if left is not None else False, muted, left),
            ).fetchone()
        return {"muted": bool(row["muted"]), "left": bool(row["left_chat"])}

    def save_post(self, post: SocialPost) -> None:
        payload = post.model_dump(mode="json")
        with self._connect() as connection, connection.transaction():
            connection.execute(
                """
                INSERT INTO social_posts (id, user_id, payload, created_at)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE
                SET user_id = EXCLUDED.user_id,
                    payload = EXCLUDED.payload,
                    created_at = EXCLUDED.created_at,
                    updated_at = NOW()
                """,
                (
                    post.id,
                    post.user_id,
                    self._jsonb(payload),
                    _aware_datetime(post.created_at),
                ),
            )
            if post.post_type in {"surf_plan", "looking_for_buddy"}:
                connection.execute(
                    """
                    INSERT INTO social_rsvps (user_id, post_id) VALUES (%s, %s)
                    ON CONFLICT (user_id, post_id) DO NOTHING
                    """,
                    (post.user_id, post.id),
                )

    def list_comments(self, limit: int | None = 500) -> list[SocialComment]:
        query = "SELECT payload FROM social_comments ORDER BY created_at DESC"
        parameters: tuple[int, ...] = ()
        if limit is not None:
            query += " LIMIT %s"
            parameters = (max(1, limit),)
        with self._connect() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [
            SocialComment.model_validate(_payload_dict(row["payload"]))
            for row in rows
        ]

    def list_notifications(self, recipient_user_id: str) -> list[SocialNotification]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT payload FROM social_notifications
                WHERE recipient_user_id = %s
                ORDER BY created_at DESC
                LIMIT 80
                """,
                (recipient_user_id,),
            ).fetchall()
        return [
            SocialNotification.model_validate(_payload_dict(row["payload"]))
            for row in rows
        ]

    def unread_notification_count(
        self, recipient_user_id: str, blocked_user_ids: set[str],
    ) -> int:
        # Count the full unread queue, not just the latest 80 visible rows.
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT COUNT(*) AS count FROM social_notifications
                WHERE recipient_user_id = %s
                  AND payload->>'read_at' IS NULL
                  AND NOT (actor_user_id = ANY(%s))
                """,
                (recipient_user_id, list(blocked_user_ids)),
            ).fetchone()
        return int(row["count"])

    def mark_notifications_read(
        self,
        recipient_user_id: str,
        notification_ids: list[str],
        blocked_user_ids: set[str],
    ) -> list[str]:
        if not notification_ids:
            return []
        # Lock only the explicitly displayed, owned notifications. A new
        # arrival after this snapshot must remain unread.
        with self._connect() as connection:
            with connection.transaction():
                rows = connection.execute(
                    """
                    SELECT id, payload FROM social_notifications
                    WHERE recipient_user_id = %s AND id = ANY(%s)
                      AND NOT (actor_user_id = ANY(%s))
                    FOR UPDATE
                    """,
                    (recipient_user_id, notification_ids, list(blocked_user_ids)),
                ).fetchall()
                now = datetime.now(timezone.utc).isoformat()
                for row in rows:
                    payload = _payload_dict(row["payload"])
                    if payload.get("read_at") is not None:
                        continue
                    payload["read_at"] = now
                    connection.execute(
                        "UPDATE social_notifications SET payload = %s, updated_at = NOW() "
                        "WHERE id = %s AND recipient_user_id = %s",
                        (self._jsonb(payload), row["id"], recipient_user_id),
                    )
                return [str(row["id"]) for row in rows]

    def list_reports(self, *, include_dismissed: bool = False) -> list[SocialReport]:
        status_filter = (
            "" if include_dismissed
            else "WHERE COALESCE(payload->>'status', 'open') = 'open'"
        )
        with self._connect() as connection:
            rows = connection.execute(
                f"""
                SELECT payload FROM social_reports
                {status_filter}
                ORDER BY
                    CASE WHEN COALESCE(payload->>'status', 'open') = 'open' THEN 0 ELSE 1 END,
                    created_at DESC
                LIMIT 500
                """
            ).fetchall()
        return [
            SocialReport.model_validate(_payload_dict(row["payload"]))
            for row in rows
        ]

    def set_report_status(
        self,
        report_id: str,
        status: Literal["open", "dismissed"],
        admin_user_id: str,
    ) -> SocialReport | None:
        if status not in {"open", "dismissed"}:
            raise ValueError("Unsupported report status.")
        # Lock the exact row: an older report need not be in the dashboard's
        # bounded listing, and concurrent reviewers must not overwrite audit.
        with self._connect() as connection:
            with connection.transaction():
                row = connection.execute(
                    "SELECT payload FROM social_reports WHERE id = %s FOR UPDATE",
                    (report_id,),
                ).fetchone()
                if row is None:
                    return None
                report = SocialReport.model_validate(_payload_dict(row["payload"]))
                if report.status == status:
                    return report
                updated = report.model_copy(
                    update={
                        "status": status,
                        "dismissed_at": (
                            datetime.now(timezone.utc) if status == "dismissed" else None
                        ),
                        "dismissed_by_user_id": (
                            admin_user_id if status == "dismissed" else None
                        ),
                    }
                )
                connection.execute(
                    "UPDATE social_reports SET payload = %s, updated_at = NOW() WHERE id = %s",
                    (self._jsonb(updated.model_dump(mode="json")), report_id),
                )
                return updated

    def save_report(self, report: SocialReport) -> None:
        payload = report.model_dump(mode="json")
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO social_reports
                    (id, reporter_user_id, target_type, target_id, payload, created_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE
                SET payload = EXCLUDED.payload,
                    updated_at = NOW()
                """,
                (
                    report.id,
                    report.reporter_user_id,
                    report.target_type,
                    report.target_id,
                    self._jsonb(payload),
                    _aware_datetime(report.created_at),
                ),
            )

    def save_notification(self, notification: SocialNotification) -> None:
        payload = notification.model_dump(mode="json")
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO social_notifications
                    (id, recipient_user_id, actor_user_id, payload, created_at)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE
                SET recipient_user_id = EXCLUDED.recipient_user_id,
                    actor_user_id = EXCLUDED.actor_user_id,
                    payload = EXCLUDED.payload,
                    created_at = EXCLUDED.created_at,
                    updated_at = NOW()
                """,
                (
                    notification.id,
                    notification.recipient_user_id,
                    notification.actor_user_id,
                    self._jsonb(payload),
                    _aware_datetime(notification.created_at),
                ),
            )

    def delete_notification(self, notification_id: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM social_notifications WHERE id = %s",
                (notification_id,),
            )

    def get_comment(self, comment_id: str) -> SocialComment | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT payload FROM social_comments WHERE id = %s",
                (comment_id,),
            ).fetchone()
        if row is None:
            return None
        return SocialComment.model_validate(_payload_dict(row["payload"]))

    def save_comment(
        self, comment: SocialComment, *, notifications: tuple[SocialNotification, ...] = (),
        activity: bool = False,
    ) -> None:
        payload = comment.model_dump(mode="json")
        with self._connect() as connection, connection.transaction():
            if activity:
                previous = connection.execute(
                    "SELECT payload FROM social_comments WHERE id = %s", (comment.id,),
                ).fetchone()
                if previous is not None:
                    saved = SocialComment.model_validate(_payload_dict(previous["payload"]))
                    if (saved.post_id != comment.post_id or saved.user_id != comment.user_id
                            or saved.text != comment.text or saved.reply_to_comment_id != comment.reply_to_comment_id):
                        raise HTTPException(409, "This comment retry has different content.")
                    return
                if connection.execute(
                    "SELECT id FROM social_posts WHERE id = %s", (comment.post_id,),
                ).fetchone() is None:
                    raise HTTPException(404, "Post or parent comment not found.")
                if comment.reply_to_comment_id is not None and connection.execute(
                    "SELECT id FROM social_comments WHERE id = %s AND post_id = %s",
                    (comment.reply_to_comment_id, comment.post_id),
                ).fetchone() is None:
                    raise HTTPException(404, "Post or parent comment not found.")
            connection.execute(
                """
                INSERT INTO social_comments (id, post_id, user_id, payload, created_at)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE
                SET post_id = EXCLUDED.post_id,
                    user_id = EXCLUDED.user_id,
                    payload = EXCLUDED.payload,
                    created_at = EXCLUDED.created_at,
                    updated_at = NOW()
                """,
                (
                    comment.id,
                    comment.post_id,
                    comment.user_id,
                    self._jsonb(payload),
                    _aware_datetime(comment.created_at),
                ),
            )
            for notification in notifications:
                self._sync_engagement_notification(connection, notification, True)

    def delete_comment_tree(self, comment_id: str) -> None:
        with self._connect() as connection, connection.transaction():
            comment_ids = self._comment_tree_ids(comment_id, connection=connection)
            for item_id in comment_ids:
                connection.execute(
                    "DELETE FROM social_notifications WHERE payload->>'comment_id' = %s",
                    (item_id,),
                )
                connection.execute(
                    "DELETE FROM social_comment_likes WHERE comment_id = %s",
                    (item_id,),
                )
                connection.execute(
                    "DELETE FROM social_comments WHERE id = %s",
                    (item_id,),
                )

    def set_post_like(
        self, user_id: str, post_id: str, liked: bool,
        *, notification: SocialNotification | None = None,
    ) -> None:
        with self._connect() as connection, connection.transaction():
            if liked:
                connection.execute(
                    """
                    INSERT INTO social_post_likes (user_id, post_id)
                    VALUES (%s, %s)
                    ON CONFLICT (user_id, post_id) DO NOTHING
                    """,
                    (user_id, post_id),
                )
            else:
                connection.execute(
                    """
                    DELETE FROM social_post_likes
                    WHERE user_id = %s AND post_id = %s
                    """,
                    (user_id, post_id),
                )
            self._sync_engagement_notification(connection, notification, liked)

    def set_comment_like(self, user_id: str, comment_id: str, liked: bool) -> None:
        with self._connect() as connection:
            if liked:
                connection.execute(
                    """
                    INSERT INTO social_comment_likes (user_id, comment_id)
                    VALUES (%s, %s)
                    ON CONFLICT (user_id, comment_id) DO NOTHING
                    """,
                    (user_id, comment_id),
                )
            else:
                connection.execute(
                    """
                    DELETE FROM social_comment_likes
                    WHERE user_id = %s AND comment_id = %s
                    """,
                    (user_id, comment_id),
                )

    def set_repost(
        self,
        user_id: str,
        post_id: str,
        reposted: bool,
        created_at: datetime | None = None,
        *,
        notification: SocialNotification | None = None,
    ) -> None:
        with self._connect() as connection, connection.transaction():
            if reposted:
                connection.execute(
                    """
                    INSERT INTO social_reposts (user_id, post_id, created_at)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (user_id, post_id) DO NOTHING
                    """,
                    (user_id, post_id, _aware_datetime(created_at)),
                )
            else:
                connection.execute(
                    """
                    DELETE FROM social_reposts
                    WHERE user_id = %s AND post_id = %s
                    """,
                    (user_id, post_id),
                )
            self._sync_engagement_notification(connection, notification, reposted)

    def set_rsvp(
        self,
        user_id: str,
        post_id: str,
        joined: bool,
        *,
        notification: SocialNotification | None = None,
    ) -> None:
        with self._connect() as connection, connection.transaction():
            if joined:
                connection.execute(
                    """
                    INSERT INTO social_rsvps (user_id, post_id)
                    VALUES (%s, %s)
                    ON CONFLICT (user_id, post_id) DO NOTHING
                    """,
                    (user_id, post_id),
                )
            else:
                connection.execute(
                    """
                    DELETE FROM social_rsvps
                    WHERE user_id = %s AND post_id = %s
                    """,
                    (user_id, post_id),
                )
            self._sync_engagement_notification(connection, notification, joined)

    def _sync_engagement_notification(
        self,
        connection: Any,
        notification: SocialNotification | None,
        active: bool,
    ) -> None:
        """Save the alert with the action, without making retries unread again."""
        if notification is None or notification.recipient_user_id == notification.actor_user_id:
            return
        if not active:
            connection.execute(
                "DELETE FROM social_notifications WHERE id = %s",
                (notification.id,),
            )
            return
        connection.execute(
            """
            INSERT INTO social_notifications
                (id, recipient_user_id, actor_user_id, payload, created_at)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (id) DO NOTHING
            """,
            (
                notification.id,
                notification.recipient_user_id,
                notification.actor_user_id,
                self._jsonb(notification.model_dump(mode="json")),
                _aware_datetime(notification.created_at),
            ),
        )

    def list_rsvp_user_ids(self, post_id: str) -> list[str]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT user_id FROM social_rsvps
                WHERE post_id = %s
                ORDER BY created_at
                """,
                (post_id,),
            ).fetchall()
        return [str(row["user_id"]) for row in rows]

    def is_rsvped(self, user_id: str, post_id: str) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT EXISTS (
                    SELECT 1 FROM social_rsvps
                    WHERE user_id = %s AND post_id = %s
                ) AS exists
                """,
                (user_id, post_id),
            ).fetchone()
        return bool(row["exists"])

    def list_event_messages(
        self,
        post_id: str,
        *,
        limit: int = 200,
    ) -> list[EventChatMessage]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT payload FROM social_event_messages
                WHERE post_id = %s
                ORDER BY created_at DESC, id DESC
                LIMIT %s
                """,
                (post_id, max(1, min(limit, 500))),
            ).fetchall()
        return list(reversed([
            EventChatMessage.model_validate(_payload_dict(row["payload"]))
            for row in rows
        ]))

    def event_attachment_message_exists(self, post_id: str, message_id: str, attachment_id: str) -> bool:
        with self._connect() as connection:
            row = connection.execute("""SELECT EXISTS (
                SELECT 1 FROM social_event_messages
                WHERE post_id=%s AND id=%s AND payload->'attachment'->>'id'=%s
                ) AS present""", (post_id, message_id, attachment_id)).fetchone()
        return bool(row and row["present"])

    def mark_event_chat_read(self, user_id: str, post_id: str, message_id: str) -> bool:
        from app.core.event_chat_push import mark_read
        with self._connect() as connection, connection.transaction():
            return mark_read(connection, user_id, post_id, message_id)

    def save_event_message(self, message: EventChatMessage, *, claim_attachment=None) -> EventChatMessage:
        with self._connect() as connection, connection.transaction():
            connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("event-message:" + message.id,))
            previous = connection.execute("SELECT payload FROM social_event_messages WHERE id=%s", (message.id,)).fetchone()
            if previous is not None:
                saved = EventChatMessage.model_validate(_payload_dict(previous["payload"]))
                if saved.post_id != message.post_id or saved.user_id != message.user_id or saved.text != message.text or saved.attachment != message.attachment:
                    raise HTTPException(status_code=409, detail="This message retry has different content.")
                return saved
            if claim_attachment is not None:
                claim_attachment(message.id, connection)
            connection.execute(
                """
                INSERT INTO social_event_messages
                    (id, post_id, user_id, payload, created_at)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (id) DO NOTHING
                """,
                (
                    message.id,
                    message.post_id,
                    message.user_id,
                    self._jsonb(message.model_dump(mode="json")),
                    _aware_datetime(message.created_at),
                ),
            )
            return message
    def set_follow(
        self, follower_user_id: str, followed_user_id: str, following: bool,
        *, notification: SocialNotification | None = None,
    ) -> None:
        if follower_user_id == followed_user_id:
            return
        with self._connect() as connection, connection.transaction():
            if following:
                # Following explicitly undoes this account's own block. Keep
                # that change, the relationship and its notification atomic.
                connection.execute(
                    "DELETE FROM social_blocks WHERE user_id = %s AND blocked_user_id = %s",
                    (follower_user_id, followed_user_id),
                )
                connection.execute(
                    """
                    INSERT INTO social_follows (follower_user_id, followed_user_id)
                    VALUES (%s, %s)
                    ON CONFLICT (follower_user_id, followed_user_id) DO NOTHING
                    """,
                    (follower_user_id, followed_user_id),
                )
            else:
                connection.execute(
                    """
                    DELETE FROM social_follows
                    WHERE follower_user_id = %s AND followed_user_id = %s
                    """,
                    (follower_user_id, followed_user_id),
                )
            self._sync_engagement_notification(connection, notification, following)

    def remove_follower(self, user_id: str, follower_user_id: str) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                DELETE FROM social_follows
                WHERE follower_user_id = %s AND followed_user_id = %s
                """,
                (follower_user_id, user_id),
            )

    def set_block(self, user_id: str, blocked_user_id: str, blocked: bool) -> None:
        if user_id == blocked_user_id:
            return
        with self._connect() as connection:
            if blocked:
                connection.execute(
                    """
                    INSERT INTO social_blocks (user_id, blocked_user_id)
                    VALUES (%s, %s)
                    ON CONFLICT (user_id, blocked_user_id) DO NOTHING
                    """,
                    (user_id, blocked_user_id),
                )
                connection.execute(
                    """
                    DELETE FROM social_follows
                    WHERE (follower_user_id = %s AND followed_user_id = %s)
                       OR (follower_user_id = %s AND followed_user_id = %s)
                    """,
                    (user_id, blocked_user_id, blocked_user_id, user_id),
                )
            else:
                connection.execute(
                    """
                    DELETE FROM social_blocks
                    WHERE user_id = %s AND blocked_user_id = %s
                    """,
                    (user_id, blocked_user_id),
                )

    def relationship_state(self, user_id: str) -> dict[str, list[str]]:
        with self._connect() as connection:
            following_rows = connection.execute(
                """
                SELECT followed_user_id FROM social_follows
                WHERE follower_user_id = %s
                ORDER BY followed_user_id
                """,
                (user_id,),
            ).fetchall()
            follower_rows = connection.execute(
                """
                SELECT follower_user_id FROM social_follows
                WHERE followed_user_id = %s
                ORDER BY follower_user_id
                """,
                (user_id,),
            ).fetchall()
            blocked_rows = connection.execute(
                """
                SELECT blocked_user_id FROM social_blocks
                WHERE user_id = %s
                ORDER BY blocked_user_id
                """,
                (user_id,),
            ).fetchall()
        return {
            "followed_user_ids": [
                row["followed_user_id"]
                for row in following_rows
            ],
            "follower_user_ids": [
                row["follower_user_id"]
                for row in follower_rows
            ],
            "blocked_user_ids": [
                row["blocked_user_id"]
                for row in blocked_rows
            ],
        }

    def engagement_state(self, user_id: str, post_ids: set[str] | None = None) -> SocialEngagementState:
        if post_ids is not None and not post_ids:
            return SocialEngagementState()

        def visible_posts() -> tuple[str, list[Any]]:
            predicate = """
                (posts.payload->>'visibility' = 'public' OR posts.user_id = %s OR EXISTS (
                    SELECT 1 FROM social_follows
                    WHERE follower_user_id = %s AND followed_user_id = posts.user_id
                ))
                AND NOT EXISTS (
                    SELECT 1 FROM social_blocks
                    WHERE (user_id = %s AND blocked_user_id = posts.user_id)
                       OR (blocked_user_id = %s AND user_id = posts.user_id)
                )
            """
            values: list[Any] = [user_id, user_id, user_id, user_id]
            if post_ids is not None:
                ids = sorted(post_ids)
                predicate += " AND posts.id IN (" + ",".join("%s" for _ in ids) + ")"
                values.extend(ids)
            return predicate, values

        def visible_comments() -> tuple[str, list[Any]]:
            predicate, values = visible_posts()
            predicate += """
                AND NOT EXISTS (
                    SELECT 1 FROM social_blocks
                    WHERE (user_id = %s AND blocked_user_id = comments.user_id)
                       OR (blocked_user_id = %s AND user_id = comments.user_id)
                )
            """
            return predicate, values + [user_id, user_id]

        post_predicate, post_values = visible_posts()
        comment_predicate, comment_values = visible_comments()
        with self._connect() as connection:
            liked_posts = connection.execute(
                f"""
                SELECT likes.post_id FROM social_post_likes AS likes
                JOIN social_posts AS posts ON posts.id = likes.post_id
                WHERE likes.user_id = %s AND {post_predicate}
                ORDER BY likes.post_id
                """,
                (user_id, *post_values),
            ).fetchall()
            repost_rows = connection.execute(
                f"""
                SELECT reposts.post_id, reposts.created_at FROM social_reposts AS reposts
                JOIN social_posts AS posts ON posts.id = reposts.post_id
                WHERE reposts.user_id = %s AND {post_predicate}
                ORDER BY reposts.created_at DESC, reposts.post_id DESC
                """,
                (user_id, *post_values),
            ).fetchall()
            comment_rows = connection.execute(
                f"""
                SELECT comments.payload FROM social_comments AS comments
                JOIN social_posts AS posts ON posts.id = comments.post_id
                WHERE {comment_predicate}
                ORDER BY comments.created_at DESC, comments.id DESC LIMIT 500
                """,
                tuple(comment_values),
            ).fetchall()
            visible_comment_ids = [_payload_dict(row["payload"])["id"] for row in comment_rows]
            liked_comments = connection.execute(
                "SELECT comment_id FROM social_comment_likes WHERE user_id = %s AND comment_id IN ("
                + ",".join("%s" for _ in visible_comment_ids) + ") ORDER BY comment_id",
                (user_id, *visible_comment_ids),
            ).fetchall() if visible_comment_ids else []
            rsvp_rows = connection.execute(
                f"""
                SELECT rsvps.post_id FROM social_rsvps AS rsvps
                JOIN social_posts AS posts ON posts.id = rsvps.post_id
                WHERE rsvps.user_id = %s AND {post_predicate}
                UNION
                SELECT posts.id AS post_id FROM social_posts AS posts
                WHERE posts.user_id = %s AND posts.payload->>'post_type' IN ('surf_plan', 'looking_for_buddy')
                  AND {post_predicate}
                ORDER BY post_id
                """,
                (user_id, *post_values, user_id, *post_values),
            ).fetchall()
        reposts = [
            SocialRepost(
                post_id=row["post_id"],
                created_at=feed_datetime(datetime.fromisoformat(row["created_at"]) if isinstance(row["created_at"], str) else row["created_at"]),
            )
            for row in repost_rows
        ]
        return SocialEngagementState(
            liked_post_ids=[row["post_id"] for row in liked_posts],
            reposted_post_ids=[repost.post_id for repost in reposts],
            reposts=reposts,
            liked_comment_ids=[row["comment_id"] for row in liked_comments],
            rsvp_post_ids=[row["post_id"] for row in rsvp_rows],
            comments=[SocialComment.model_validate(_payload_dict(row["payload"])) for row in comment_rows],
        )

    def update_author_snapshots(self, user: User) -> None:
        for post in self._posts_by_user(user.id):
            post.author_name = user.display_name
            post.author_handle = user.handle
            post.author_avatar_url = user.avatar_url
            post.author_premium = user.premium
            self.save_post(post)
        for comment in self._comments_by_user(user.id):
            comment.author_name = user.display_name
            comment.author_handle = user.handle
            comment.author_avatar_url = user.avatar_url
            comment.author_premium = user.premium
            self.save_comment(comment)
        for notification in self._notifications_by_actor(user.id):
            notification.actor_name = user.display_name
            notification.actor_handle = user.handle
            notification.actor_avatar_url = user.avatar_url
            notification.actor_premium = user.premium
            self.save_notification(notification)

    def delete_user_social(self, user_id: str) -> None:
        for comment in self._comments_by_user(user_id):
            self.delete_comment_tree(comment.id)
        with self._connect() as connection:
            post_rows = connection.execute(
                "SELECT id FROM social_posts WHERE user_id = %s",
                (user_id,),
            ).fetchall()
        for row in post_rows:
            self.delete_post(row["id"])
        with self._connect() as connection:
            for table in (
                "social_post_likes",
                "social_comment_likes",
                "social_reposts",
                "social_rsvps",
                "social_event_chat_preferences",
                "social_event_chat_reads",
            ):
                connection.execute(
                    f"DELETE FROM {table} WHERE user_id = %s",
                    (user_id,),
                )
            connection.execute(
                "DELETE FROM social_follows WHERE follower_user_id = %s OR followed_user_id = %s",
                (user_id, user_id),
            )
            connection.execute(
                "DELETE FROM social_blocks WHERE user_id = %s OR blocked_user_id = %s",
                (user_id, user_id),
            )
            connection.execute(
                "DELETE FROM social_notifications WHERE recipient_user_id = %s OR actor_user_id = %s",
                (user_id, user_id),
            )
            connection.execute(
                "DELETE FROM social_reports WHERE reporter_user_id = %s",
                (user_id,),
            )
            connection.execute(
                "DELETE FROM social_event_messages WHERE user_id = %s",
                (user_id,),
            )

    def delete_demo_social_content(self) -> None:
        """Remove the old launch-demo community without touching real accounts."""
        for user_id in DEMO_SOCIAL_USER_IDS:
            self.delete_user_social(user_id)

    def delete_post(self, post_id: str) -> None:
        with self._connect() as connection:
            comment_rows = connection.execute(
                "SELECT id FROM social_comments WHERE post_id = %s",
                (post_id,),
            ).fetchall()
        for row in comment_rows:
            self.delete_comment_tree(row["id"])
        with self._connect() as connection, connection.transaction():
            from app.core.media_uploads import upload_ledger
            upload_ledger.queue_chat_scope_deletion("event", post_id, connection=connection)
            for table in ("social_post_likes", "social_reposts", "social_rsvps", "social_event_chat_preferences", "social_event_chat_reads"):
                connection.execute(
                    f"DELETE FROM {table} WHERE post_id = %s",
                    (post_id,),
                )
            connection.execute(
                "DELETE FROM social_event_messages WHERE post_id = %s",
                (post_id,),
            )
            connection.execute(
                "DELETE FROM social_notifications WHERE payload->>'post_id' = %s",
                (post_id,),
            )
            connection.execute("DELETE FROM social_posts WHERE id = %s", (post_id,))

    def _posts_by_user(self, user_id: str) -> list[SocialPost]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT payload FROM social_posts WHERE user_id = %s",
                (user_id,),
            ).fetchall()
        return [
            SocialPost.model_validate(_payload_dict(row["payload"]))
            for row in rows
        ]

    def _comments_by_user(self, user_id: str) -> list[SocialComment]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT payload FROM social_comments WHERE user_id = %s",
                (user_id,),
            ).fetchall()
        return [
            SocialComment.model_validate(_payload_dict(row["payload"]))
            for row in rows
        ]

    def _notifications_by_actor(self, actor_user_id: str) -> list[SocialNotification]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT payload FROM social_notifications WHERE actor_user_id = %s",
                (actor_user_id,),
            ).fetchall()
        return [
            SocialNotification.model_validate(_payload_dict(row["payload"]))
            for row in rows
        ]

    def _comment_tree_ids(self, comment_id: str, *, connection=None) -> list[str]:
        if connection is None:
            with self._connect() as connection:
                return self._comment_tree_ids(comment_id, connection=connection)
        ordered: list[str] = []
        pending = [comment_id]
        seen: set[str] = set()
        while pending:
            current_id = pending.pop(0)
            if current_id in seen:
                continue
            seen.add(current_id)
            ordered.append(current_id)
            rows = connection.execute(
                """
                SELECT id FROM social_comments
                WHERE payload->>'reply_to_comment_id' = %s
                """,
                (current_id,),
            ).fetchall()
            pending.extend(row["id"] for row in rows if row["id"] not in seen)
        return list(reversed(ordered))

    def _connect(self):
        from app.core.database import database_connection
        return database_connection(self.database_url, autocommit=True)

    def _jsonb(self, value: dict[str, Any]):
        from psycopg.types.json import Jsonb

        return Jsonb(value)

    def _ensure_schema(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS social_posts (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    payload JSONB NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS social_posts_created_at_idx ON social_posts (created_at DESC)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS social_posts_feed_cursor_idx ON social_posts (created_at DESC, id DESC)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS social_posts_user_id_idx ON social_posts (user_id)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS social_posts_author_cursor_idx ON social_posts (user_id,created_at DESC,id DESC)"
            )
            connection.execute(
                """CREATE INDEX IF NOT EXISTS social_posts_upcoming_cursor_idx
                   ON social_posts ((payload->>'meetup_date'),created_at DESC,id DESC)
                   WHERE payload->>'post_type' IN ('surf_plan','looking_for_buddy')"""
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS social_comments (
                    id TEXT PRIMARY KEY,
                    post_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    payload JSONB NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS social_comments_post_id_idx ON social_comments (post_id)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS social_comments_user_id_idx ON social_comments (user_id)"
            )
            self._create_user_post_table(connection, "social_post_likes")
            self._create_user_post_table(connection, "social_reposts")
            connection.execute(
                "CREATE INDEX IF NOT EXISTS social_reposts_feed_cursor_idx ON social_reposts (user_id, created_at DESC, post_id DESC)"
            )
            self._create_user_post_table(connection, "social_rsvps")
            from app.core.event_chat_push import ensure_read_schema
            ensure_read_schema(connection)
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS social_event_chat_preferences (
                    user_id TEXT NOT NULL,
                    post_id TEXT NOT NULL,
                    muted BOOLEAN NOT NULL DEFAULT FALSE,
                    left_chat BOOLEAN NOT NULL DEFAULT FALSE,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (user_id, post_id)
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS social_event_chat_preferences_post_idx ON social_event_chat_preferences (post_id)"
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS social_event_messages (
                    id TEXT PRIMARY KEY,
                    post_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    payload JSONB NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS social_event_messages_post_idx ON social_event_messages (post_id, created_at)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS social_event_messages_user_idx ON social_event_messages (user_id)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS social_event_messages_push_cursor_idx ON social_event_messages (created_at,id)"
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS social_comment_likes (
                    user_id TEXT NOT NULL,
                    comment_id TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (user_id, comment_id)
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS social_comment_likes_comment_id_idx ON social_comment_likes (comment_id)"
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS social_notifications (
                    id TEXT PRIMARY KEY,
                    recipient_user_id TEXT NOT NULL,
                    actor_user_id TEXT NOT NULL,
                    payload JSONB NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS social_notifications_recipient_idx ON social_notifications (recipient_user_id, created_at DESC)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS social_notifications_actor_idx ON social_notifications (actor_user_id)"
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS social_follows (
                    follower_user_id TEXT NOT NULL,
                    followed_user_id TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (follower_user_id, followed_user_id)
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS social_follows_followed_idx ON social_follows (followed_user_id)"
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS social_blocks (
                    user_id TEXT NOT NULL,
                    blocked_user_id TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (user_id, blocked_user_id)
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS social_blocks_blocked_idx ON social_blocks (blocked_user_id)"
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS social_reports (
                    id TEXT PRIMARY KEY,
                    reporter_user_id TEXT NOT NULL,
                    target_type TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    payload JSONB NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS social_reports_target_idx ON social_reports (target_type, target_id)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS social_reports_reporter_idx ON social_reports (reporter_user_id, created_at DESC)"
            )

    def _create_user_post_table(self, connection, table: str) -> None:
        connection.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {table} (
                user_id TEXT NOT NULL,
                post_id TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY (user_id, post_id)
            )
            """
        )
        connection.execute(
            f"CREATE INDEX IF NOT EXISTS {table}_post_id_idx ON {table} (post_id)"
        )


def _payload_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    return {}


def _aware_datetime(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value
