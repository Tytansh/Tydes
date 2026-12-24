from datetime import date, datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.auth import optional_authenticated_user, require_authenticated_user
from app.core.bunny_stream import BunnyStreamClient, bunny_stream_enabled
from app.core.email_sender import send_moderation_report_email
from app.core.feed_pagination import FEED_CURSOR_MAX_LENGTH, FEED_PAGE_MAX_SIZE, FeedPage, ProfileFeedPage
from app.core.event_pagination import EventPage
from app.core.image_metadata import IMAGE_HEADER_MAX_BYTES, image_display_dimensions
from app.core.media_cleanup import queue_post_media_deletion, run_media_cleanup
from app.core.media_storage import R2MediaStorage, configured_media_storage
from app.core.media_uploads import (
    UploadLimits,
    UploadQuotaExceeded,
    UploadReservation,
    upload_ledger,
)
from app.core.moderation import ensure_allowed_content
from app.core.rate_limit import (
    RateLimitRule,
    account_or_client_rate_limit_key,
    api_rate_limiter,
)
from app.core.runtime import DEFAULT_PUBLIC_BACKEND_URL, public_backend_url
from app.core.models import SocialMediaAttachment, SocialPost
from app.core.store import store
from app.core.social_media_dimensions import resolve_post_media_dimensions, with_verified_upload_dimensions
from app.core.social_video_ingest import MAX_SOCIAL_VIDEO_STORAGE_BYTES, complete_staged_video
from app.core.video_metadata import mp4_duration_seconds
from app.core.public_video_validation import MAX_SECONDS as VIDEO_MAX_SECONDS

router = APIRouter(prefix="/social", tags=["social"])
ALLOWED_IMAGE_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
ALLOWED_VIDEO_TYPES = {
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
    "video/x-m4v": ".m4v",
}
ALLOWED_VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v"}
MAX_MEDIA_PER_POST = 3
MAX_PHOTO_BYTES = 15 * 1024 * 1024
# Keep feed clips small enough to start quickly on mobile connections. TYDES
# currently serves progressive MP4 files, not an adaptive HLS/DASH ladder.
MAX_VIDEO_BYTES = 25 * 1024 * 1024
MAX_BUNNY_VIDEO_BYTES = 250 * 1024 * 1024
MAX_THUMBNAIL_BYTES = 2 * 1024 * 1024
MAX_VIDEO_DURATION_SECONDS = float(VIDEO_MAX_SECONDS)
MAX_POST_BODY_CHARS = 1600
MAX_POST_BODY_LINES = 16


class SocialPostCreateRequest(BaseModel):
    body: str = Field(default="", max_length=MAX_POST_BODY_CHARS)
    spot_id: str | None = None
    post_type: Literal["looking_for_buddy", "surf_plan", "general"] = "general"
    visibility: Literal["public", "followers"] = "public"
    media: list[SocialMediaAttachment] = Field(default_factory=list)
    meetup_date: date | None = None
    meetup_end_date: date | None = None

    @field_validator("visibility", mode="before")
    @classmethod
    def normalize_legacy_visibility(cls, value: str) -> str:
        return "followers" if value == "friends" else value

    @field_validator("body")
    @classmethod
    def normalize_body(cls, value: str) -> str:
        body = value.strip()
        if len(body.splitlines()) > MAX_POST_BODY_LINES:
            raise ValueError(f"Post captions can be up to {MAX_POST_BODY_LINES} lines")
        return body


class SocialCommentCreateRequest(BaseModel):
    post_id: str
    text: str = Field(min_length=1, max_length=600)
    reply_to_comment_id: str | None = None


class EventChatMessageCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(default="", max_length=600)
    client_message_id: str | None = Field(default=None, min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    attachment_id: str | None = Field(default=None, min_length=1, max_length=120)

    @model_validator(mode="after")
    def valid_content(self):
        self.text = self.text.strip()
        if not self.text and not self.attachment_id:
            raise ValueError("Write a message or add a photo/video.")
        if self.attachment_id and not self.client_message_id:
            raise ValueError("A client message ID is required for attachments.")
        return self


class EventChatSettingsUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    muted: bool = Field(strict=True)


class SocialReportCreateRequest(BaseModel):
    target_type: Literal["post", "profile", "comment", "message"]
    target_id: str = Field(min_length=1, max_length=120)
    reason: str = Field(default="", max_length=500)


class NotificationsReadRequest(BaseModel):
    notification_ids: list[str] = Field(min_length=1, max_length=500)

    @field_validator("notification_ids")
    @classmethod
    def validate_notification_ids(cls, value: list[str]) -> list[str]:
        if any(not item.strip() or len(item) > 120 for item in value):
            raise ValueError("Invalid notification identifier")
        return list(dict.fromkeys(value))


class DirectMediaUploadCreateRequest(BaseModel):
    media_type: Literal["photo", "video"]
    content_type: str = Field(min_length=1, max_length=80)
    size_bytes: int = Field(gt=0)
    thumbnail_content_type: str | None = Field(default=None, max_length=80)
    thumbnail_size_bytes: int = Field(default=0, ge=0)
    file_name: str | None = Field(default=None, max_length=180)


class DirectUploadTarget(BaseModel):
    url: str
    headers: dict[str, str]
    protocol: Literal["put", "tus"] = "put"


class DirectMediaUploadReservationResponse(BaseModel):
    id: str
    media_type: Literal["photo", "video"]
    upload: DirectUploadTarget
    thumbnail_upload: DirectUploadTarget | None = None
    expires_at: datetime


@router.get("/friends")
def list_friends():
    return list(store.list_friends())


@router.get("/posts")
def list_posts(
    request: Request,
    limit: int = Query(default=50, ge=1, le=100),
):
    _limit_public_read(request, "posts", limit=240)
    current_user = optional_authenticated_user(request)
    current_user_id = current_user.id if current_user is not None else None
    return with_verified_upload_dimensions(list(store.list_posts(current_user_id=current_user_id, limit=limit)))


@router.get("/feed", response_model=FeedPage)
def list_feed(
    request: Request,
    limit: int = Query(default=25, ge=1, le=FEED_PAGE_MAX_SIZE),
    cursor: str | None = Query(default=None, max_length=FEED_CURSOR_MAX_LENGTH),
    user=Depends(require_authenticated_user),
):
    _limit_public_read(request, "feed", limit=240)
    try:
        page = store.list_feed_page(user.id, limit=limit, cursor=cursor)
        posts = with_verified_upload_dimensions([entry.post for entry in page.items])
        return page.model_copy(update={"items": [entry.model_copy(update={"post": post})
                                                for entry, post in zip(page.items, posts, strict=True)]})
    except ValueError as error:
        raise HTTPException(status_code=400, detail="Invalid feed cursor. Refresh the feed and try again.") from error


@router.get("/engagement")
def get_engagement(_user=Depends(require_authenticated_user)):
    return store.social_engagement_state()


@router.get("/profiles/{profile_user_id}/feed", response_model=ProfileFeedPage)
def list_profile_feed(
    profile_user_id: str,
    request: Request,
    limit: int = Query(default=25, ge=1, le=FEED_PAGE_MAX_SIZE),
    cursor: str | None = Query(default=None, max_length=FEED_CURSOR_MAX_LENGTH),
    user=Depends(require_authenticated_user),
):
    _limit_public_read(request, "profile-feed", limit=240)
    if not profile_user_id or len(profile_user_id) > 120:
        raise HTTPException(status_code=400, detail="Invalid profile.")
    try:
        page = store.list_profile_feed_page(user.id, profile_user_id, limit=limit, cursor=cursor)
        posts = with_verified_upload_dimensions([entry.post for entry in page.items])
        return page.model_copy(update={"items": [entry.model_copy(update={"post": post})
                                                for entry, post in zip(page.items, posts, strict=True)]})
    except ValueError as error:
        raise HTTPException(status_code=400, detail="Invalid profile cursor. Refresh the profile and try again.") from error


@router.get("/events/page", response_model=EventPage)
def list_event_page(
    request: Request,
    limit: int = Query(default=25, ge=1, le=FEED_PAGE_MAX_SIZE),
    cursor: str | None = Query(default=None, max_length=FEED_CURSOR_MAX_LENGTH),
    country: str | None = Query(default=None, max_length=120),
    region: str | None = Query(default=None, max_length=120),
    area: str | None = Query(default=None, max_length=120),
    user=Depends(require_authenticated_user),
):
    _limit_public_read(request, "event-pages", limit=120)
    try:
        page = store.list_event_page(user.id, limit=limit, cursor=cursor, country=country, region=region, area=area)
        return page.model_copy(update={"items": with_verified_upload_dimensions(page.items)})
    except ValueError as error:
        raise HTTPException(status_code=400, detail="Invalid event cursor. Refresh events and try again.") from error


@router.get("/events")
def list_upcoming_events(
    request: Request,
    limit: int = Query(default=300, ge=1, le=500),
    _user=Depends(require_authenticated_user),
):
    _limit_public_read(request, "events", limit=120)
    return store.list_upcoming_events(limit=limit)


@router.get("/event-chats")
def list_event_chats(
    request: Request,
    response: Response,
    limit: int = Query(default=200, ge=1, le=300),
    _user=Depends(require_authenticated_user),
):
    _limit_public_read(request, "event-chats", limit=120)
    response.headers["Cache-Control"] = "private, no-store"
    posts = store.list_event_chat_posts(limit=limit)
    preferences = store.event_chat_preferences_for_posts([post.id for post in posts])
    activity = store.event_chat_activity_for_posts([post.id for post in posts])
    return [{**post.model_dump(mode="json"),
             "chat_muted": preferences.get(post.id, {}).get("muted", False),
             "chat_left": False,
             "chat_last_message_at": activity.get(post.id)} for post in posts]


@router.get("/relationships")
def get_relationships(_user=Depends(require_authenticated_user)):
    return store.social_relationship_state()


@router.get("/profiles")
def get_profiles(
    request: Request,
    limit: int = Query(default=50, ge=1, le=100),
):
    _limit_public_read(request, "profiles", limit=120)
    current_user = optional_authenticated_user(request)
    current_user_id = current_user.id if current_user is not None else None
    return list(
        store.list_social_profiles(
            current_user_id=current_user_id,
            limit=limit,
        )
    )


@router.get("/blocked-profiles")
def get_blocked_profiles(_user=Depends(require_authenticated_user)):
    return list(store.list_blocked_social_profiles())


@router.get("/notifications")
def get_notifications(_user=Depends(require_authenticated_user)):
    return list(store.list_social_notifications())


@router.get("/notifications/unread-count")
def get_notification_unread_count(request: Request, user=Depends(require_authenticated_user)):
    _limit_public_read(request, "notification-unread", limit=120)
    return {"user_id": user.id, "unread_count": store.unread_social_notification_count()}


@router.post("/notifications/read")
def mark_notifications_read(
    payload: NotificationsReadRequest,
    user=Depends(require_authenticated_user),
):
    _limit_user_action(user.id, "notification-read", 120, window_seconds=5 * 60)
    read_ids = store.mark_social_notifications_read(payload.notification_ids)
    return {
        "user_id": user.id,
        "read_ids": read_ids,
        "unread_count": store.unread_social_notification_count(),
    }


@router.post("/follows/{user_id}")
def follow_user(user_id: str, _user=Depends(require_authenticated_user)):
    _limit_social_engagement(_user.id)
    return store.set_user_follow(user_id, True)


@router.delete("/follows/{user_id}")
def unfollow_user(user_id: str, _user=Depends(require_authenticated_user)):
    _limit_social_engagement(_user.id)
    return store.set_user_follow(user_id, False)


@router.delete("/followers/{user_id}")
def remove_follower(user_id: str, _user=Depends(require_authenticated_user)):
    return store.remove_follower(user_id)


@router.post("/blocks/{user_id}")
def block_user(user_id: str, _user=Depends(require_authenticated_user)):
    return store.set_user_block(user_id, True)


@router.delete("/blocks/{user_id}")
def unblock_user(user_id: str, _user=Depends(require_authenticated_user)):
    return store.set_user_block(user_id, False)


@router.post("/reports")
def report_social_content(
    payload: SocialReportCreateRequest,
    user=Depends(require_authenticated_user),
):
    _limit_user_action(
        user.id,
        "create-report",
        _positive_env("SOCIAL_REPORTS_PER_USER_DAY", 10),
    )
    try:
        ensure_allowed_content(payload.reason)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    report = store.create_social_report(
        report_id=f"report_{uuid4().hex[:10]}",
        target_type=payload.target_type,
        target_id=payload.target_id,
        reason=payload.reason,
    )
    send_moderation_report_email(
        report_id=report.id,
        target_type=report.target_type,
        target_id=report.target_id,
        reporter_user_id=report.reporter_user_id,
        reason=report.reason,
    )
    return report


@router.get("/posts/{post_id}", response_model=SocialPost)
def get_post(post_id: str, request: Request, user=Depends(require_authenticated_user)):
    _limit_public_read(request, "post-detail", limit=240)
    post = store.get_visible_post(post_id, user.id)
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found.")
    return with_verified_upload_dimensions([post])[0]


@router.post("/posts/{post_id}/media-dimensions")
def get_post_media_dimensions(
    post_id: str, request: Request, response: Response,
    user=Depends(require_authenticated_user),
):
    _limit_public_read(request, "media-dimensions", limit=120)
    response.headers["Cache-Control"] = "private, no-store"
    post = store.get_visible_post(post_id, user.id)
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found.")
    return resolve_post_media_dimensions(post, user.id)


@router.post("/posts/{post_id}/likes")
def like_post(post_id: str, _user=Depends(require_authenticated_user)):
    _limit_social_engagement(_user.id)
    state = store.set_post_like(post_id, True)
    if state is None:
        raise HTTPException(status_code=404, detail="Post not found.")
    return state


@router.delete("/posts/{post_id}")
def delete_post(post_id: str, user=Depends(require_authenticated_user)):
    post = store.get_post(post_id)
    if post is None or post.user_id != user.id:
        raise HTTPException(status_code=404, detail="Post not found.")
    queue_post_media_deletion(user.id, [item.id for item in post.media])
    deleted = store.delete_post(post_id, user.id)
    if deleted is None:
        raise HTTPException(status_code=404, detail="Post not found.")
    run_media_cleanup()
    return {"deleted": True}


@router.delete("/posts/{post_id}/likes")
def unlike_post(post_id: str, _user=Depends(require_authenticated_user)):
    _limit_social_engagement(_user.id)
    state = store.set_post_like(post_id, False)
    if state is None:
        raise HTTPException(status_code=404, detail="Post not found.")
    return state


@router.post("/posts/{post_id}/reposts")
def repost_post(post_id: str, _user=Depends(require_authenticated_user)):
    _limit_social_engagement(_user.id)
    state = store.set_post_repost(post_id, True)
    if state is None:
        raise HTTPException(status_code=404, detail="Post not found.")
    return state


@router.delete("/posts/{post_id}/reposts")
def unrepost_post(post_id: str, _user=Depends(require_authenticated_user)):
    _limit_social_engagement(_user.id)
    state = store.set_post_repost(post_id, False)
    if state is None:
        raise HTTPException(status_code=404, detail="Post not found.")
    return state


@router.post("/posts/{post_id}/rsvp")
def join_event(post_id: str, _user=Depends(require_authenticated_user)):
    _limit_social_engagement(_user.id)
    state = store.set_event_rsvp(post_id, True)
    if state is None:
        raise HTTPException(status_code=404, detail="Event post not found.")
    return state


@router.delete("/posts/{post_id}/rsvp")
def leave_event(post_id: str, _user=Depends(require_authenticated_user)):
    _limit_social_engagement(_user.id)
    state = store.set_event_rsvp(post_id, False)
    if state is None:
        raise HTTPException(status_code=404, detail="Event post not found.")
    return state


@router.get("/posts/{post_id}/attendees")
def list_event_attendees(post_id: str, _user=Depends(require_authenticated_user)):
    attendees = store.list_event_attendees(post_id)
    if attendees is None:
        raise HTTPException(status_code=404, detail="Event post not found.")
    return attendees


@router.get("/posts/{post_id}/chat")
def list_event_chat(post_id: str, _user=Depends(require_authenticated_user)):
    post = store.get_post(post_id)
    if post is None or post.post_type not in {"surf_plan", "looking_for_buddy"}:
        raise HTTPException(status_code=404, detail="Event post not found.")
    messages = store.list_event_chat_messages(post_id)
    if messages is None:
        raise _event_chat_forbidden(post_id)
    return messages


class EventChatReadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    last_message_id: str = Field(min_length=1, max_length=160, pattern=r"^[A-Za-z0-9_-]+$")


@router.post("/posts/{post_id}/chat/read")
def mark_event_chat_read(post_id: str, payload: EventChatReadRequest, response: Response,
                         user=Depends(require_authenticated_user)):
    _limit_user_action(user.id, "event-chat-read", 120)
    if not store.can_access_event_chat(post_id):
        raise _event_chat_forbidden(post_id)
    if not store.mark_event_chat_read(post_id, payload.last_message_id):
        raise HTTPException(status_code=404, detail="Message not found in this event chat.")
    response.headers["Cache-Control"] = "private, no-store"
    return {"user_id": user.id, "post_id": post_id, "last_message_id": payload.last_message_id}


def _event_chat_forbidden(post_id: str) -> HTTPException:
    settings = store.get_event_chat_settings(post_id)
    if settings is not None and settings["left"]:
        return HTTPException(status_code=403, detail={
            "code": "event_chat_left",
            "message": "You left this event chat. Rejoin to read or send messages.",
        })
    return HTTPException(status_code=403, detail="Join this event to enter its group chat.")


def _event_chat_settings_result(post_id: str, result: dict[str, object] | None, response: Response):
    if result is None:
        post = store.get_post(post_id)
        if post is None or post.post_type not in {"surf_plan", "looking_for_buddy"}:
            raise HTTPException(status_code=404, detail="Event post not found.")
        raise HTTPException(status_code=403, detail="Join this event to enter its group chat.")
    response.headers["Cache-Control"] = "private, no-store"
    return result


@router.get("/posts/{post_id}/chat/settings")
def get_event_chat_settings(post_id: str, response: Response, _user=Depends(require_authenticated_user)):
    return _event_chat_settings_result(post_id, store.get_event_chat_settings(post_id), response)


@router.patch("/posts/{post_id}/chat/settings")
def update_event_chat_settings(
    post_id: str, payload: EventChatSettingsUpdateRequest, response: Response,
    user=Depends(require_authenticated_user),
):
    _limit_user_action(user.id, "event-chat-settings", 200)
    return _event_chat_settings_result(
        post_id, store.set_event_chat_settings(post_id, muted=payload.muted), response,
    )


@router.post("/posts/{post_id}/chat/leave")
def leave_event_chat(post_id: str, response: Response, user=Depends(require_authenticated_user)):
    _limit_user_action(user.id, "event-chat-settings", 200)
    return _event_chat_settings_result(post_id, store.set_event_chat_settings(post_id, left=True), response)


@router.post("/posts/{post_id}/chat/join")
def rejoin_event_chat(post_id: str, response: Response, user=Depends(require_authenticated_user)):
    _limit_user_action(user.id, "event-chat-settings", 200)
    return _event_chat_settings_result(post_id, store.set_event_chat_settings(post_id, left=False), response)


@router.post("/posts/{post_id}/chat")
def create_event_chat_message(
    post_id: str,
    payload: EventChatMessageCreateRequest,
    user=Depends(require_authenticated_user),
):
    _limit_user_action(
        user.id,
        "event-chat-message",
        _positive_env("SOCIAL_EVENT_CHAT_MESSAGES_PER_USER_DAY", 100),
    )
    text = payload.text.strip()
    try:
        ensure_allowed_content(text)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    post = store.get_post(post_id)
    if post is None or post.post_type not in {"surf_plan", "looking_for_buddy"}:
        raise HTTPException(status_code=404, detail="Event post not found.")
    message = store.add_event_chat_message(
        post_id=post_id,
        message_id=f"event_message_{uuid4().hex[:12]}",
        text=text,
        client_message_id=payload.client_message_id,
        attachment_id=payload.attachment_id,
    )
    if message is None:
        raise _event_chat_forbidden(post_id)
    return message


@router.post("/comments")
def create_comment(
    payload: SocialCommentCreateRequest,
    user=Depends(require_authenticated_user),
):
    _limit_user_action(
        user.id,
        "create-comment",
        _positive_env("SOCIAL_COMMENTS_PER_USER_DAY", 100),
    )
    try:
        ensure_allowed_content(payload.text)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    state = store.add_comment(
        post_id=payload.post_id,
        comment_id=f"comment_{uuid4().hex[:10]}",
        text=payload.text.strip(),
        reply_to_comment_id=payload.reply_to_comment_id,
    )
    if state is None:
        raise HTTPException(status_code=404, detail="Post or parent comment not found.")
    return state


@router.delete("/comments/{comment_id}")
def delete_comment(comment_id: str, _user=Depends(require_authenticated_user)):
    state = store.delete_comment(comment_id)
    if state is None:
        raise HTTPException(status_code=404, detail="Comment not found.")
    return state


@router.post("/comments/{comment_id}/likes")
def like_comment(comment_id: str, _user=Depends(require_authenticated_user)):
    state = store.set_comment_like(comment_id, True)
    if state is None:
        raise HTTPException(status_code=404, detail="Comment not found.")
    return state


@router.delete("/comments/{comment_id}/likes")
def unlike_comment(comment_id: str, _user=Depends(require_authenticated_user)):
    state = store.set_comment_like(comment_id, False)
    if state is None:
        raise HTTPException(status_code=404, detail="Comment not found.")
    return state


@router.post(
    "/media/uploads",
    response_model=DirectMediaUploadReservationResponse,
)
def create_direct_media_upload(
    payload: DirectMediaUploadCreateRequest,
    request: Request,
    user=Depends(require_authenticated_user),
):
    # Count rejected attempts too, before signing URLs or contacting providers.
    api_rate_limiter.enforce(
        RateLimitRule("social:media-reserve:user", user.id, 12, 60),
        RateLimitRule("social:media-reserve:client", _client_ip_hash(request), 24, 60),
    )
    storage = configured_media_storage()
    use_bunny = payload.media_type == "video" and bunny_stream_enabled()
    if not isinstance(storage, R2MediaStorage):
        raise HTTPException(
            status_code=409,
            detail="Direct uploads are unavailable in this environment.",
        )
    if not user.email_verified and not user.premium:
        raise HTTPException(
            status_code=403,
            detail="Verify your email before uploading media.",
        )

    content_type, extension = _validated_direct_media_type(
        payload.media_type,
        payload.content_type,
    )
    max_bytes = (
        MAX_BUNNY_VIDEO_BYTES
        if use_bunny
        else MAX_VIDEO_BYTES
        if payload.media_type == "video"
        else MAX_PHOTO_BYTES
    )
    if payload.size_bytes > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"File is too large. Limit is {max_bytes // (1024 * 1024)} MB.",
        )
    thumbnail_content_type: str | None = None
    thumbnail_extension: str | None = None
    if use_bunny:
        thumbnail_content_type = None
        thumbnail_extension = None
    elif payload.thumbnail_size_bytes > 0 or payload.thumbnail_content_type is not None:
        if payload.thumbnail_size_bytes <= 0 or payload.thumbnail_content_type is None:
            raise HTTPException(status_code=400, detail="Thumbnail details are incomplete.")
        thumbnail_content_type, thumbnail_extension = _validated_direct_media_type(
            "photo",
            payload.thumbnail_content_type,
        )
        if payload.thumbnail_size_bytes > MAX_THUMBNAIL_BYTES:
            raise HTTPException(
                status_code=413,
                detail="Thumbnail is too large. Limit is 2 MB.",
            )
    elif payload.media_type == "photo":
        raise HTTPException(status_code=400, detail="Photos require a thumbnail.")

    now = datetime.now(timezone.utc)
    ttl_seconds = (
        max(_direct_upload_ttl_seconds(), 15 * 60)
        if use_bunny
        else _direct_upload_ttl_seconds()
    )
    expires_at = now + timedelta(seconds=ttl_seconds)
    media_id = f"media_{uuid4().hex[:16]}"
    user_path = hashlib.sha256(user.id.encode("utf-8")).hexdigest()[:16]
    pending_name = f"pending/{user_path}/{media_id}{extension}"
    final_name = f"media/{user_path}/{media_id}{extension}"
    pending_thumbnail_name = (
        f"pending/{user_path}/{media_id}_thumb{thumbnail_extension}"
        if thumbnail_extension is not None
        else None
    )
    final_thumbnail_name = (
        f"media/{user_path}/{media_id}_thumb{thumbnail_extension}"
        if thumbnail_extension is not None
        else None
    )
    if use_bunny:
        pending_thumbnail_name = None
        final_thumbnail_name = None
        # No Bunny resource or mutable TUS grant exists before quota admission.
        # The exact-length, immutable R2 original is imported server-side later.
        public_url = thumbnail_public_url = ""
    else:
        public_url = storage.public_object_url(final_name)
        thumbnail_public_url = (
            storage.public_object_url(final_thumbnail_name)
            if final_thumbnail_name is not None
            else public_url
        )
    reservation = UploadReservation(
        id=media_id,
        user_id=user.id,
        client_ip_hash=_client_ip_hash(request),
        media_type=payload.media_type,
        content_type=content_type,
        thumbnail_content_type=thumbnail_content_type,
        expected_bytes=(MAX_SOCIAL_VIDEO_STORAGE_BYTES if use_bunny else payload.size_bytes),
        expected_thumbnail_bytes=0 if use_bunny else payload.thumbnail_size_bytes,
        pending_name=pending_name,
        final_name=final_name,
        pending_thumbnail_name=pending_thumbnail_name,
        final_thumbnail_name=final_thumbnail_name,
        public_url=public_url,
        thumbnail_public_url=thumbnail_public_url,
        status="pending",
        created_at=now,
        expires_at=expires_at,
        storage_provider="bunny_stream" if use_bunny else "r2",
        external_id=None,
        chat_source_name=pending_name if use_bunny else None,
        chat_source_bytes=payload.size_bytes if use_bunny else 0,
        chat_import_state="staged" if use_bunny else None,
    )
    try:
        upload_ledger.reserve(
            reservation,
            UploadLimits.from_env(premium=user.premium),
        )
    except UploadQuotaExceeded as error:
        raise HTTPException(status_code=429, detail=str(error)) from error

    try:
        upload_url = storage.create_direct_upload_url(
            pending_name,
            content_type=content_type,
            content_length=payload.size_bytes,
            expires_seconds=ttl_seconds,
        )
        thumbnail_upload = None
        if pending_thumbnail_name is not None and thumbnail_content_type is not None:
            thumbnail_url = storage.create_direct_upload_url(
                pending_thumbnail_name,
                content_type=thumbnail_content_type,
                content_length=payload.thumbnail_size_bytes,
                expires_seconds=ttl_seconds,
            )
            thumbnail_upload = DirectUploadTarget(
                url=thumbnail_url,
                headers={
                    "Content-Type": thumbnail_content_type,
                    "If-None-Match": "*",
                },
            )
    except Exception:
        # A URL may already have been signed before a later signing step fails.
        upload_ledger.cancel_social_upload(media_id, user.id)
        raise

    return DirectMediaUploadReservationResponse(
        id=media_id,
        media_type=payload.media_type,
        upload=DirectUploadTarget(
            url=upload_url,
            headers={"Content-Type": content_type, "If-None-Match": "*"},
            protocol="put",
        ),
        thumbnail_upload=thumbnail_upload,
        expires_at=expires_at,
    )


