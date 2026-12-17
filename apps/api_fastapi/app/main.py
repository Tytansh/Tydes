import asyncio
from contextlib import asynccontextmanager, suppress
import logging
import os

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from app.core.auth import EMAIL_VERIFICATION_REQUIRED_DETAIL
from app.core.runtime import (
    csv_env,
    media_dir_path,
    sync_seed_media_files,
    uses_local_media_storage,
)
from app.core.media_cleanup import run_media_cleanup
from app.core.social_media_geometry_backfill import backfill_recent_media_geometry
from app.core.store import store
from app.core.alert_scheduler import bounded_env as alert_bounded_env, enabled as alert_evaluation_enabled, run_alert_evaluations
from app.core.alert_worker_config import AlertWorkerConfig
from app.core.push_sender import run_push_deliveries
from app.core.social_push_sender import run_social_push_deliveries
from app.core.push_transport import delivery_enabled as push_delivery_enabled
from app.modules.ads.router import router as ads_router
from app.modules.admin.router import router as admin_router
from app.modules.alerts.router import router as alerts_router
from app.modules.auth.router import router as auth_router
from app.modules.billing.router import router as billing_router
from app.modules.community.router import router as community_router
from app.modules.forecasts.router import router as forecasts_router
from app.modules.messages.router import router as messages_router
from app.modules.notifications.router import router as notifications_router
from app.modules.social.router import router as social_router
from app.modules.spots.router import router as spots_router
from app.modules.public.router import router as public_router
from app.modules.trips.router import router as trips_router
from app.modules.users.router import router as users_router

logger = logging.getLogger(__name__)


class RequestBodyLimitMiddleware:
    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        max_bytes = _max_api_request_bytes()
        headers = {
            key.lower(): value
            for key, value in scope.get("headers", [])
        }
        raw_content_length = headers.get(b"content-length")
        if raw_content_length is not None:
            try:
                content_length = int(raw_content_length)
            except ValueError:
                await _body_limit_response(400, "Invalid Content-Length header.")(
                    scope,
                    receive,
                    send,
                )
                return
            if content_length > max_bytes:
                await _body_limit_response(413, "Request body is too large.")(
                    scope,
                    receive,
                    send,
                )
                return

            await self.app(scope, receive, send)
            return

        if scope.get("method", "GET").upper() not in {"POST", "PUT", "PATCH"}:
            await self.app(scope, receive, send)
            return

        buffered_messages = []
        received_bytes = 0
        while True:
            message = await receive()
            buffered_messages.append(message)
            if message.get("type") != "http.request":
                break
            received_bytes += len(message.get("body", b""))
            if received_bytes > max_bytes:
                await _body_limit_response(413, "Request body is too large.")(
                    scope,
                    receive,
                    send,
                )
                return
            if not message.get("more_body", False):
                break

        message_index = 0

        async def replay_receive():
            nonlocal message_index
            if message_index < len(buffered_messages):
                message = buffered_messages[message_index]
                message_index += 1
                return message
            return {"type": "http.request", "body": b"", "more_body": False}

        await self.app(scope, replay_receive, send)


def _body_limit_response(status_code: int, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"detail": detail})


async def _media_cleanup_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(run_media_cleanup)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Scheduled media cleanup failed")
        await asyncio.sleep(_media_cleanup_interval_seconds())


async def _alert_evaluation_loop() -> None:
    while True:
        if alert_evaluation_enabled():
            try:
                await asyncio.to_thread(run_alert_evaluations, store)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Scheduled alert worker failed")
        await asyncio.sleep(AlertWorkerConfig.from_env().interval_seconds)


