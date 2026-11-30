from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.auth import require_authenticated_user
from app.core.direct_messages import DirectMessageService, get_direct_message_service
from app.core.models import User
from app.core.moderation import ensure_allowed_content
from app.core.rate_limit import RateLimitRule, api_rate_limiter
from app.core.message_pagination import MESSAGE_CURSOR_MAX_LENGTH, MESSAGE_PAGE_MAX_SIZE
from app.modules.messages.media_router import router as media_router

router = APIRouter(prefix="/messages", tags=["messages"])
router.include_router(media_router)


class StartConversation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recipient_user_id: str = Field(min_length=1, max_length=120)


class SendMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(default="", max_length=1600)
    client_message_id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    shared_post_id: str | None = Field(default=None, min_length=1, max_length=120)
    attachment_id: str | None = Field(default=None, min_length=1, max_length=120)

    @model_validator(mode="after")
    def valid_content(self):
        self.text = self.text.strip()
        if not self.text and not self.shared_post_id and not self.attachment_id:
            raise ValueError("Write a message, choose a post or add a photo/video.")
        if self.shared_post_id and self.attachment_id:
            raise ValueError("Share a post or an attachment, not both.")
        return self


class ReadMessages(BaseModel):
    model_config = ConfigDict(extra="forbid")
    last_message_id: str = Field(min_length=1, max_length=120)


class UpdateSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    muted: bool = Field(strict=True)


class UpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    accepted: bool | None = None
    declined: bool | None = None

    @model_validator(mode="after")
    def valid_action(self):
        if self.accepted is None and self.declined is None:
            raise ValueError("No request change supplied.")
        if self.accepted is True and self.declined is True:
            raise ValueError("A request cannot be accepted and declined together.")
        return self


def _read_limit(user: User):
    api_rate_limiter.enforce(RateLimitRule(scope="messages:read", key=user.id, limit=240, window_seconds=300))


@router.get("/threads")
def list_threads(user: User = Depends(require_authenticated_user), service: DirectMessageService = Depends(get_direct_message_service)):
    _read_limit(user)
    return service.list_threads(user)


@router.get("/unread-count")
def unread_count(user: User = Depends(require_authenticated_user), service: DirectMessageService = Depends(get_direct_message_service)):
    _read_limit(user)
    return service.unread_count(user)


@router.get("/threads/page")
def list_thread_page(
    limit: int = Query(default=25, ge=1, le=MESSAGE_PAGE_MAX_SIZE),
    cursor: str | None = Query(default=None, max_length=MESSAGE_CURSOR_MAX_LENGTH),
    user: User = Depends(require_authenticated_user),
    service: DirectMessageService = Depends(get_direct_message_service),
):
    _read_limit(user)
    try:
        return service.inbox_page(user, limit=limit, cursor=cursor)
    except ValueError as error:
        raise HTTPException(status_code=400, detail="Invalid inbox cursor. Refresh messages and try again.") from error


@router.post("/threads")
def start_thread(payload: StartConversation, user: User = Depends(require_authenticated_user), service: DirectMessageService = Depends(get_direct_message_service)):
    api_rate_limiter.enforce(RateLimitRule(scope="messages:start", key=user.id, limit=30, window_seconds=300))
    return service.create_thread(user, payload.recipient_user_id)


@router.get("/threads/{thread_id}")
def get_thread(thread_id: str, user: User = Depends(require_authenticated_user), service: DirectMessageService = Depends(get_direct_message_service)):
    _read_limit(user)
    return service.get_thread(user, thread_id)


@router.get("/threads/{thread_id}/messages/page")
def get_history_page(
    thread_id: str,
    limit: int = Query(default=30, ge=1, le=MESSAGE_PAGE_MAX_SIZE),
    cursor: str | None = Query(default=None, max_length=MESSAGE_CURSOR_MAX_LENGTH),
    user: User = Depends(require_authenticated_user),
    service: DirectMessageService = Depends(get_direct_message_service),
):
    _read_limit(user)
    try:
        return service.history_page(user, thread_id, limit=limit, cursor=cursor)
    except ValueError as error:
        raise HTTPException(status_code=400, detail="Invalid conversation cursor. Reopen the conversation and try again.") from error


@router.post("/threads/{thread_id}/messages")
def send_message(thread_id: str, payload: SendMessage, user: User = Depends(require_authenticated_user), service: DirectMessageService = Depends(get_direct_message_service)):
    api_rate_limiter.enforce(RateLimitRule(scope="messages:send", key=user.id, limit=20, window_seconds=60))
    try:
        ensure_allowed_content(payload.text)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    if payload.attachment_id is not None:
        return service.send(user, thread_id, payload.text, payload.client_message_id, payload.shared_post_id, payload.attachment_id)
    return service.send(user, thread_id, payload.text, payload.client_message_id, payload.shared_post_id)


@router.patch("/threads/{thread_id}/settings")
def update_settings(thread_id: str, payload: UpdateSettings, user: User = Depends(require_authenticated_user), service: DirectMessageService = Depends(get_direct_message_service)):
    api_rate_limiter.enforce(RateLimitRule(scope="messages:settings", key=user.id, limit=60, window_seconds=300))
    return service.set_muted(user, thread_id, payload.muted)


@router.delete("/threads/{thread_id}")
def delete_thread(thread_id: str, user: User = Depends(require_authenticated_user), service: DirectMessageService = Depends(get_direct_message_service)):
    api_rate_limiter.enforce(RateLimitRule(scope="messages:clear", key=user.id, limit=60, window_seconds=300))
    return service.clear_thread(user, thread_id)


@router.post("/threads/{thread_id}/read")
def read_messages(thread_id: str, payload: ReadMessages, user: User = Depends(require_authenticated_user), service: DirectMessageService = Depends(get_direct_message_service)):
    _read_limit(user)
    return service.mark_read(user, thread_id, payload.last_message_id)


@router.patch("/threads/{thread_id}/request")
def update_request(thread_id: str, payload: UpdateRequest, user: User = Depends(require_authenticated_user), service: DirectMessageService = Depends(get_direct_message_service)):
    api_rate_limiter.enforce(RateLimitRule(scope="messages:request", key=user.id, limit=60, window_seconds=300))
    return service.set_request(user, thread_id, payload.accepted, payload.declined)