@router.post("/media/uploads/{reservation_id}/complete")
def complete_direct_media_upload(
    reservation_id: str,
    user=Depends(require_authenticated_user),
):
    api_rate_limiter.enforce(RateLimitRule("social:media-complete:user", user.id, 90, 60))
    storage = configured_media_storage()
    if not isinstance(storage, R2MediaStorage):
        raise HTTPException(status_code=409, detail="Direct uploads are unavailable.")
    reservation = upload_ledger.get(reservation_id, user.id)
    if reservation is None or reservation.purpose != "social":
        raise HTTPException(status_code=404, detail="Upload reservation not found.")
    if reservation.status in {"complete", "used"}:
        return _reservation_attachment(reservation)
    if reservation.status != "pending":
        raise HTTPException(status_code=409, detail="This upload is no longer active.")
    if reservation.storage_provider == "bunny_stream":
        try:
            completed = complete_staged_video(reservation, storage, upload_ledger, BunnyStreamClient())
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return _reservation_attachment(completed)

    if reservation.expires_at < datetime.now(timezone.utc):
        upload_ledger.cancel_social_upload(reservation.id, user.id)
        raise HTTPException(status_code=410, detail="Upload link expired. Try again.")

    def promote(reservation):
        media_metadata = storage.object_metadata(reservation.pending_name)
        _validate_uploaded_object(
            media_metadata.size,
            media_metadata.content_type,
            reservation.expected_bytes,
            reservation.content_type,
        )
        dimensions = None
        if reservation.media_type == "photo":
            try:
                dimensions = image_display_dimensions(
                    storage.read_object_range(
                        reservation.pending_name, 0,
                        min(IMAGE_HEADER_MAX_BYTES, media_metadata.size) - 1,
                    ),
                    reservation.content_type,
                )
            except Exception:
                # Geometry is an optional optimization, not a new upload gate.
                # Large EXIF/ICC headers may exceed the bounded range probe.
                dimensions = None
        if reservation.media_type == "video":
            duration = mp4_duration_seconds(
                storage,
                reservation.pending_name,
                media_metadata.size,
            )
            if duration is None:
                raise ValueError("Could not verify the video. Export it as an MP4 and retry.")
            if duration > MAX_VIDEO_DURATION_SECONDS:
                raise ValueError("Videos can be up to 60 seconds long.")

        if reservation.pending_thumbnail_name is not None:
            thumbnail_metadata = storage.object_metadata(
                reservation.pending_thumbnail_name
            )
            _validate_uploaded_object(
                thumbnail_metadata.size,
                thumbnail_metadata.content_type,
                reservation.expected_thumbnail_bytes,
                reservation.thumbnail_content_type or "",
            )

        storage.promote_object(
            reservation.pending_name,
            reservation.final_name,
            content_type=reservation.content_type,
        )
        if (
            reservation.pending_thumbnail_name is not None
            and reservation.final_thumbnail_name is not None
            and reservation.thumbnail_content_type is not None
        ):
            storage.promote_object(
                reservation.pending_thumbnail_name,
                reservation.final_thumbnail_name,
                content_type=reservation.thumbnail_content_type,
            )
        return dimensions

    try:
        completed = upload_ledger.promote_social_upload(reservation.id, user.id, promote)
    except ValueError as error:
        upload_ledger.cancel_social_upload(reservation.id, user.id)
        raise HTTPException(status_code=400, detail=str(error)) from error
    except Exception as error:
        raise HTTPException(
            status_code=400,
            detail="Upload did not arrive correctly. Try again.",
        ) from error

    return _reservation_attachment(completed)