async def _push_delivery_loop() -> None:
    while True:
        if push_delivery_enabled():
            try:
                await asyncio.to_thread(run_push_deliveries, store)
                # Social activity has its own default-off, canary-only gate;
                # it shares the same persistent spending/delivery budgets.
                await asyncio.to_thread(run_social_push_deliveries, store)
            except asyncio.CancelledError:
                raise
            except Exception:
                # Capability/device URLs can occur in provider errors. Do not
                # print exceptions or tracebacks containing private routing data.
                logger.error("Scheduled push delivery could not complete")
        await asyncio.sleep(alert_bounded_env("PUSH_DELIVERY_INTERVAL_SECONDS", 60, 60, 3600))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    cleanup_task = asyncio.create_task(_media_cleanup_loop())
    geometry_task = asyncio.create_task(backfill_recent_media_geometry())
    alert_task = asyncio.create_task(_alert_evaluation_loop())
    push_task = asyncio.create_task(_push_delivery_loop())
    lineup_task = asyncio.create_task(_community_lineup_loop())
    try:
        yield
    finally:
        geometry_task.cancel()
        cleanup_task.cancel()
        alert_task.cancel()
        push_task.cancel()
        lineup_task.cancel()
        with suppress(asyncio.CancelledError):
            await lineup_task
        with suppress(asyncio.CancelledError):
            await push_task
        with suppress(asyncio.CancelledError):
            await alert_task
        with suppress(asyncio.CancelledError):
            await geometry_task
        with suppress(asyncio.CancelledError):
            await cleanup_task
        from app.core.database import close_database_pools
        await asyncio.to_thread(close_database_pools)


async def _community_lineup_loop() -> None:
    from app.core.community_lineups import enabled, refresh_public_lineups
    while True:
        if enabled():
            try:
                await asyncio.to_thread(refresh_public_lineups)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("Community programme refresh unavailable")
        await asyncio.sleep(6 * 60 * 60)


def _media_cleanup_interval_seconds() -> int:
    raw = os.getenv("MEDIA_CLEANUP_INTERVAL_SECONDS", "3600").strip()
    try:
        value = int(raw)
    except ValueError:
        value = 3_600
    return min(max(value, 300), 24 * 60 * 60)


app = FastAPI(title="TYDES API", version="0.1.0", lifespan=lifespan)
MEDIA_DIR = media_dir_path()
MEDIA_DIR.mkdir(parents=True, exist_ok=True)
sync_seed_media_files()
ALLOWED_ORIGINS = csv_env("ALLOWED_ORIGINS", "*")

app.add_middleware(RequestBodyLimitMiddleware)


# Only identity bootstrap/recovery and explicitly public entry points may be
# reached without a verified session. Recovery routes still require identity in
# their own dependencies. Do not exempt whole auth/billing routers: future
# private endpoints must inherit the gate even without a dependency.
_UNVERIFIED_SESSION_ROUTES = frozenset({
    ("GET", "/api/v1/users/me"),
    ("GET", "/api/v1/auth/google/config"),
    ("POST", "/api/v1/auth/google/challenge"),
    ("POST", "/api/v1/auth/google"),
    ("POST", "/api/v1/auth/login"),
    ("POST", "/api/v1/auth/signup"),
    ("POST", "/api/v1/auth/verify-email"),
    ("POST", "/api/v1/auth/password-reset/request"),
    ("POST", "/api/v1/auth/password-reset/confirm"),
    ("POST", "/api/v1/auth/email-verification/request"),
    ("POST", "/api/v1/auth/email-verification/confirm"),
    ("POST", "/api/v1/auth/logout"),
    ("DELETE", "/api/v1/auth/account"),
    ("POST", "/api/v1/auth/waitlist"),
    # Provider callbacks authenticate themselves, not via a user's session.
    ("POST", "/api/v1/billing/webhooks/revenuecat"),
})


def _requires_verified_email(request) -> bool:
    path = request.scope["path"].rstrip("/")
    method = request.method.upper()
    if method == "OPTIONS" or not (path == "/api/v1" or path.startswith("/api/v1/")):
        return False
    if path == "/api/v1/public" or path.startswith("/api/v1/public/"):
        return False
    return (method, path) not in _UNVERIFIED_SESSION_ROUTES


