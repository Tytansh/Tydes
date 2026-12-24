from typing import Literal
import secrets

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.auth import require_authenticated_user
from app.core.community import CommunityService, get_community_service, guide, room_metadata
from app.core.models import User
from app.core.moderation import ensure_allowed_content
from app.core.rate_limit import RateLimitRule, api_rate_limiter
from app.modules.admin.router import require_admin_user

router = APIRouter(prefix="/community", tags=["community"])


class JoinRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    accept_rules: Literal[True]


class MessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(default="",max_length=600)
    attachment_id: str | None = Field(default=None,min_length=1,max_length=120)
    client_message_id: str = Field(min_length=1,max_length=80,pattern=r"^[A-Za-z0-9_-]+$")

    @field_validator("text")
    @classmethod
    def clean(cls,value):
        value=value.strip()
        ensure_allowed_content(value)
        return value

    @model_validator(mode="after")
    def has_content(self):
        if not self.text and self.attachment_id is None:
            raise ValueError("Write a message or add a photo or video.")
        return self


class ReportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=1,max_length=500)

    @field_validator("reason")
    @classmethod
    def clean(cls, value):
        if not value.strip():
            raise ValueError("Please describe the issue.")
        return value.strip()


def rate(user,scope,limit,seconds=60):
    api_rate_limiter.enforce(RateLimitRule(scope=f"community:{scope}",key=user.id,limit=limit,window_seconds=seconds))


@router.get("/guide")
def community_guide(user: User=Depends(require_authenticated_user)):
    rate(user,"guide",30)
    return guide()


@router.get("/rooms/{room_id}")
def room(room_id: str,user: User=Depends(require_authenticated_user),service: CommunityService=Depends(get_community_service)):
    rate(user,"read",180,300)
    return service.member(room_id,user)


@router.post("/rooms/{room_id}/join")
def join(room_id: str,payload: JoinRequest,user: User=Depends(require_authenticated_user),service: CommunityService=Depends(get_community_service)):
    rate(user,"membership",20,300)
    return service.member(room_id,user,True)


@router.post("/rooms/{room_id}/leave")
def leave(room_id: str,user: User=Depends(require_authenticated_user),service: CommunityService=Depends(get_community_service)):
    rate(user,"membership",20,300)
    return service.member(room_id,user,False)


@router.get("/rooms/{room_id}/messages")
def messages(room_id: str,before: int|None=Query(default=None,ge=1),limit: int=Query(default=30,ge=1,le=50),
             user: User=Depends(require_authenticated_user),service: CommunityService=Depends(get_community_service)):
    rate(user,"read",180,300)
    return service.page(room_id,user,before,limit)


@router.post("/rooms/{room_id}/messages")
def send(room_id: str,payload: MessageRequest,user: User=Depends(require_authenticated_user),service: CommunityService=Depends(get_community_service)):
    room_metadata(room_id)
    rate(user,"send",20)
    rate(user,"send-day",300,86400)
    row=service.repository.send(room_id,user,payload.text,payload.client_message_id,payload.attachment_id)
    return {"user_id":user.id,"message":row}


@router.delete("/rooms/{room_id}/messages/{message_id}")
def delete(room_id: str,message_id: str,user: User=Depends(require_authenticated_user),service: CommunityService=Depends(get_community_service)):
    room_metadata(room_id)
    rate(user,"delete",30)
    service.repository.hide(room_id,user.id,message_id)
    return {"deleted":True}


@router.post("/rooms/{room_id}/messages/{message_id}/report")
def report(room_id: str,message_id: str,payload: ReportRequest,user: User=Depends(require_authenticated_user),service: CommunityService=Depends(get_community_service)):
    rate(user,"report",10,3600)
    status=service.member(room_id,user)
    if not status["joined"]:
        raise HTTPException(403,"Join this community first.")
    row=service.repository.get_message(room_id,message_id)
    if row is None:
        raise HTTPException(404,"Message not found.")
    service.store.create_social_report(report_id="report_"+secrets.token_hex(12),target_type="message",
        target_id=message_id,reason=f"Community {room_id}: {payload.reason.strip()}")
    return {"reported":True}


@router.delete("/admin/rooms/{room_id}/messages/{message_id}")
def moderate(room_id: str,message_id: str,admin: User=Depends(require_admin_user),service: CommunityService=Depends(get_community_service)):
    room_metadata(room_id)
    rate(admin,"moderate",60)
    service.repository.hide(room_id,admin.id,message_id,admin=True)
    return {"deleted":True}