@router.delete("/media/uploads/{reservation_id}")
def cancel_direct_media_upload(
    reservation_id: str,
    user=Depends(require_authenticated_user),
):
    try:
        upload_ledger.cancel_social_upload(reservation_id, user.id)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    return {"canceled": True}


@router.post("/media")
async def upload_media(
    request: Request,
    _user=Depends(require_authenticated_user),
    file: UploadFile = File(...),
    thumbnail: UploadFile | None = File(None),
):
    storage = configured_media_storage()
    if isinstance(storage, R2MediaStorage):
        raise HTTPException(
            status_code=426,
            detail="Update TYDES to use protected direct media uploads.",
        )
    extension = _image_extension(file)
    media_type = "photo"
    if extension is None:
        extension = _video_extension(file)
        media_type = "video"
    if extension is None:
        raise HTTPException(status_code=400, detail="Only photos and videos are supported.")

    media_id = f"media_{uuid4().hex[:10]}"
    base_url = _request_public_base_url(request)
    object_name = f"{media_id}{extension}"
    max_bytes = MAX_VIDEO_BYTES if media_type == "video" else MAX_PHOTO_BYTES
    stored_media = storage.store_upload(
        file,
        object_name,
        max_bytes,
        local_base_url=base_url,
    )

    thumb_url: str | None = None
    if media_type == "photo":
        thumb_extension = (
            _image_extension(thumbnail) if thumbnail is not None else None
        )
        if thumb_extension is None:
            raise HTTPException(status_code=400, detail="Thumbnail must be a photo.")
        stored_thumb = storage.store_upload(
            thumbnail,
            f"{media_id}_thumb{thumb_extension}",
            MAX_PHOTO_BYTES,
            local_base_url=base_url,
        )
        thumb_url = stored_thumb.url
    elif thumbnail is not None:
        thumb_extension = _image_extension(thumbnail)
        if thumb_extension is None:
            raise HTTPException(status_code=400, detail="Video thumbnail must be a photo.")
        stored_thumb = storage.store_upload(
            thumbnail,
            f"{media_id}_thumb{thumb_extension}",
            MAX_PHOTO_BYTES,
            local_base_url=base_url,
        )
        thumb_url = stored_thumb.url

    return SocialMediaAttachment(
        id=media_id,
        media_type=media_type,
        url=stored_media.url,
        thumbnail_url=thumb_url or stored_media.url,
    )