@app.middleware("http")
async def bind_authenticated_user(request, call_next):
    authenticated_user = None
    auth_header = request.headers.get("authorization", "")
    scheme, _, token = auth_header.partition(" ")
    if scheme.lower() == "bearer" and token.strip():
        # Session resolution performs blocking database reads. Keep those off
        # the event loop so parallel map/forecast requests cannot stall the API.
        # Bind the returned identity below, in this request's own context.
        authenticated_user = await run_in_threadpool(
            store.resolve_session_user, token.strip(),
        )
    request.state.user = authenticated_user
    request.state.authenticated_user = authenticated_user is not None
    verification_required = _requires_verified_email(request)
    if verification_required and authenticated_user is None:
        response = JSONResponse(
            status_code=401,
            content={"detail": "Sign in required"},
            headers={"Cache-Control": "no-store"},
        )
    elif verification_required and not authenticated_user.email_verified:
        response = JSONResponse(
            status_code=403,
            content={"detail": EMAIL_VERIFICATION_REQUIRED_DETAIL},
            headers={"Cache-Control": "no-store"},
        )
    else:
        with store.request_user_context(authenticated_user):
            response = await call_next(request)
    path = request.scope["path"].rstrip("/")
    if (
        (path == "/api/v1" or path.startswith("/api/v1/"))
        and path != "/api/v1/public"
        and not path.startswith("/api/v1/public/")
    ):
        # Successful private reads and auth/bootstrap responses are sensitive
        # too. Override legacy endpoint cache headers so a shared edge cannot
        # serve a verified response to a later anonymous/unverified request.
        response.headers["Cache-Control"] = "private, no-store"
        for header in (
            "ETag", "Last-Modified", "Expires", "CDN-Cache-Control",
            "Cloudflare-CDN-Cache-Control", "Surrogate-Control",
        ):
            if header in response.headers:
                del response.headers[header]
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = (
        "camera=(), microphone=(), geolocation=(), payment=()"
    )
    if _request_is_https(request):
        response.headers["Strict-Transport-Security"] = (
            "max-age=31536000; includeSubDomains"
        )
    return response


# Keep CORS outside the early verification response so browser clients receive
# and can distinguish the recoverable 403 from an invalid/expired session.
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials="*" not in ALLOWED_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _request_is_https(request) -> bool:
    forwarded_proto = request.headers.get("x-forwarded-proto", "")
    return (
        request.url.scheme.lower() == "https"
        or forwarded_proto.split(",", maxsplit=1)[0].strip().lower() == "https"
    )


def _max_api_request_bytes() -> int:
    default = 100 * 1024 * 1024 if uses_local_media_storage() else 2 * 1024 * 1024
    raw = os.getenv("MAX_API_REQUEST_BYTES", str(default)).strip()
    try:
        value = int(raw)
    except ValueError:
        value = default
    return min(max(value, 1024), 100 * 1024 * 1024)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/health/ready")
async def readiness():
    repository = store.postgres_auth
    if repository is None:
        return {"status": "ready"}
    try:
        database_ready = await asyncio.to_thread(repository.ping)
    except Exception:
        logger.exception("Database readiness check failed")
        database_ready = False
    if not database_ready:
        return JSONResponse(
            status_code=503,
            content={"status": "unavailable"},
            headers={"Cache-Control": "no-store"},
        )
    return JSONResponse(
        content={"status": "ready"},
        headers={"Cache-Control": "no-store"},
    )


@app.get("/")
def root():
    return {
        "name": "TYDES API",
        "version": "0.1.0",
        "docs": "/docs",
        "api_base": "/api/v1",
    }


app.include_router(auth_router, prefix="/api/v1")
app.include_router(users_router, prefix="/api/v1")
app.include_router(spots_router, prefix="/api/v1")
app.include_router(public_router, prefix="/api/v1")
app.include_router(forecasts_router, prefix="/api/v1")
app.include_router(social_router, prefix="/api/v1")
app.include_router(messages_router, prefix="/api/v1")
app.include_router(community_router, prefix="/api/v1")
app.include_router(notifications_router, prefix="/api/v1")
app.include_router(trips_router, prefix="/api/v1")
app.include_router(alerts_router, prefix="/api/v1")
app.include_router(billing_router, prefix="/api/v1")
app.include_router(ads_router, prefix="/api/v1")
app.include_router(admin_router, prefix="/api/v1")

if uses_local_media_storage():
    app.mount("/media", StaticFiles(directory=MEDIA_DIR), name="media")
else:
    _LEGACY_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}

    @app.get("/media/{filename:path}")
    def legacy_media(filename: str):
        candidate = (MEDIA_DIR / filename).resolve()
        if (
            candidate.suffix.lower() not in _LEGACY_IMAGE_EXTENSIONS
            or not candidate.is_relative_to(MEDIA_DIR.resolve())
            or not candidate.is_file()
        ):
            raise HTTPException(status_code=410, detail="Legacy media unavailable")
        return FileResponse(
            candidate,
            headers={"Cache-Control": "public, max-age=31536000, immutable"},
        )
