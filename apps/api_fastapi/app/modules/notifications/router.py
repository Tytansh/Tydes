"""Verified account/device opt-in; no endpoint/token/key readback API."""
from __future__ import annotations

import hashlib
import os
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.concurrency import run_in_threadpool

from app.core.auth import require_authenticated_user
from app.core.alert_scheduler import enabled as evaluation_enabled
from app.core.models import User
from app.core.push_rollout import allows_user
from app.core.push_sender import get_push_repository
from app.core.push_test_service import send_test_notification, test_enabled_for
from app.core.push_transport import (
    apns_configuration, delivery_enabled, validate_apns_token,
    validate_web_subscription, web_configuration,
)
from app.core.rate_limit import RateLimitRule, api_rate_limiter, client_rate_limit_key
from app.core.social_push_repository import ACTIVITIES, social_push_enabled
from app.core.event_chat_push import cutoff as event_chat_push_cutoff
from app.core.store import store


router = APIRouter(prefix="/notifications/push", tags=["notifications"])
_BINDING_PATTERN = r"^[A-Za-z0-9_-]{16,128}$"


class PushKeysRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    p256dh: str = Field(min_length=86, max_length=90)
    auth: str = Field(min_length=22, max_length=24)


class WebSubscriptionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    endpoint: str = Field(min_length=20, max_length=2048)
    keys: PushKeysRequest
    expirationTime: float | None = Field(default=None, ge=0, le=9007199254740991, allow_inf_nan=False)


class PushRegistrationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    platform: Literal["web", "apns"]
    installation_id: str = Field(min_length=16, max_length=128, pattern=_BINDING_PATTERN)
    generation: str = Field(min_length=16, max_length=128, pattern=_BINDING_PATTERN)
    subscription: WebSubscriptionRequest | None = None
    token: str | None = Field(default=None, min_length=32, max_length=512, pattern=r"^[0-9a-f]+$")
    environment: Literal["sandbox", "production"] | None = None

    @model_validator(mode="after")
    def platform_fields(self):
        if self.platform == "web":
            if self.subscription is None or self.token is not None or self.environment is not None:
                raise ValueError("A web subscription is required.")
        elif self.subscription is not None or self.token is None or self.environment is None:
            raise ValueError("A native device registration is required.")
        return self


def _limit(request: Request, user: User, action: str, account_limit: int, client_limit: int, window: int):
    api_rate_limiter.enforce(
        RateLimitRule("push:" + action + ":account", user.id, account_limit, window),
        RateLimitRule("push:" + action + ":client", client_rate_limit_key(request), client_limit, window),
    )


def _session_hash(request: Request) -> str:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token or len(token) > 4096:
        raise HTTPException(401, "Sign in required")
    return hashlib.sha256(token.encode()).hexdigest()


def _repository():
    try:
        repository = get_push_repository(store)
    except Exception:
        repository = None
    if repository is None:
        raise HTTPException(503, "Push notifications are temporarily unavailable.", headers={"Retry-After": "15"})
    return repository


@router.get("/config")
def push_configuration(request: Request, response: Response, user: User = Depends(require_authenticated_user)):
    _limit(request, user, "config", 30, 90, 60)
    response.headers["Cache-Control"] = "private, no-store"
    available = False
    repository = None
    if allows_user(user.id):
        try:
            repository = get_push_repository(store)
            available = repository is not None
        except Exception:
            pass
    web_ready, public = web_configuration() if available else (False, None)
    apns_ready = apns_configuration() if available else False
    ready = bool(available and delivery_enabled() and evaluation_enabled() and (web_ready or apns_ready))
    social_ready = False
    if ready and social_push_enabled():
        try:
            database = getattr(repository, "database_url", None)
            social_ready = bool(database and database == getattr(store.postgres_auth, "database_url", None)
                                == getattr(store.postgres_social, "database_url", None)
                                == getattr(api_rate_limiter, "database_url", None))
        except Exception:
            pass
    return {
        "delivery_enabled": ready,
        "social_activities": sorted(ACTIVITIES - ({"message"} if os.getenv("SOCIAL_DM_PUSH_ENABLED", "false").lower() != "true" and event_chat_push_cutoff() is None else set())) if social_ready else [],
        "web": {"configured": web_ready, "public_key": public if web_ready else None},
        "apns": {"configured": apns_ready},
        "test_enabled": bool(available and web_ready and test_enabled_for(user.id)
                             and getattr(repository, "database_url", None)
                             and getattr(api_rate_limiter, "database_url", None) == repository.database_url),
    }


@router.put("/subscriptions")
def register_push(payload: PushRegistrationRequest, request: Request,
                  user: User = Depends(require_authenticated_user)):
    _limit(request, user, "register", 20, 60, 3600)
    if not delivery_enabled() or not evaluation_enabled() or not allows_user(user.id):
        raise HTTPException(503, "Closed-app notifications are not available yet.")
    repository = _repository()
    try:
        if payload.platform == "web":
            if not web_configuration()[0]:
                raise HTTPException(503, "Web push notifications are not available yet.")
            secret = validate_web_subscription(payload.subscription.model_dump(exclude_none=True))
            fingerprint_input = secret["endpoint"]
        else:
            if not apns_configuration() or payload.environment != os.getenv("PUSH_APNS_ENVIRONMENT"):
                raise HTTPException(503, "Notifications are not available for this app build.")
            token = validate_apns_token(payload.token, payload.environment)
            secret = {"token": token, "environment": payload.environment}
            fingerprint_input = payload.environment + ":" + token
        identifier = repository.register(
            user_id=user.id, session_hash=_session_hash(request), platform=payload.platform,
            fingerprint=hashlib.sha256(fingerprint_input.encode()).hexdigest(),
            installation_id=payload.installation_id, generation=payload.generation, payload=secret,
        )
    except PermissionError:
        raise HTTPException(401, "Sign in again to enable notifications.") from None
    except ValueError:
        raise HTTPException(409, "This device registration could not be confirmed. Check your signed-in account and try again.") from None
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, "Push setup is temporarily unavailable. Nothing was confirmed.") from None
    return {"id": identifier}


async def _empty_test_body(request: Request) -> None:
    if await request.body():
        raise HTTPException(422, "Notification tests do not accept a request body.")


@router.post("/subscriptions/{registration_id}/test")
async def test_push(registration_id: str, request: Request,
                    user: User = Depends(require_authenticated_user), _empty: None = Depends(_empty_test_body)):
    if not registration_id or len(registration_id) > 160 or any(not (c.isascii() and (c.isalnum() or c in "_-")) for c in registration_id):
        raise HTTPException(422, "Invalid push registration.")
    await run_in_threadpool(_limit, request, user, "test-setup", 10, 30, 3600)
    return await send_test_notification(store, registration_id=registration_id, user_id=user.id,
                                        session_hash=_session_hash(request))


@router.delete("/subscriptions/{registration_id}", status_code=204)
def revoke_push(registration_id: str, request: Request, user: User = Depends(require_authenticated_user)):
    _limit(request, user, "revoke", 60, 120, 3600)
    if not registration_id or len(registration_id) > 160 or any(not (c.isascii() and (c.isalnum() or c in "_-")) for c in registration_id):
        raise HTTPException(422, "Invalid push registration.")
    try:
        _repository().revoke(registration_id, user.id, _session_hash(request))
    except ValueError:
        raise HTTPException(409, "This registration changed. Refresh notifications and try again.") from None
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, "Removal could not be confirmed. Please try again.") from None
    return Response(status_code=204)