def _image_extension(file: UploadFile) -> str | None:
    if file.content_type in ALLOWED_IMAGE_TYPES:
        return ALLOWED_IMAGE_TYPES[file.content_type]
    suffix = Path(file.filename or "").suffix.lower()
    if suffix == ".jpeg":
        return ".jpg"
    if suffix in ALLOWED_IMAGE_EXTENSIONS:
        return suffix
    return None


def _video_extension(file: UploadFile) -> str | None:
    if file.content_type in ALLOWED_VIDEO_TYPES:
        return ALLOWED_VIDEO_TYPES[file.content_type]
    suffix = Path(file.filename or "").suffix.lower()
    if suffix in ALLOWED_VIDEO_EXTENSIONS:
        return suffix
    return None


def _validated_direct_media_type(
    media_type: str,
    content_type: str,
) -> tuple[str, str]:
    normalized = content_type.strip().lower().split(";", 1)[0]
    allowed = ALLOWED_VIDEO_TYPES if media_type == "video" else ALLOWED_IMAGE_TYPES
    extension = allowed.get(normalized)
    if extension is None:
        label = "video" if media_type == "video" else "photo"
        raise HTTPException(status_code=400, detail=f"Unsupported {label} format.")
    return normalized, extension


def _direct_upload_ttl_seconds() -> int:
    raw = os.getenv("MEDIA_UPLOAD_URL_TTL_SECONDS", "300").strip()
    try:
        value = int(raw)
    except ValueError:
        value = 300
    return min(max(value, 60), 600)


def _daily_post_limit() -> int:
    raw = os.getenv("SOCIAL_DAILY_POST_LIMIT", "20").strip()
    try:
        value = int(raw)
    except ValueError:
        value = 20
    return min(max(value, 1), 100)


def _positive_env(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _limit_social_engagement(user_id: str) -> None:
    # One shared account budget across creating AND undoing activity. Separate
    # endpoint buckets would let a toggle loop continually recreate inbox rows.
    # The existing persistent limiter fails closed across replicas/restarts.
    api_rate_limiter.enforce(
        RateLimitRule("social:engagement:user:5min", user_id, 120, 5 * 60),
        RateLimitRule("social:engagement:user:day", user_id, 1000, 24 * 60 * 60),
    )


def _limit_user_action(
    user_id: str,
    scope: str,
    limit: int,
    *,
    window_seconds: int = 24 * 60 * 60,
) -> None:
    api_rate_limiter.enforce(
        RateLimitRule(
            scope=f"social:{scope}:user",
            key=user_id,
            limit=limit,
            window_seconds=window_seconds,
        )
    )


def _limit_public_read(request: Request, scope: str, *, limit: int) -> None:
    api_rate_limiter.enforce(
        RateLimitRule(
            scope=f"social:read:{scope}",
            key=account_or_client_rate_limit_key(request),
            limit=limit,
            window_seconds=5 * 60,
        )
    )


def _client_ip_hash(request: Request) -> str:
    client_ip = request.client.host if request.client is not None else "unknown"
    return hashlib.sha256(client_ip.encode("utf-8")).hexdigest()


def _validate_uploaded_object(
    actual_bytes: int,
    actual_content_type: str,
    expected_bytes: int,
    expected_content_type: str,
) -> None:
    if actual_bytes != expected_bytes:
        raise ValueError("Uploaded file size did not match the reservation.")
    normalized_actual = actual_content_type.strip().lower().split(";", 1)[0]
    if normalized_actual != expected_content_type:
        raise ValueError("Uploaded file type did not match the reservation.")


def _reservation_attachment(
    reservation: UploadReservation,
) -> SocialMediaAttachment:
    fallback_url = None
    if reservation.storage_provider == "bunny_stream":
        bunny = BunnyStreamClient()
        fallback_url = bunny.fallback_url(
            reservation.external_id or reservation.final_name,
        )
    return SocialMediaAttachment(
        id=reservation.id,
        media_type=reservation.media_type,
        url=reservation.public_url,
        thumbnail_url=reservation.thumbnail_public_url,
        fallback_url=fallback_url,
        width=reservation.media_width,
        height=reservation.media_height,
        dimensions_verified=(reservation.media_width is not None and reservation.media_height is not None),
    )


def _discard_pending_upload(
    storage: R2MediaStorage,
    reservation: UploadReservation,
) -> None:
    for object_name in (
        reservation.pending_name,
        reservation.pending_thumbnail_name,
    ):
        try:
            storage.delete_object(object_name)
        except Exception:
            pass


def _request_public_base_url(request: Request) -> str:
    configured_url = public_backend_url()
    if configured_url != DEFAULT_PUBLIC_BACKEND_URL:
        return configured_url
    return str(request.base_url).rstrip("/")


@router.post("/posts")
def create_post(
    payload: SocialPostCreateRequest,
    user=Depends(require_authenticated_user),
):
    daily_post_limit = _daily_post_limit()
    now = datetime.now(timezone.utc)
    if (
        store.count_user_posts_since(user.id, now - timedelta(days=1))
        >= daily_post_limit
    ):
        raise HTTPException(
            status_code=429,
            detail=(
                f"You can create up to {daily_post_limit} posts or events per day."
            ),
            headers={"Retry-After": str(60 * 60)},
        )
    api_rate_limiter.enforce(
        RateLimitRule(
            scope="social:create-post:user",
            key=user.id,
            limit=daily_post_limit * 2,
            window_seconds=24 * 60 * 60,
        )
    )
    try:
        ensure_allowed_content(payload.body)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    media = [
        item.model_copy(update={"dimensions_verified": False})
        for item in payload.media
        if item.media_type in {"photo", "video"}
    ][:MAX_MEDIA_PER_POST]
    if len({item.id for item in media}) != len(media):
        raise HTTPException(status_code=400, detail="Duplicate media is not allowed.")
    if isinstance(configured_media_storage(), R2MediaStorage) and media:
        try:
            completed_uploads = upload_ledger.assert_completed_media(
                user.id,
                [
                    (item.id, item.media_type, item.url, item.thumbnail_url)
                    for item in media
                ],
            )
            # Older clients may omit dimensions or return thumbnail sizes.
            # Persist the trusted upload result, not that transient client copy.
            media = [
                item.model_copy(update={
                    "width": reservation.media_width if reservation.media_width is not None else item.width,
                    "height": reservation.media_height if reservation.media_height is not None else item.height,
                    "dimensions_verified": (reservation.media_width is not None and reservation.media_height is not None),
                })
                for item, reservation in zip(media, completed_uploads, strict=True)
            ]
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
    post = SocialPost(
        id=f"post_{uuid4().hex[:8]}",
        user_id=user.id,
        author_name=user.display_name,
        author_handle=user.handle,
        author_avatar_url=user.avatar_url,
        author_premium=user.premium,
        spot_id=payload.spot_id,
        post_type=payload.post_type,
        visibility=payload.visibility,
        body=payload.body,
        media=media,
        meetup_date=payload.meetup_date,
        meetup_end_date=payload.meetup_end_date,
        created_at=datetime.now(timezone.utc),
    )
    if media:
        try:
            upload_ledger.mark_used(user.id, [item.id for item in media])
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
    created = store.add_post(post)
    return created
