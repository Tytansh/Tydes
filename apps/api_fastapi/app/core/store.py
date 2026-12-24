from __future__ import annotations

from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import hmac
import json
import logging
import math
import os
from pathlib import Path
import secrets
from threading import RLock

from datetime import date, datetime, timedelta, timezone
from typing import Literal

from pydantic import ValidationError

from app.core.email_sender import send_password_reset_email, send_verification_email
from app.core import alert_policy
from app.core.alert_current_hour import current_alert_hour
from app.core.alert_snapshots import AlertForecastSnapshots, AlertProviderBudgetExhausted
from app.core.feed_pagination import (
    FEED_PAGE_MAX_SIZE, FeedEntry, FeedPage, FeedWindow, ProfileFeedPage, decode_feed_cursor,
    feed_datetime, feed_position, finish_feed_page,
)
from app.core.event_pagination import EventPage, decode_event_cursor, event_scope, finish_event_page
from app.core.models import (
    AdCard,
    Alert,
    BasicSpotForecast,
    BillingPlan,
    ChatAttachment,
    Dashboard,
    DetailedSpotForecast,
    EventAttendee,
    EventChatMessage,
    ForecastEntry,
    FriendProfile,
    NextSwellRecommendation,
    Session,
    SocialComment,
    SocialEngagementState,
    SocialNotification,
    SocialPost,
    SocialReport,
    SocialRepost,
    Spot,
    SurfWindowForecast,
    TideForecast,
    Trip,
    User,
    build_estimated_forecasts,
    build_seed,
    is_demo_social_user_id,
)
from app.core.postgres_auth import PostgresAuthRepository
from app.core.postgres_planning import PostgresPlanningRepository
from app.core.postgres_social import PostgresSocialRepository
from app.core.runtime import (
    is_legacy_backend_media_url,
    public_media_url,
    state_file_path,
    uses_local_media_storage,
)
from app.integrations.tide_providers.tidecheck import TideCheckProvider
from app.integrations.weather_providers.open_meteo import FREE_FORECAST_MAX_AGE, FRESH_FORECAST_MAX_AGE, OpenMeteoMarineProvider, PREVIEW_FORECAST_MAX_AGE, spot_local_date

ForecastFreshness = Literal["fresh", "preview"]

logger = logging.getLogger(__name__)

_PASSWORD_HASH_ALGORITHM = "pbkdf2_sha256"
_PASSWORD_HASH_ITERATIONS = 260_000
FREE_LIVE_SPOT_CHANGE_COOLDOWN = timedelta(hours=24)
NEXT_SWELL_CACHE_MAX_AGE = timedelta(hours=6)
NEXT_SWELL_RETRY_MAX_AGE = timedelta(minutes=30)

_NEXT_SWELL_SPOT_IDS = (
    # Southeast Asia and Taiwan.
    "spot_uluwatu_peak",
    "spot_desert_point",
    "spot_siargao",
    "spot_jinzun_harbor",
    "spot_main_point",
    # Australia's strongest, most travel-relevant surf regions.
    "spot_snapper",
    "spot_lennox",
    "spot_bells",
    "spot_surfers_point",
)


def _friendly_duration(duration: timedelta) -> str:
    total_minutes = max(1, int(duration.total_seconds() // 60))
    hours, minutes = divmod(total_minutes, 60)
    if hours <= 0:
        return f"{minutes}m"
    if minutes <= 0:
        return f"{hours}h"
    return f"{hours}h {minutes}m"


def _next_swell_score(
    spot: Spot,
    forecast: ForecastEntry,
    now: datetime,
) -> float | None:
    wave_height = forecast.wave_height_m or forecast.swell_wave_height_m or 0.0
    swell_height = forecast.swell_wave_height_m or wave_height
    period = forecast.period_s or 0
    wind = forecast.wind_kts if forecast.wind_kts is not None else 99.0

    if (
        forecast.confidence != "live"
        or forecast.quality not in {"good", "epic"}
        or wave_height < 1.2
        or swell_height < 0.9
        or period < 10
        or wind > 22
    ):
        return None

    quality_score = 3.0 if forecast.quality == "epic" else 2.0
    wave_score = min(wave_height, 3.5) * 0.8
    swell_score = min(swell_height, 3.0) * 0.7
    period_score = min(max(period - 8, 0), 10) * 0.28
    wind_score = max(0.0, 18 - wind) * 0.08
    season_score = 0.4 if now.strftime("%b") in spot.best_months else 0.0
    oversized_penalty = max(0.0, wave_height - 4.0) * 0.8
    return round(
        quality_score
        + wave_score
        + swell_score
        + period_score
        + wind_score
        + season_score
        - oversized_penalty,
        3,
    )


class DemoStore:
    @property
    def user(self) -> User:
        request_user = self._request_user.get()
        return request_user if request_user is not None else self._default_user

    @user.setter
    def user(self, value: User) -> None:
        if hasattr(self, "_request_user") and self._request_user.get() is not None:
            self._request_user.set(value)
            return
        self._default_user = value

    @contextmanager
    def request_user_context(self, user: User | None) -> Iterator[User]:
        bound_user = (
            user
            if user is not None
            else self._default_user.model_copy(deep=True)
        )
        token = self._request_user.set(bound_user)
        try:
            yield bound_user
        finally:
            self._request_user.reset(token)

    def __init__(self) -> None:
        seed = build_seed()
        self._request_user: ContextVar[User | None] = ContextVar(
            f"tydes_request_user_{id(self)}",
            default=None,
        )
        self._default_user: User = seed["user"]  # type: ignore[assignment]
        self._state_lock = RLock()
        self.spots: list[Spot] = list(seed["spots"])  # type: ignore[arg-type]
        self.forecasts: list[ForecastEntry] = list(seed["forecasts"])  # type: ignore[arg-type]
        self.trips: list[Trip] = list(seed["trips"])  # type: ignore[arg-type]
        self.alerts: list[Alert] = list(seed["alerts"])  # type: ignore[arg-type]
        self.plans: list[BillingPlan] = list(seed["plans"])  # type: ignore[arg-type]
        self.ads: list[AdCard] = list(seed["ads"])  # type: ignore[arg-type]
        self.friends: list[FriendProfile] = list(seed["friends"])  # type: ignore[arg-type]
        self.posts: list[SocialPost] = list(seed["posts"])  # type: ignore[arg-type]
        self.comments: list[SocialComment] = list(seed["comments"])  # type: ignore[arg-type]
        self.social_notifications: list[SocialNotification] = []
        self.liked_post_ids: set[str] = set()
        self.reposts: list[SocialRepost] = []
        self.liked_comment_ids: set[str] = set()
        self.rsvp_post_ids: set[str] = set()
        self.rsvp_user_ids_by_post: dict[str, set[str]] = {}
        self.event_chat_messages: list[EventChatMessage] = []
        self.event_chat_preferences: dict[str, dict[str, dict[str, bool]]] = {}
        self.event_chat_reads: dict[str, dict[str, tuple[datetime, str]]] = {}
        self.followed_user_ids: set[str] = set()
        self.follower_user_ids: set[str] = set()
        self.blocked_user_ids: set[str] = set()
        self.social_reports: list[SocialReport] = []
        self.weather_provider = OpenMeteoMarineProvider()
        self.tide_provider = TideCheckProvider()
        self._next_swell_cache: tuple[
            datetime,
            NextSwellRecommendation,
        ] | None = None
        self.waitlist_emails: list[str] = []
        self.verified_emails: set[str] = set()
        self.email_verification_codes: dict[str, str] = {}
        self.password_reset_codes: dict[str, str] = {}
        self.auth_accounts: dict[str, dict[str, object]] = {}
        self.billing_webhook_receipts: dict[str, str] = {}
        self.session_tokens: dict[str, str] = {}
        self.state_file = state_file_path()
        self.postgres_auth: PostgresAuthRepository | None = None
        self.postgres_planning: PostgresPlanningRepository | None = None
        self.postgres_social: PostgresSocialRepository | None = None
        self._load_state()
        self.postgres_auth = PostgresAuthRepository.from_env()
        if self.postgres_auth is not None:
            self.postgres_auth.bootstrap_from_state(
                auth_accounts=self.auth_accounts,
                session_tokens=self.session_tokens,
                verified_emails=self.verified_emails,
                email_verification_codes=self.email_verification_codes,
                password_reset_codes=self.password_reset_codes,
            )
            self._sync_auth_from_postgres()
        self.postgres_planning = PostgresPlanningRepository.from_env()
        if self.postgres_planning is not None:
            self.postgres_planning.bootstrap_from_state(
                trips=self.trips,
                alerts=self.alerts,
            )
        self.postgres_social = PostgresSocialRepository.from_env()
        if self.postgres_social is not None:
            self.postgres_social.bootstrap_from_state(
                posts=self.posts,
                comments=self.comments,
                engagement_state=self._local_social_engagement_state(),
                user_id=self.user.id,
            )
            self.postgres_social.delete_demo_social_content()
            self._sync_social_from_postgres()

    def login(
        self,
        email: str,
        locale: str = "en",
        password: str | None = None,
    ) -> Session:
        normalized_email = email.strip().lower()
        account = self._get_auth_account(normalized_email)
        if account is not None:
            password_hash = str(account.get("password_hash", ""))
            if password is None or not _verify_password(password, password_hash):
                raise ValueError("Invalid email or password.")
            user_payload = account.get("user")
            if not isinstance(user_payload, dict):
                raise ValueError("Account profile is unavailable.")
            self.user = User.model_validate(user_payload)
            if self.user.banned:
                raise ValueError("This account has been suspended.")
            access_changed = self._apply_email_access_overrides(normalized_email)
            self.user.locale = locale
            self._save_current_account_user(fields={"locale"})
            if self.user.banned:
                raise ValueError("This account has been suspended.")
            token = self._create_session_token(
                normalized_email, expected_user_id=self.user.id, expected_password_hash=password_hash,
            )
            self._save_state()
            if access_changed:
                self.reconcile_alert_policy(self.user)
            return Session(access_token=token, user=self.user)

        # Neither a special email domain, a premium override, nor an omitted
        # password is proof of identity. Unknown accounts must explicitly sign up.
        raise ValueError("Invalid email or password.")

    def signup(self, email: str, password: str, locale: str = "en") -> dict[str, object]:
        normalized_email = email.strip().lower()
        if self._get_auth_account(normalized_email) is not None:
            raise ValueError("An account already exists for that email. Sign in instead, or use Forgot password to regain access.")

        user = User(
            id=f"usr_{secrets.token_urlsafe(8).replace('-', '').replace('_', '')}",
            email=normalized_email, locale=locale, display_name="", handle="",
            bio="", surf_skill="", home_region="", email_verified=False,
            premium=self._email_has_premium_override(normalized_email),
            ads_enabled=not self._email_has_premium_override(normalized_email),
        )
        account = {
            "password_hash": _hash_password(password),
            "user": user.model_dump(mode="json"),
        }
        # The insert is the authority. A losing concurrent request must stop
        # before it sends mail, writes proofs, saves a profile or issues a token.
        self._create_auth_account(normalized_email, account)
        try:
            verification_code = _generate_verification_code()
            email_result = send_verification_email(normalized_email, verification_code)
            if not email_result.configured or not email_result.sent:
                raise RuntimeError("Could not send verification email right now.")
            from app.core.current_email_verification import make_current_email_proof
            self._set_email_verification_code(
                normalized_email,
                make_current_email_proof(user.id, normalized_email, verification_code),
            )
            self.user = user
            self.capture_email(normalized_email)
            token = self._create_session_token(normalized_email, expected_user_id=self.user.id)
            self._save_state()
        except Exception:
            self._discard_unverified_signup(normalized_email, user.id)
            raise
        return {
            "session": Session(access_token=token, user=self.user),
            "verification_required": True,
            "verification_sent_to": normalized_email,
            "verification_hint": None,
        }

    def verify_email(self, email: str, code: str) -> User:
        normalized_email = email.strip().lower()
        account = self._get_auth_account(normalized_email)
        if account is None or not isinstance(account.get("user"), dict):
            raise ValueError("Invalid or expired verification code. Request a new code.")
        # The legacy email+code endpoint uses the same expiring, identity-bound
        # proof as signed-in confirmation. Old raw/demo codes require a resend.
        user = User.model_validate(account["user"])
        from app.core.current_email_verification import matches_current_email_proof
        if not matches_current_email_proof(
            self._get_email_verification_code(normalized_email), user.id, normalized_email, code,
        ):
            # Unlike signed-in confirmation, this public endpoint must not be
            # idempotent with an arbitrary code or disclose a verified profile.
            raise ValueError("Invalid or expired verification code. Request a new code.")
        updated = self.confirm_current_email_verification(user, code)
        self.user = updated
        return updated

    def _current_verification_account(self, authenticated_user: User) -> User:
        email = authenticated_user.email.strip().lower()
        account = self._get_auth_account(email)
        payload = account.get("user") if account is not None else None
        if not isinstance(payload, dict):
            raise ValueError("Your account is unavailable. Sign in again.")
        current = User.model_validate(payload)
        if current.id != authenticated_user.id or current.email.strip().lower() != email or current.banned:
            raise ValueError("Your account is unavailable. Sign in again.")
        return current

    def request_current_email_verification(self, authenticated_user: User) -> dict[str, object]:
        from app.core.current_email_verification import make_current_email_proof
        current = self._current_verification_account(authenticated_user)
        email = current.email.strip().lower()
        if current.email_verified:
            return {"sent": False, "already_verified": True, "verification_sent_to": email}
        code = _generate_verification_code()
        delivery = send_verification_email(email, code)
        # This authenticated flow has no demo hint or bypass. Missing delivery
        # configuration is a hard failure, not a successful verification email.
        if not delivery.configured or not delivery.sent:
            raise RuntimeError("Could not send verification email right now. Please try again later.")
        proof = make_current_email_proof(current.id, email, code)
        with self._state_lock:
            self._current_verification_account(authenticated_user)
            previous = self.email_verification_codes.get(email)
            try:
                self._set_email_verification_code(email, proof)
                if self.postgres_auth is None:
                    self._save_state()
            except Exception:
                if previous is None:
                    self.email_verification_codes.pop(email, None)
                else:
                    self.email_verification_codes[email] = previous
                raise
        return {"sent": True, "verification_sent_to": email}

    def confirm_current_email_verification(self, authenticated_user: User, code: str) -> User:
        from copy import deepcopy
        from app.core.current_email_verification import matches_current_email_proof
        current = self._current_verification_account(authenticated_user)
        email = current.email.strip().lower()
        if current.email_verified:
            return current
        if self.postgres_auth is not None:
            updated = self.postgres_auth.verify_current_account_email(current.id, email, code)
            account = self.auth_accounts.get(email)
            if account is not None:
                account["user"] = updated.model_dump(mode="json")
            self.verified_emails.add(email)
            self.email_verification_codes.pop(email, None)
            return updated
        with self._state_lock:
            current = self._current_verification_account(authenticated_user)
            if current.email_verified:
                return current
            stored = self._get_email_verification_code(email)
            if not matches_current_email_proof(stored, current.id, email, code):
                raise ValueError("Invalid or expired verification code. Request a new code.")
            account_before = deepcopy(self.auth_accounts[email])
            verified_before = set(self.verified_emails)
            updated = current.model_copy(update={"email_verified": True})
            try:
                self.auth_accounts[email]["user"] = updated.model_dump(mode="json")
                self.verified_emails.add(email)
                self.email_verification_codes.pop(email, None)
                # Write the same authenticated identity, never a caller-supplied
                # email or a temporary sign-in/account replacement.
                with self.request_user_context(updated):
                    self._save_state()
            except Exception:
                self.auth_accounts[email] = account_before
                self.verified_emails = verified_before
                self.email_verification_codes[email] = stored
                raise
            return updated

    def login_google(self, identity, locale: str = "en", *, allow_signup: bool = True) -> dict[str, object]:
        """Resolve Google's stable subject without replacing existing account data."""
        email = identity.email
        new_user = User(
            id=f"usr_{secrets.token_urlsafe(8).replace('-', '').replace('_', '')}",
            email=email, display_name="", handle="", bio="", surf_skill="",
            home_region="", locale=locale, email_verified=identity.authoritative_email,
            premium=self._email_has_premium_override(email),
            ads_enabled=not self._email_has_premium_override(email),
        )
        with self._state_lock:
            if self.postgres_auth is not None:
                account = self.postgres_auth.resolve_google_account(
                    identity.subject, email, identity.authoritative_email, new_user,
                    allow_signup=allow_signup,
                )
            else:
                account = next((item for item in self.auth_accounts.values()
                                if item.get("google_subject") == identity.subject), None)
                if account is None:
                    account = self._get_auth_account(email)
                    if account is not None:
                        user = User.model_validate(account["user"])
                        if user.banned:
                            raise ValueError("This account has been suspended.")
                        if account.get("google_subject") not in {None, identity.subject}:
                            raise ValueError("This TYDES account is already connected to a different Google account.")
                        if not identity.authoritative_email or not (user.email_verified or self._is_verified_email(email)):
                            raise ValueError("For security, sign in with email and password and verify your existing TYDES email before connecting Google.")
                    else:
                        if not allow_signup:
                            raise ValueError("No TYDES account exists for this Google email. Choose Sign up to create one, or use your existing account's Google email.")
                        account = {"password_hash": "!google-only", "user": new_user.model_dump(mode="json")}
                    account["google_subject"] = identity.subject
            user = User.model_validate(account["user"])
            if user.banned:
                raise ValueError("This account has been suspended.")
            # A changed Google email must not silently change the TYDES account
            # or its billing identity: the existing subject binding wins.
            email = str(user.email).lower()
            self.auth_accounts[email] = account
            self.user = user
            access_changed = self._apply_email_access_overrides(email)
            self.user.locale = locale
            verification_code = None
            email_result = None
            if not user.email_verified:
                from app.core.rate_limit import RateLimitRule, api_rate_limiter
                api_rate_limiter.enforce(RateLimitRule(
                    scope="auth:google-verification:account", key=email, limit=3, window_seconds=3600,
                ))
                verification_code = _generate_verification_code()
                email_result = send_verification_email(email, verification_code)
                if not email_result.configured or not email_result.sent:
                    raise RuntimeError("Could not send verification email right now. Please try again.")
                from app.core.current_email_verification import make_current_email_proof
                self._set_email_verification_code(
                    email, make_current_email_proof(user.id, email, verification_code),
                )
            else:
                self._set_verified_email(email)
            self._save_current_account_user(fields={"locale"})
            if self.user.banned:
                raise ValueError("This account has been suspended.")
            token = self._create_session_token(email, expected_user_id=self.user.id)
            self._save_state()
            if access_changed:
                self.reconcile_alert_policy(self.user)
            return {
                "session": Session(access_token=token, user=self.user),
                "verification_required": not self.user.email_verified,
                "verification_sent_to": email if verification_code else None,
                "verification_hint": None,
            }

    def logout(self) -> User:
        previous_email = self.user.email.strip().lower()
        if self.postgres_auth is not None:
            self.postgres_auth.delete_sessions_for_email(previous_email)
            self.session_tokens = {
                token_hash: email
                for token_hash, email in self.session_tokens.items()
                if email != previous_email
            }
        self.user.email = "demo@surftravel.app"
        self.user.display_name = "Tytan"
        self.user.handle = "ty"
        self.user.bio = "Looking for clean waves, easy travel days, and people to paddle out with."
        self.user.surf_skill = "intermediate"
        self.user.avatar_url = None
        self.user.locale = "en"
        self.user.premium = False
        self.user.admin_premium = False
        self.user.banned = False
        self.user.email_verified = True
        self.user.ads_enabled = True
        self.user.free_live_spot_id = None
        self.user.free_live_spot_changed_at = None
        self._save_state()
        return self.user

    def delete_current_account(self) -> User:
        normalized_email = self.user.email.strip().lower()
        user_id = self.user.id
        # Remove private conversation bodies before deleting account identity.
        # A storage failure aborts deletion rather than leaving orphaned DMs.
        from app.core.direct_messages import delete_direct_messages_for_user
        delete_direct_messages_for_user(user_id)
        from app.core.community import community_service_for
        community_service_for(self).repository.delete_user(user_id)
        if self.postgres_social is not None:
            self.postgres_social.delete_user_social(user_id)
        if self.postgres_planning is not None:
            self.postgres_planning.delete_user_data(user_id)
        self._delete_auth_account(normalized_email)
        self._delete_verified_email(normalized_email)
        self._delete_email_verification_code(normalized_email)
        self._delete_password_reset_code(normalized_email)
        self.session_tokens = {
            token_hash: email
            for token_hash, email in self.session_tokens.items()
            if email != normalized_email
        }
        self.event_chat_preferences.pop(user_id, None)
        self.event_chat_reads.pop(user_id, None)
        return self.logout()

    def request_password_reset(self, email: str) -> dict[str, object]:
        normalized_email = email.strip().lower()
        account = self._get_auth_account(normalized_email)
        if account is None:
            raise ValueError("No account found for that email.")

        reset_code = _generate_verification_code()
        email_result = send_password_reset_email(normalized_email, reset_code)
        if not email_result.configured or not email_result.sent:
            raise RuntimeError("Could not send password reset email right now.")
        self._set_password_reset_code(normalized_email, reset_code)
        self._save_state()
        return {
            "reset_sent_to": normalized_email,
            "reset_hint": None,
        }

    def reset_password(self, email: str, code: str, new_password: str) -> Session:
        normalized_email = email.strip().lower()
        password_hash = _hash_password(new_password)
        token = secrets.token_urlsafe(32)
        token_hash = _hash_token(token)
        if self.postgres_auth is not None:
            self.user = self.postgres_auth.reset_password_and_replace_sessions(
                normalized_email, code, password_hash, token_hash,
            )
            self.password_reset_codes.pop(normalized_email, None)
            account = self.auth_accounts.get(normalized_email)
            if account is not None:
                account["password_hash"] = password_hash
                account["user"] = self.user.model_dump(mode="json")
            self.session_tokens = {key: value for key, value in self.session_tokens.items()
                                   if value != normalized_email}
            self.session_tokens[token_hash] = normalized_email
        else:
            # Consume the proof and revoke old tokens under the same local
            # lock; concurrent confirmations cannot both use the same proof.
            from copy import deepcopy
            with self._state_lock:
                account = self.auth_accounts.get(normalized_email)
                expected_code = self.password_reset_codes.get(normalized_email)
                if account is None or expected_code is None or not secrets.compare_digest(code.strip().encode(), expected_code.encode()):
                    raise ValueError("Invalid or expired password reset code.")
                self.user = User.model_validate(account["user"])
                if self.user.banned:
                    raise ValueError("This account has been suspended.")
                previous_account = deepcopy(account)
                previous_sessions = dict(self.session_tokens)
                try:
                    self.password_reset_codes.pop(normalized_email)
                    account["password_hash"] = password_hash
                    self.session_tokens = {key: value for key, value in self.session_tokens.items()
                                           if value != normalized_email}
                    self.session_tokens[token_hash] = normalized_email
                    self._save_state()
                except Exception:
                    self.auth_accounts[normalized_email] = previous_account
                    self.session_tokens = previous_sessions
                    self.password_reset_codes[normalized_email] = expected_code
                    raise
        access_changed = self._apply_email_access_overrides(normalized_email)
        self._save_state()
        if access_changed:
            self.reconcile_alert_policy(self.user)
        return Session(access_token=token, user=self.user)

    def update_profile(
        self,
        *,
        display_name: str,
        handle: str,
        bio: str,
        surf_skill: str,
        home_region: str,
        avatar_url: str | None,
        cover_url: str | None,
    ) -> User:
        self.user.display_name = display_name
        self.user.handle = handle
        self.user.bio = bio
        self.user.surf_skill = surf_skill
        self.user.home_region = home_region
        self.user.avatar_url = avatar_url
        self.user.cover_url = cover_url
        self._save_current_account_user(fields={
            "display_name", "handle", "bio", "surf_skill", "home_region", "avatar_url", "cover_url",
        })
        for post in self.posts:
            if post.user_id == self.user.id:
                post.author_name = display_name
                post.author_handle = handle
                post.author_avatar_url = avatar_url
                post.author_premium = self.user.premium
        for comment in self.comments:
            if comment.user_id == self.user.id:
                comment.author_name = display_name
                comment.author_handle = handle
                comment.author_avatar_url = avatar_url
                comment.author_premium = self.user.premium
        if self.postgres_social is not None:
            self.postgres_social.update_author_snapshots(self.user)
            self._sync_social_from_postgres()
        self._save_state()
        return self.user

    def handle_exists(self, handle: str) -> bool:
        normalized = handle.strip().lower().lstrip("@")
        if not normalized:
            return False
        if self.postgres_auth is not None:
            return self.postgres_auth.handle_exists(normalized, self.user.id)
        account_handles = {
            str((account.get("user") or {}).get("handle", ""))
            .strip()
            .lower()
            .lstrip("@")
            for account in self.auth_accounts.values()
            if isinstance(account.get("user"), dict)
            and (account.get("user") or {}).get("id") != self.user.id
        }
        return normalized in account_handles

    def _handle_from_name(self, name: str) -> str:
        return "".join(character for character in name.lower() if character.isalnum())

    def _display_name_from_email(self, email: str) -> str:
        local_part = email.split("@", 1)[0].split("+", 1)[0]
        words = [
            word
            for word in local_part.replace(".", " ").replace("_", " ").split()
            if word
        ]
        if not words:
            return "TYDES Surfer"
        return " ".join(word.capitalize() for word in words)

    def _email_has_premium_override(self, email: str) -> bool:
        normalized_email = email.strip().lower()
        configured_emails = {
            item.strip().lower()
            for item in os.getenv("TYDES_PREMIUM_EMAILS", "").split(",")
            if item.strip()
        }
        return normalized_email in configured_emails

    def _apply_email_access_overrides(self, email: str) -> bool:
        subscription_active = self.user.subscription_active
        expires_at = self.user.subscription_expires_at
        if subscription_active is not None:
            if expires_at is not None and expires_at <= datetime.now(timezone.utc):
                subscription_active = False
            paid_access = subscription_active
        else:
            paid_access = self.user.premium
        premium_active = (
            paid_access
            or self.user.admin_premium
            or self._email_has_premium_override(email)
        )
        ads_enabled = not premium_active
        changed = (
            self.user.premium != premium_active
            or self.user.ads_enabled != ads_enabled
        )
        self.user.premium = premium_active
        self.user.ads_enabled = ads_enabled
        if changed and self.postgres_auth is not None:
            refreshed = self.postgres_auth.refresh_access_fields(
                self.user.id, email_override=self._email_has_premium_override(email),
            )
            if refreshed is not None:
                self._cache_current_auth_user(refreshed)
                self.user = refreshed
        elif changed:
            def refresh(user: User) -> None:
                paid = user.subscription_active
                if paid is None:
                    paid = user.premium
                elif user.subscription_expires_at is not None and user.subscription_expires_at <= datetime.now(timezone.utc):
                    paid = False
                user.premium = bool(paid or user.admin_premium or self._email_has_premium_override(user.email))
                user.ads_enabled = not user.premium
            self._mutate_account_user(self.user.id, refresh)
        return changed

    def _create_session_token(
        self, email: str, *, expected_user_id: str | None = None, expected_password_hash: str | None = None,
    ) -> str:
        token = secrets.token_urlsafe(32)
        token_hash = _hash_token(token)
        normalized_email = email.strip().lower()
        if self.postgres_auth is not None:
            if not self.postgres_auth.create_session_hash(
                token_hash, normalized_email, expected_user_id=expected_user_id,
                expected_password_hash=expected_password_hash,
            ):
                raise ValueError("Account is no longer available. Sign in again.")
        with self._state_lock:
            if self.postgres_auth is None and expected_user_id is not None:
                account = self.auth_accounts.get(normalized_email)
                payload = account.get("user", {}) if account is not None else {}
                if payload.get("id") != expected_user_id or payload.get("banned"):
                    raise ValueError("Account is no longer available. Sign in again.")
                if expected_password_hash is not None and not secrets.compare_digest(
                    str(account.get("password_hash", "")), expected_password_hash,
                ):
                    raise ValueError("Account is no longer available. Sign in again.")
            self.session_tokens[token_hash] = normalized_email
        return token

    def resolve_session_user(self, token: str) -> User | None:
        token_hash = _hash_token(token)
        if self.postgres_auth is not None:
            session_account = self.postgres_auth.get_session_account(token_hash)
            if session_account is None:
                return None
            email, account = session_account
            # Keep the local mirror current, but authorize only from the fresh
            # joined result, never from this process's cached account snapshot.
            with self._state_lock:
                self.auth_accounts[email.strip().lower()] = account
        else:
            email = self.session_tokens.get(token_hash)
            if email is None:
                return None
            account = self._get_auth_account(email)
        if account is None:
            return None
        user_payload = account.get("user")
        if not isinstance(user_payload, dict):
            return None
        resolved_user = User.model_validate(user_payload)
        if resolved_user.banned:
            return None
        if not resolved_user.email_verified:
            # Preserve a valid identity for verification/recovery without doing
            # paid-access refreshes or writes for requests the API will reject.
            return resolved_user
        with self.request_user_context(resolved_user):
            access_changed = self._apply_email_access_overrides(email)
            if access_changed:
                if self.postgres_social is not None:
                    self.postgres_social.update_author_snapshots(self.user)
                    self._sync_social_from_postgres()
                self._save_state()
                self.reconcile_alert_policy(self.user)
            return self.user.model_copy(deep=True)

    def use_session_token(self, token: str) -> bool:
        resolved_user = self.resolve_session_user(token)
        if resolved_user is None:
            return False
        self.user = resolved_user
        return True

    def _save_current_account_user(self, *, fields: set[str] | None = None) -> None:
        normalized_email = self.user.email.strip().lower()
        self._save_auth_account_user(normalized_email, self.user, fields=fields)

    def _sync_auth_from_postgres(self) -> None:
        if self.postgres_auth is None:
            return
        snapshot = self.postgres_auth.snapshot()
        self.auth_accounts = snapshot.auth_accounts
        self.session_tokens = snapshot.session_tokens
        self.verified_emails = snapshot.verified_emails
        self.email_verification_codes = snapshot.email_verification_codes
        self.password_reset_codes = snapshot.password_reset_codes

    def _get_auth_account(self, email: str) -> dict[str, object] | None:
        normalized_email = email.strip().lower()
        if self.postgres_auth is not None:
            account = self.postgres_auth.get_account(normalized_email)
            if account is not None:
                self.auth_accounts[normalized_email] = account
            return account
        return self.auth_accounts.get(normalized_email)

    def _create_auth_account(
        self,
        email: str,
        account: dict[str, object],
    ) -> None:
        normalized_email = email.strip().lower()
        if self.postgres_auth is not None:
            user_payload = account.get("user")
            if not isinstance(user_payload, dict):
                raise ValueError("Account profile is unavailable.")
            created = self.postgres_auth.create_account(
                normalized_email,
                str(account.get("password_hash", "")),
                user_payload,
            )
            if not created:
                raise ValueError("An account already exists for that email. Sign in instead, or use Forgot password to regain access.")
            self.auth_accounts[normalized_email] = account
        else:
            with self._state_lock:
                if normalized_email in self.auth_accounts:
                    raise ValueError("An account already exists for that email. Sign in instead, or use Forgot password to regain access.")
                self.auth_accounts[normalized_email] = account

    def _discard_unverified_signup(self, email: str, user_id: str) -> None:
        if self.postgres_auth is not None:
            removed = self.postgres_auth.discard_unverified_signup(email, user_id)
            if not removed:
                return
        with self._state_lock:
            account = self.auth_accounts.get(email)
            payload = account.get("user", {}) if account is not None else {}
            if payload.get("id") != user_id or payload.get("email_verified"):
                return
            self.auth_accounts.pop(email, None)
            self.email_verification_codes.pop(email, None)
            self.password_reset_codes.pop(email, None)
            self.session_tokens = {key: value for key, value in self.session_tokens.items() if value != email}

    def _cache_current_auth_user(self, user: User) -> None:
        account = self.auth_accounts.get(user.email.strip().lower())
        if account is not None:
            account["user"] = user.model_dump(mode="json")

    def _save_auth_account_user(
        self, email: str, user: User, *, fields: set[str] | None = None, protected: bool = False,
    ) -> None:
        normalized_email = email.strip().lower()
        selected = PostgresAuthRepository.PROFILE_FIELDS if fields is None else frozenset(fields)
        if self.postgres_auth is not None:
            if protected:
                raise ValueError("Protected PostgreSQL fields require their owning operation.")
            updated = self.postgres_auth.save_account_user(normalized_email, user.model_dump(mode="json"), fields=selected)
            if updated is None:
                raise ValueError("Account is no longer available. Sign in again.")
            self._cache_current_auth_user(updated)
            if self.user.id == updated.id:
                self.user = updated
            return
        if not protected and not selected <= PostgresAuthRepository.PROFILE_FIELDS:
            raise ValueError("Protected account fields require their owning operation.")
        with self._state_lock:
            account = self.auth_accounts.get(normalized_email)
            payload = account.get("user") if account is not None else None
            if not isinstance(payload, dict) or payload.get("id") != user.id:
                return
            current = dict(payload)
            values = user.model_dump(mode="json")
            current.update({field: values[field] for field in selected if field in values})
            account["user"] = current
            if self.user.id == user.id:
                self.user = User.model_validate(current)

    def _update_auth_password(self, email: str, password_hash: str) -> None:
        normalized_email = email.strip().lower()
        account = self.auth_accounts.get(normalized_email)
        if account is not None:
            account["password_hash"] = password_hash
        if self.postgres_auth is not None:
            self.postgres_auth.update_password(normalized_email, password_hash)

    def _delete_auth_account(self, email: str) -> None:
        normalized_email = email.strip().lower()
        self.auth_accounts.pop(normalized_email, None)
        if self.postgres_auth is not None:
            self.postgres_auth.delete_account(normalized_email)

    def _set_verified_email(self, email: str) -> None:
        normalized_email = email.strip().lower()
        self.verified_emails.add(normalized_email)
        if self.postgres_auth is not None:
            self.postgres_auth.set_verified_email(normalized_email)

    def _delete_verified_email(self, email: str) -> None:
        normalized_email = email.strip().lower()
        self.verified_emails.discard(normalized_email)
        if self.postgres_auth is not None:
            self.postgres_auth.delete_verified_email(normalized_email)

    def _is_verified_email(self, email: str) -> bool:
        normalized_email = email.strip().lower()
        if self.postgres_auth is not None:
            return self.postgres_auth.is_verified_email(normalized_email)
        return normalized_email in self.verified_emails

    def _set_email_verification_code(self, email: str, code: str) -> None:
        normalized_email = email.strip().lower()
        self.email_verification_codes[normalized_email] = code
        if self.postgres_auth is not None:
            self.postgres_auth.set_email_verification_code(normalized_email, code)

    def _get_email_verification_code(self, email: str) -> str | None:
        normalized_email = email.strip().lower()
        if self.postgres_auth is not None:
            return self.postgres_auth.get_email_verification_code(normalized_email)
        return self.email_verification_codes.get(normalized_email)

    def _delete_email_verification_code(self, email: str) -> None:
        normalized_email = email.strip().lower()
        self.email_verification_codes.pop(normalized_email, None)
        if self.postgres_auth is not None:
            self.postgres_auth.delete_email_verification_code(normalized_email)

    def _set_password_reset_code(self, email: str, code: str) -> None:
        normalized_email = email.strip().lower()
        self.password_reset_codes[normalized_email] = code
        if self.postgres_auth is not None:
            self.postgres_auth.set_password_reset_code(normalized_email, code)

    def _get_password_reset_code(self, email: str) -> str | None:
        normalized_email = email.strip().lower()
        if self.postgres_auth is not None:
            return self.postgres_auth.get_password_reset_code(normalized_email)
        return self.password_reset_codes.get(normalized_email)

    def _delete_password_reset_code(self, email: str) -> None:
        normalized_email = email.strip().lower()
        self.password_reset_codes.pop(normalized_email, None)
        if self.postgres_auth is not None:
            self.postgres_auth.delete_password_reset_code(normalized_email)

    def get_dashboard(self) -> Dashboard:
        featured = self._featured_spot()
        forecast = list(self.list_forecasts(featured.id))[0]
        trip = next(iter(self.list_trips(self.user.id)), None)
        alerts_enabled = sum(
            1 for item in self.list_alerts(self.user.id) if item.enabled
        )
        return Dashboard(
            featured_spot=featured,
            top_forecast=forecast,
            upcoming_trip=trip,
            alerts_enabled=alerts_enabled,
        )

    def list_spots(self, region: str | None = None) -> Iterable[Spot]:
        if region is None:
            return self.spots
        return [spot for spot in self.spots if spot.region.lower() == region.lower()]

    def get_spot(self, spot_id: str) -> Spot | None:
        return next((spot for spot in self.spots if spot.id == spot_id), None)

    def list_forecasts(
        self,
        spot_id: str | None = None,
        freshness: ForecastFreshness = "fresh",
    ) -> Iterable[ForecastEntry]:
        if spot_id is None:
            live_spot_id = None if self.user.premium else self.user.free_live_spot_id
            return [
                forecast
                for spot in self.spots
                for forecast in (
                    self._list_forecasts_for_spot(spot, freshness=freshness)
                    if spot.id == live_spot_id
                    else build_estimated_forecasts(spot, spot_local_date(spot))
                )
            ]
        spot = self.get_spot(spot_id)
        if spot is None:
            return []
        return self._list_forecasts_for_spot(spot, freshness=freshness)

    def _list_forecasts_for_spot(
        self,
        spot: Spot,
        freshness: ForecastFreshness = "fresh",
    ) -> list[ForecastEntry]:
        can_access_live = self._can_access_live_forecast(spot.id)
        try:
            if can_access_live:
                max_cache_age = (
                    PREVIEW_FORECAST_MAX_AGE
                    if freshness == "preview"
                    else FRESH_FORECAST_MAX_AGE
                )
            else:
                max_cache_age = FREE_FORECAST_MAX_AGE
            forecasts = self.weather_provider.fetch_spot_forecast(
                spot,
                max_cache_age=max_cache_age,
            )
            if can_access_live:
                return forecasts
            return [self._locked_free_forecast_estimate(forecast) for forecast in forecasts]
        except Exception as error:
            logger.warning(
                "Live forecast unavailable for %s (%s)",
                spot.id,
                type(error).__name__,
            )
            # Never reuse startup-time forecast dates here. A long-running
            # process can otherwise surface estimates from days or months ago
            # whenever the live provider has a temporary outage.
            return build_estimated_forecasts(spot, spot_local_date(spot))

    def get_detailed_forecast(self, spot_id: str, *, snapshots: AlertForecastSnapshots | None = None) -> DetailedSpotForecast:
        spot = self.get_spot(spot_id)
        if spot is None:
            return DetailedSpotForecast(spot_id=spot_id, available=False, note="Spot not found.")
        if not self._can_access_live_forecast(spot_id):
            return DetailedSpotForecast(
                spot_id=spot_id, available=False,
                note="Premium unlocks detailed hourly forecasts at every spot. You can also choose one live spot on the free plan.",
            )
        try:
            if snapshots is not None:
                return snapshots.forecast(spot_id, lambda: self.weather_provider.fetch_spot_detail(spot))
            return self.weather_provider.fetch_spot_detail(spot)
        except AlertProviderBudgetExhausted:
            raise
        except Exception as error:
            logger.warning("Detailed forecast unavailable for %s (%s)", spot.id, type(error).__name__)
            return DetailedSpotForecast(
                spot_id=spot_id, available=False,
                local_date=spot_local_date(spot),
                note="The forecast model is unavailable right now. No estimated chart has been substituted; please try again shortly.",
            )

    def get_basic_forecast(self, spot_id: str) -> BasicSpotForecast:
        spot = self.get_spot(spot_id)
        local_day = spot_local_date(spot) if spot is not None else datetime.now(timezone.utc).date()
        if spot is not None:
            try:
                result = self.weather_provider.fetch_spot_basic(spot)
                # Revalidate even injected/provider model instances. Nothing
                # from the static legacy daily fallback may reach this API.
                payload = result.model_dump() if isinstance(result, BasicSpotForecast) else result
                forecast = BasicSpotForecast.model_validate(payload)
                if forecast.spot_id != spot_id:
                    raise ValueError("Mismatched basic forecast spot")
                return forecast
            except Exception as error:
                logger.warning("Basic forecast unavailable for %s (%s)", spot_id, type(error).__name__)
        return BasicSpotForecast(
            spot_id=spot_id, available=False, local_date=local_day,
            note="The basic model outlook is unavailable right now. No static spot-profile readings have been substituted.",
        )

    def _locked_free_forecast_estimate(self, forecast: ForecastEntry) -> ForecastEntry:
        wave_height = (
            forecast.wave_height_m
            if forecast.wave_height_m is not None
            else (
                (forecast.wave_height_min_m + forecast.wave_height_max_m) / 2
                if forecast.wave_height_min_m is not None
                and forecast.wave_height_max_m is not None
                else forecast.wave_height_max_m or forecast.wave_height_min_m or 0.0
            )
        )
        wave_min = max(0.0, round(wave_height - 0.1, 1))
        wave_max = round(wave_height + 0.1, 1)
        return forecast.model_copy(
            update={
                "wave_height_m": None,
                "wave_height_min_m": wave_min,
                "wave_height_max_m": wave_max,
                "period_s": None,
                "wind_kts": None,
                "wind_kts_min": None,
                "wind_kts_max": None,
                "swell_wave_height_m": None,
                "wind_wave_height_m": None,
                "sea_surface_temperature_c": None,
                "confidence": "estimated",
                "confidence_note": (
                    "Estimated from cached marine forecast data. "
                    "Premium unlocks fresher live wave, wind, period, tide, and water data."
                ),
            }
        )

    def get_tides(self, spot_id: str, start_day: date | None = None, *, snapshots: AlertForecastSnapshots | None = None) -> TideForecast:
        spot = self.get_spot(spot_id)
        if spot is None:
            return TideForecast(
                spot_id=spot_id,
                available=False,
                note="Spot not found.",
            )
        if not self._can_access_live_data(spot_id):
            locked_note = (
                "Unlock this spot to view live tide data."
                if self.user.free_live_spot_id is None
                else "Premium subscription unlocks live tide data on more spots."
            )
            return TideForecast(
                spot_id=spot_id,
                available=False,
                note=locked_note,
            )
        try:
            if snapshots is not None:
                day = start_day or spot_local_date(spot)
                return snapshots.tides(spot_id, day, lambda: self.tide_provider.fetch_spot_tides(spot, day, days=5))
            return self.tide_provider.fetch_spot_tides(
                spot,
                start_day or spot_local_date(spot),
                days=5,
            )
        except AlertProviderBudgetExhausted:
            raise
        except Exception as error:
            logger.warning("Live tide data unavailable for %s: %s", spot.id, error)
            return TideForecast(
                spot_id=spot_id,
                available=False,
                note="Live tide data is unavailable right now.",
            )

    def get_surf_window(self, spot_id: str) -> SurfWindowForecast:
        spot = self.get_spot(spot_id)
        if spot is None:
            return SurfWindowForecast(
                spot_id=spot_id,
                available=False,
                note="Spot not found.",
            )
        can_access_live = self._can_access_live_forecast(spot_id)
        if not can_access_live:
            return SurfWindowForecast(
                spot_id=spot_id,
                available=False,
                note="Premium unlocks Best Time Today.",
            )
        try:
            window = self.weather_provider.fetch_spot_surf_window(
                spot,
                max_cache_age=FRESH_FORECAST_MAX_AGE
                if can_access_live
                else FREE_FORECAST_MAX_AGE,
            )
            return window
        except Exception as error:
            logger.warning(
                "Best surf window unavailable for %s (%s)",
                spot.id,
                type(error).__name__,
            )
            return SurfWindowForecast(
                spot_id=spot.id,
                available=False,
                note="Best Time Today is unavailable right now.",
            )

    def get_next_swell(self) -> NextSwellRecommendation:
        now = datetime.now(timezone.utc)
        if self._next_swell_cache is not None:
            cached_at, cached = self._next_swell_cache
            max_age = (
                NEXT_SWELL_CACHE_MAX_AGE
                if cached.available
                else NEXT_SWELL_RETRY_MAX_AGE
            )
            if now - cached_at <= max_age:
                return cached

        candidates = [
            spot
            for spot_id in _NEXT_SWELL_SPOT_IDS
            if (spot := self.get_spot(spot_id)) is not None
        ]
        ranked: list[tuple[float, Spot, ForecastEntry]] = []

        def fetch(spot: Spot) -> tuple[Spot, list[ForecastEntry]]:
            return (
                spot,
                self.weather_provider.fetch_spot_forecast(
                    spot,
                    max_cache_age=NEXT_SWELL_CACHE_MAX_AGE,
                ),
            )

        with ThreadPoolExecutor(max_workers=min(5, len(candidates))) as executor:
            futures = {executor.submit(fetch, spot): spot for spot in candidates}
            for future in as_completed(futures):
                spot = futures[future]
                try:
                    _, forecasts = future.result()
                except Exception as error:
                    logger.warning(
                        "Next-swell forecast unavailable for %s (%s)",
                        spot.id,
                        type(error).__name__,
                    )
                    continue
                for forecast in forecasts:
                    score = _next_swell_score(spot, forecast, now)
                    if score is not None:
                        ranked.append((score, spot, forecast))

        if not ranked:
            recommendation = NextSwellRecommendation(
                available=False,
                updated_at=now,
                summary="No travel-worthy swell stands out in the next five days.",
            )
            self._next_swell_cache = (now, recommendation)
            return recommendation

        _, spot, forecast = max(ranked, key=lambda item: item[0])
        wave_height = forecast.wave_height_m or forecast.swell_wave_height_m or 0.0
        swell_height = forecast.swell_wave_height_m or wave_height
        period = forecast.period_s or 0
        wind = forecast.wind_kts or 0.0
        recommendation = NextSwellRecommendation(
            available=True,
            spot_id=spot.id,
            spot_name=spot.name,
            destination=f"{spot.area}, {spot.country}",
            country=spot.country,
            region=spot.region,
            area=spot.area,
            best_day=forecast.day,
            wave_height_m=round(wave_height, 1),
            swell_height_m=round(swell_height, 1),
            period_s=period,
            wind_kts=round(wind, 1),
            quality=forecast.quality,
            source=forecast.source,
            confidence=forecast.confidence,
            updated_at=now,
            summary=(
                f"{spot.name} has the strongest travel signal in the next five days: "
                f"{swell_height:.1f}m swell at {period}s with {wind:.1f}kt wind."
            ),
        )
        self._next_swell_cache = (now, recommendation)
        return recommendation

    def list_trips(self, user_id: str | None = None) -> Iterable[Trip]:
        owner_id = user_id or self.user.id
        if self.postgres_planning is not None:
            return self.postgres_planning.list_trips(owner_id)
        return [trip for trip in self.trips if trip.user_id == owner_id]

    def add_trip(self, trip: Trip) -> Trip:
        if self.postgres_planning is not None:
            self.postgres_planning.save_trip(trip)
            return trip
        self.trips.append(trip)
        self._save_state()
        return trip

    def _alert_owner(self, owner_id: str, fallback: User | None = None) -> User:
        # A request snapshot can predate a billing/admin change. Re-read the
        # explicit owner while holding the planning mutation lock.
        current = self.get_auth_user_by_id(owner_id)
        if self.postgres_auth is not None and current is None:
            raise alert_policy.AlertPolicyError(403, "Alert account is unavailable.")
        current = current or fallback or (self.user if self.user.id == owner_id else None)
        if current is None or current.id != owner_id:
            raise alert_policy.AlertPolicyError(403, "Alert account is unavailable.")
        user = current.model_copy(deep=True)
        if user.subscription_active is not None:
            paid = user.subscription_active and (
                user.subscription_expires_at is None
                or user.subscription_expires_at > datetime.now(timezone.utc)
            )
            user.premium = paid or user.admin_premium or self._email_has_premium_override(user.email)
        return user

    @contextmanager
    def _alert_scope(self, owner_id: str, fallback: User | None = None):
        if self.postgres_planning is not None:
            with self.postgres_planning.alert_transaction(owner_id) as alerts:
                user = self._alert_owner(owner_id, fallback)
                with self.request_user_context(user):
                    yield alerts, user
            return
        with self._state_lock:
            original = self.alerts
            alerts = [item.model_copy(deep=True) for item in original if item.user_id == owner_id]
            user = self._alert_owner(owner_id, fallback)
            with self.request_user_context(user):
                yield alerts, user
                self.alerts = [item for item in original if item.user_id != owner_id] + alerts
                try:
                    self._save_state()
                except Exception:
                    self.alerts = original
                    raise

    def reconcile_alert_policy(self, user: User | None = None) -> None:
        owner = user or self.user
        with self._alert_scope(owner.id, owner) as (alerts, current):
            alert_policy.reconcile(alerts, current, {spot.id for spot in self.spots})

    @staticmethod
    def _alert_configuration(alert: Alert) -> dict[str, object]:
        return alert.model_dump(exclude={"status", "status_reason", "last_evaluated_at",
                                         "last_triggered_at", "next_check_at"})

    def _refresh_saved_alerts(self, owner_id: str, snapshots: list[Alert], user: User) -> list[Alert]:
        # Provider I/O must not hold the global JSON state lock or an SQL owner
        # transaction. Evaluate detached copies, then merge only results for
        # configurations that still exist and have not changed meanwhile.
        evaluated = []
        for snapshot in snapshots:
            candidate = snapshot.model_copy(deep=True)
            current_user = self._alert_owner(owner_id, user)
            with self.request_user_context(current_user):
                try:
                    self._evaluate_alert(candidate)
                except Exception:
                    # The configuration was already durably saved. A provider
                    # outage is a waiting result, not a false creation failure.
                    candidate.status = "waiting"
                    candidate.status_reason = "Live forecast data could not be checked right now."
                    candidate.last_evaluated_at = datetime.now(timezone.utc)
                    candidate.next_check_at = candidate.last_evaluated_at + timedelta(hours=4)
            evaluated.append((snapshot, candidate))

        with self._alert_scope(owner_id, user) as (alerts, current_user):
            alert_policy.reconcile(alerts, current_user, {spot.id for spot in self.spots})
            by_id = {item.id: item for item in alerts}
            for snapshot, result in evaluated:
                current = by_id.get(snapshot.id)
                if current is None or self._alert_configuration(current) != self._alert_configuration(snapshot):
                    continue
                if (current.last_evaluated_at is not None and result.last_evaluated_at is not None
                        and current.last_evaluated_at > result.last_evaluated_at):
                    continue
                for field in ("status", "status_reason", "last_evaluated_at", "last_triggered_at", "next_check_at"):
                    setattr(current, field, getattr(result, field))
            return [item.model_copy(deep=True) for item in alerts]

    def list_alerts(self, user_id: str | None = None) -> Iterable[Alert]:
        owner_id = user_id or self.user.id
        with self._alert_scope(owner_id) as (alerts, user):
            alert_policy.reconcile(alerts, user, {spot.id for spot in self.spots})
            snapshots = [item.model_copy(deep=True) for item in alerts]
        return self._refresh_saved_alerts(owner_id, snapshots, user)

    def add_alert(self, alert: Alert) -> Alert:
        failure = None
        with self._alert_scope(alert.user_id) as (alerts, user):
            spots = {spot.id for spot in self.spots}
            alert_policy.reconcile(alerts, user, spots)
            try:
                if len(alerts) >= alert_policy.retained_limit():
                    raise alert_policy.AlertPolicyError(409,
                        f"You can keep up to {alert_policy.retained_limit()} surf alerts.")
                if any(item.id == alert.id for item in alerts):
                    raise alert_policy.AlertPolicyError(409, "This alert already exists.")
                # New free configurations must target the selected break even
                # if initially disabled; legacy disabled configs are retained.
                alert_policy.validate_active(alert, alerts, user, spots, creating=True)
                alert.pause_reason = None
                alert.status = "waiting" if alert.enabled else "watching"
                alert.status_reason = "Waiting for live forecast data." if alert.enabled else "Alert is turned off."
                alerts.append(alert)
            except alert_policy.AlertPolicyError as error:
                failure = error
        if failure is not None:
            raise failure
        result = next((item for item in self._refresh_saved_alerts(
            alert.user_id, [alert.model_copy(deep=True)], user) if item.id == alert.id), None)
        if result is None:
            raise alert_policy.AlertPolicyError(409, "This alert was removed while it was being checked.")
        return result

    def update_alert_enabled(
        self,
        alert_id: str,
        enabled: bool,
        user_id: str | None = None,
    ) -> Alert | None:
        return self.update_alert(alert_id, {"enabled": enabled}, user_id=user_id)

    def update_alert(
        self,
        alert_id: str,
        values: dict[str, object],
        *,
        user_id: str | None = None,
    ) -> Alert | None:
        owner_id = user_id or self.user.id
        failure = None
        result = None
        with self._alert_scope(owner_id) as (alerts, user):
            original = next((item for item in alerts if item.id == alert_id), None)
            was_enabled = original.enabled if original is not None else False
            spots = {spot.id for spot in self.spots}
            alert_policy.reconcile(alerts, user, spots)
            if original is not None:
                try:
                    candidate_values = original.model_dump()
                    candidate_values.update({key: value for key, value in values.items()
                                             if key in Alert.model_fields})
                    try:
                        candidate = Alert.model_validate(candidate_values)
                    except ValidationError as error:
                        raise alert_policy.AlertPolicyError(422,
                            "Invalid alert settings. Existing settings were not changed.") from error
                    if candidate.spot_id not in spots:
                        raise alert_policy.AlertPolicyError(404, "Spot not found.")
                    if candidate.enabled or (was_enabled and values.get("enabled") is not False):
                        active_candidate = candidate.model_copy(update={"enabled": True})
                        alert_policy.validate_active(active_candidate, alerts, user, spots)
                    if candidate.enabled or values.get("enabled") is False:
                        candidate.pause_reason = None
                    candidate.status = "waiting" if candidate.enabled else "watching"
                    candidate.status_reason = ("Waiting for live forecast data." if candidate.enabled
                                               else candidate.status_reason if candidate.pause_reason
                                               else "Alert is turned off.")
                    alerts[alerts.index(original)] = candidate
                    result = candidate
                except alert_policy.AlertPolicyError as error:
                    failure = error
        if failure is not None:
            raise failure
        if result is None:
            return None
        return next((item for item in self._refresh_saved_alerts(
            owner_id, [result.model_copy(deep=True)], user) if item.id == alert_id), None)

    def delete_alert(self, alert_id: str, *, user_id: str | None = None) -> bool:
        owner_id = user_id or self.user.id
        with self._alert_scope(owner_id) as (alerts, _user):
            before = len(alerts)
            alerts[:] = [item for item in alerts if item.id != alert_id]
            return len(alerts) != before

    def list_plans(self) -> Iterable[BillingPlan]:
        return self.plans

    def set_premium_status(self, active: bool) -> User:
        if self.postgres_auth is not None:
            def change(user: User) -> None:
                user.premium = bool(active or user.admin_premium or self._email_has_premium_override(user.email))
                user.ads_enabled = not user.premium
            updated = self._mutate_account_user(self.user.id, change)
            if updated is None:
                raise ValueError("Account is no longer available.")
        premium_active = (
            active
            or self.user.admin_premium
            or self._email_has_premium_override(self.user.email)
        )
        self.user.premium = premium_active
        self.user.ads_enabled = not premium_active
        if self.postgres_auth is None:
            self._save_auth_account_user(
                self.user.email, self.user, fields={"premium", "ads_enabled"}, protected=True,
            )
        for post in self.posts:
            if post.user_id == self.user.id:
                post.author_premium = premium_active
        for comment in self.comments:
            if comment.user_id == self.user.id:
                comment.author_premium = premium_active
        if self.postgres_social is not None:
            self.postgres_social.update_author_snapshots(self.user)
            self._sync_social_from_postgres()
        self._save_state()
        self.reconcile_alert_policy(self.user)
        return self.user

    def set_subscription_status(self, subscription) -> User:
        if self.postgres_auth is not None:
            updated = self.set_user_subscription_status(self.user.id, subscription)
            if updated is None:
                raise ValueError("Account is no longer available.")
            self.user = updated
            return updated
        self.user.subscription_active = subscription.active
        self.user.subscription_expires_at = subscription.expires_at
        self.user.subscription_checked_at = datetime.now(timezone.utc)
        self.user.subscription_management_url = subscription.management_url
        self._save_auth_account_user(
            self.user.email, self.user,
            fields={"subscription_active", "subscription_expires_at", "subscription_checked_at", "subscription_management_url"},
            protected=True,
        )
        return self.set_premium_status(subscription.active)

    def set_user_subscription_status(self, user_id: str, subscription) -> User | None:
        """Re-read the explicit target after verification; never update the webhook caller."""
        with self._state_lock:
            user = self.get_auth_user_by_id(user_id)
            if user is None:
                return None
            if self.postgres_auth is not None:
                updated = self.postgres_auth.update_subscription_fields(
                    user_id, subscription,
                    email_override=self._email_has_premium_override(user.email),
                )
                if updated is not None:
                    if self.postgres_social is not None:
                        self.postgres_social.update_author_snapshots(updated)
                        self._sync_social_from_postgres()
                    # Postgres is authoritative; avoid writing a full stale
                    # account snapshot after the atomic billing-only patch.
                    account = self.auth_accounts.get(updated.email.strip().lower())
                    if account is not None:
                        account["user"] = updated.model_dump(mode="json")
                    self.reconcile_alert_policy(updated)
                return updated
            with self.request_user_context(user):
                return self.set_subscription_status(subscription)

    def billing_event_completed(self, event_id: str) -> bool:
        if self.postgres_auth is not None:
            return self.postgres_auth.billing_event_completed(event_id)
        return event_id in self.billing_webhook_receipts

    def complete_billing_event(self, event_id: str) -> None:
        if self.postgres_auth is not None:
            self.postgres_auth.complete_billing_event(event_id)
            return
        with self._state_lock:
            now = datetime.now(timezone.utc)
            cutoff = (now - timedelta(days=90)).isoformat()
            self.billing_webhook_receipts = {
                key: value for key, value in self.billing_webhook_receipts.items()
                if value >= cutoff
            }
            self.billing_webhook_receipts[event_id] = now.isoformat()
            self._save_state()

    def list_ads(self, placement: str | None = None) -> Iterable[AdCard]:
        if not self.user.ads_enabled:
            return []
        if placement is None:
            return self.ads
        return [ad for ad in self.ads if ad.placement == placement]

    def list_favorite_spots(self) -> Iterable[Spot]:
        favorite_ids = set(self.user.favorite_spot_ids)
        return [spot for spot in self.spots if spot.id in favorite_ids]

    def add_favorite_spot(self, spot_id: str) -> list[str]:
        if self.get_spot(spot_id) is None:
            return self.user.favorite_spot_ids
        def add(user: User) -> None:
            if spot_id not in user.favorite_spot_ids:
                user.favorite_spot_ids.append(spot_id)
        self._mutate_account_user(self.user.id, add)
        self._save_state()
        return self.user.favorite_spot_ids

    def remove_favorite_spot(self, spot_id: str) -> list[str]:
        def remove(user: User) -> None:
            user.favorite_spot_ids = [favorite_id for favorite_id in user.favorite_spot_ids if favorite_id != spot_id]
        self._mutate_account_user(self.user.id, remove)
        self._save_state()
        return self.user.favorite_spot_ids

    def set_free_live_spot(self, spot_id: str) -> User | None:
        if self.get_spot(spot_id) is None:
            return None
        def change(user: User) -> None:
            now = datetime.now(timezone.utc)
            if not user.premium and user.free_live_spot_id is not None and user.free_live_spot_id != spot_id:
                changed_at = user.free_live_spot_changed_at
                if changed_at is not None:
                    if changed_at.tzinfo is None:
                        changed_at = changed_at.replace(tzinfo=timezone.utc)
                    next_change_at = changed_at + FREE_LIVE_SPOT_CHANGE_COOLDOWN
                    if now < next_change_at:
                        raise ValueError("You can change your free premium break again in "
                                         f"{_friendly_duration(next_change_at - now)}.")
            if user.premium or user.free_live_spot_id != spot_id:
                user.free_live_spot_changed_at = now
            user.free_live_spot_id = spot_id
        self._mutate_account_user(self.user.id, change)
        self._save_state()
        self.reconcile_alert_policy(self.user)
        return self.user

    def _mutate_account_user(self, user_id: str, mutation) -> User | None:
        """Run an owned mutation against a fresh row under its lock."""
        if self.postgres_auth is not None:
            updated = self.postgres_auth.mutate_current_user(user_id, mutation)
            if updated is not None:
                self._cache_current_auth_user(updated)
                if self.user.id == user_id:
                    self.user = updated
            return updated
        with self._state_lock:
            account = next((account for account in self.auth_accounts.values()
                            if isinstance(account.get("user"), dict) and account["user"].get("id") == user_id), None)
            if account is not None:
                updated = User.model_validate(account["user"])
            elif self.user.id == user_id:
                updated = self.user.model_copy(deep=True)
            else:
                return None
            mutation(updated)
            if account is not None:
                account["user"] = updated.model_dump(mode="json")
            if self.user.id == user_id:
                self.user = updated
            return updated

    def capture_email(self, email: str) -> dict[str, str]:
        normalized = email.strip().lower()
        if normalized and normalized not in self.waitlist_emails:
            self.waitlist_emails.append(normalized)
            self._save_state()
        return {"email": normalized, "status": "captured"}

    def list_friends(self) -> Iterable[FriendProfile]:
        return self.friends

    def list_auth_users(self) -> list[dict[str, object]]:
        if self.postgres_auth is not None:
            self._sync_auth_from_postgres()
        users: list[dict[str, object]] = []
        for email, account in sorted(self.auth_accounts.items()):
            user = account.get("user")
            if not isinstance(user, dict):
                continue
            users.append(
                {
                    "email": email,
                    "user_id": user.get("id"),
                    "handle": user.get("handle") or "",
                    "display_name": user.get("display_name") or "",
                    "email_verified": bool(user.get("email_verified")),
                    "premium": bool(user.get("premium")),
                    "banned": bool(user.get("banned")),
                }
            )
        return users

    def get_auth_user_by_id(self, user_id: str) -> User | None:
        if self.postgres_auth is not None:
            return self.postgres_auth.get_user_by_id(user_id)
        for account in self.auth_accounts.values():
            payload = account.get("user")
            if not isinstance(payload, dict) or payload.get("id") != user_id:
                continue
            return User.model_validate(payload)
        return None

    def set_admin_user_access(
        self,
        user_id: str,
        *,
        premium: bool | None = None,
        banned: bool | None = None,
    ) -> User | None:
        if self.postgres_auth is not None:
            current = self.get_auth_user_by_id(user_id)
            if current is None:
                return None
            user = self.postgres_auth.update_admin_access(
                user_id, premium=premium, banned=banned,
                email_override=self._email_has_premium_override(current.email),
            )
            if user is None:
                return None
            self._cache_current_auth_user(user)
            if banned:
                self.session_tokens = {key: email for key, email in self.session_tokens.items() if email != user.email}
            if self.postgres_social is not None:
                self.postgres_social.update_author_snapshots(user)
            if self.user.id == user.id:
                self.user = user
            self._save_state()
            self.reconcile_alert_policy(user)
            return user
        with self._state_lock:
            if self.get_auth_user_by_id(user_id) is None:
                return None
            def change(user: User) -> None:
                if premium is not None:
                    user.admin_premium = premium
                    paid = user.subscription_active is True and (
                        user.subscription_expires_at is None
                        or user.subscription_expires_at > datetime.now(timezone.utc)
                    )
                    user.premium = bool(premium or paid or self._email_has_premium_override(user.email))
                    user.ads_enabled = not user.premium
                if banned is not None:
                    user.banned = banned
            user = self._mutate_account_user(user_id, change)
            if user is None:
                return None
            if banned:
                self.session_tokens = {
                    token_hash: session_email
                    for token_hash, session_email in self.session_tokens.items()
                    if session_email != user.email
                }
            if self.postgres_social is not None:
                self.postgres_social.update_author_snapshots(user)
            if self.user.id == user.id:
                self.user = user
            self._save_state()
            self.reconcile_alert_policy(user)
            return user

    def list_social_profiles(
        self,
        current_user_id: str | None = None,
        *,
        limit: int = 50,
    ) -> list[dict[str, object]]:
        blocked_user_ids = self._blocked_user_ids_for(current_user_id)
        profiles: list[dict[str, object]] = []
        if self.postgres_auth is not None:
            account_users = self.postgres_auth.list_account_users(limit=limit * 2)
        else:
            account_users = []
            for email, account in sorted(self.auth_accounts.items()):
                user_payload = account.get("user")
                if not isinstance(user_payload, dict):
                    continue
                try:
                    account_users.append((email, User.model_validate(user_payload)))
                except ValueError:
                    continue

        for email, user in account_users:
            handle = user.handle.strip().lower().lstrip("@")
            display_name = user.display_name.strip()
            if (
                (current_user_id is not None and user.id == current_user_id)
                or user.id == "usr_demo"
                or user.id in blocked_user_ids
                or email.endswith("@surftravel.app")
                or not handle
                or not display_name
            ):
                continue
            profiles.append(
                {
                    "user_id": user.id,
                    "display_name": display_name,
                    "handle": handle,
                    "avatar_url": user.avatar_url,
                    "cover_url": user.cover_url,
                    "premium": user.premium,
                    "location": user.home_region or None,
                    "subtitle": user.bio.strip(),
                    "surf_skill": user.surf_skill or None,
                }
            )
            if len(profiles) >= limit:
                break
        return profiles

    def list_blocked_social_profiles(self) -> list[dict[str, object]]:
        if self.postgres_auth is not None:
            self._sync_auth_from_postgres()
        blocked_user_ids = self._blocked_user_ids_for(self.user.id)
        profiles = self._social_profiles_for_user_ids(blocked_user_ids)
        known_user_ids = {str(profile.get("user_id")) for profile in profiles}
        for user_id in sorted(blocked_user_ids - known_user_ids):
            profiles.append(
                {
                    "user_id": user_id,
                    "display_name": "Blocked surfer",
                    "handle": None,
                    "avatar_url": None,
                    "cover_url": None,
                    "premium": False,
                    "location": None,
                    "subtitle": "Blocked on TYDES",
                    "surf_skill": None,
                }
            )
        return profiles

    def _social_profiles_for_user_ids(self, user_ids: set[str]) -> list[dict[str, object]]:
        profiles: list[dict[str, object]] = []
        if not user_ids:
            return profiles
        if self.postgres_auth is not None:
            account_users = self.postgres_auth.list_account_users(limit=200)
            users = [user for _, user in account_users]
        else:
            users = []
            for account in self.auth_accounts.values():
                user_payload = account.get("user")
                if not isinstance(user_payload, dict):
                    continue
                try:
                    users.append(User.model_validate(user_payload))
                except ValueError:
                    continue
        for user in users:
            if user.id not in user_ids:
                continue
            handle = user.handle.strip().lower().lstrip("@")
            display_name = user.display_name.strip() or "TYDES surfer"
            profiles.append(
                {
                    "user_id": user.id,
                    "display_name": display_name,
                    "handle": handle or None,
                    "avatar_url": user.avatar_url,
                    "cover_url": user.cover_url,
                    "premium": user.premium,
                    "location": user.home_region or None,
                    "subtitle": user.bio.strip(),
                    "surf_skill": user.surf_skill or None,
                }
            )
        return profiles

    def social_relationship_state(self) -> dict[str, list[str]]:
        if self.postgres_social is not None:
            return self.postgres_social.relationship_state(self.user.id)
        return {
            "followed_user_ids": sorted(self.followed_user_ids),
            "follower_user_ids": sorted(self.follower_user_ids),
            "blocked_user_ids": sorted(self.blocked_user_ids),
        }

    def list_social_notifications(self) -> list[SocialNotification]:
        blocked_user_ids = self._blocked_user_ids_for(self.user.id)
        if self.postgres_social is not None:
            return [
                notification
                for notification in self.postgres_social.list_notifications(self.user.id)
                if notification.actor_user_id not in blocked_user_ids
            ]
        return sorted(
            [
                notification
                for notification in self.social_notifications
                if notification.recipient_user_id == self.user.id
                and notification.actor_user_id not in blocked_user_ids
            ],
            key=lambda notification: notification.created_at,
            reverse=True,
        )[:80]

    def unread_social_notification_count(self) -> int:
        owner_id = self.user.id
        blocked = self._blocked_user_ids_for(owner_id)
        if self.postgres_social is not None:
            return self.postgres_social.unread_notification_count(owner_id, blocked)
        return sum(
            item.recipient_user_id == owner_id
            and item.actor_user_id not in blocked
            and item.read_at is None
            for item in self.social_notifications
        )

    def mark_social_notifications_read(self, notification_ids: list[str]) -> list[str]:
        owner_id = self.user.id
        blocked = self._blocked_user_ids_for(owner_id)
        ids = set(notification_ids)
        if self.postgres_social is not None:
            return self.postgres_social.mark_notifications_read(
                owner_id, list(ids), blocked,
            )
        with self._state_lock:
            owned = [
                item for item in self.social_notifications
                if item.id in ids and item.recipient_user_id == owner_id
                and item.actor_user_id not in blocked
            ]
            unread_ids = {item.id for item in owned if item.read_at is None}
            if not unread_ids:
                return [item.id for item in owned]
            now = datetime.now(timezone.utc)
            original = self.social_notifications
            self.social_notifications = [
                item.model_copy(update={"read_at": now})
                if item.id in unread_ids and item.recipient_user_id == owner_id else item
                for item in original
            ]
            try:
                self._save_state()
            except Exception:
                self.social_notifications = original
                raise
            return [item.id for item in owned]

    def set_user_follow(self, followed_user_id: str, following: bool) -> dict[str, list[str]]:
        normalized_user_id = followed_user_id.strip()
        if not normalized_user_id or normalized_user_id == self.user.id:
            return self.social_relationship_state()
        if following:
            target = self.get_auth_user_by_id(normalized_user_id)
            if (self.user.banned or target is None or target.banned
                    or self.user.id in self._blocked_user_ids_for(normalized_user_id)):
                return self.social_relationship_state()
        notification = self._follow_notification(normalized_user_id)
        if self.postgres_social is not None:
            self.postgres_social.set_follow(
                self.user.id, normalized_user_id, following, notification=notification,
            )
            return self.social_relationship_state()
        with self._state_lock:
            previous_blocks = self.blocked_user_ids.copy()
            previous_follows = self.followed_user_ids.copy()
            previous_notifications = self.social_notifications
            if following:
                self.blocked_user_ids.discard(normalized_user_id)
                self.followed_user_ids.add(normalized_user_id)
            else:
                self.followed_user_ids.discard(normalized_user_id)
            self._sync_local_activity_notification(notification, following)
            try:
                self._save_state()
            except Exception:
                self.blocked_user_ids = previous_blocks
                self.followed_user_ids = previous_follows
                self.social_notifications = previous_notifications
                raise
        return self.social_relationship_state()

    def set_user_block(self, blocked_user_id: str, blocked: bool) -> dict[str, list[str]]:
        normalized_user_id = blocked_user_id.strip()
        if not normalized_user_id or normalized_user_id == self.user.id:
            return self.social_relationship_state()
        if self.postgres_social is not None:
            self.postgres_social.set_block(self.user.id, normalized_user_id, blocked)
            return self.social_relationship_state()
        # The JSON demo relationship sets predate account-scoped inboxes.
        # Keep private messaging block decisions durable for each account.
        from app.core.direct_messages import record_direct_message_block
        record_direct_message_block(self.user.id, normalized_user_id, blocked)
        if blocked:
            self.blocked_user_ids.add(normalized_user_id)
            self.followed_user_ids.discard(normalized_user_id)
            self.follower_user_ids.discard(normalized_user_id)
        else:
            self.blocked_user_ids.discard(normalized_user_id)
        self._save_state()
        return self.social_relationship_state()

    def remove_follower(self, follower_user_id: str) -> dict[str, list[str]]:
        normalized_user_id = follower_user_id.strip()
        if not normalized_user_id:
            return self.social_relationship_state()
        if self.postgres_social is not None:
            self.postgres_social.remove_follower(self.user.id, normalized_user_id)
            return self.social_relationship_state()
        self.follower_user_ids.discard(normalized_user_id)
        self._save_state()
        return self.social_relationship_state()

    def list_posts(
        self,
        current_user_id: str | None = None,
        *,
        limit: int = 50,
    ) -> Iterable[SocialPost]:
        if self.postgres_social is not None:
            posts = self.postgres_social.list_posts(
                limit=limit,
                viewer_user_id=current_user_id,
            )
        else:
            posts = sorted(
                self.posts,
                key=lambda post: post.created_at,
                reverse=True,
            )[:limit]
            viewer_is_local_user = current_user_id == self.user.id
            posts = [
                post.model_copy(
                    update={
                        "like_count": (
                            0
                            if viewer_is_local_user
                            else int(post.id in self.liked_post_ids)
                        ),
                        "repost_count": (
                            0
                            if viewer_is_local_user
                            else int(
                                any(
                                    item.post_id == post.id
                                    for item in self.reposts
                                )
                            )
                        ),
                        "rsvp_count": len(
                            self.rsvp_user_ids_by_post.get(post.id, set()) - {post.user_id}
                        ),
                    }
                )
                for post in posts
            ]
        # Visibility is enforced on the server, not only by feed widgets.
        followed = set()
        if current_user_id is not None:
            followed = set(self.postgres_social.relationship_state(current_user_id)["followed_user_ids"]
                           if self.postgres_social is not None else self.followed_user_ids)
        posts = [post for post in posts if post.visibility == "public" or (
            current_user_id is not None and (post.user_id == current_user_id or post.user_id in followed)
        )]
        blocked_user_ids = self._blocked_user_ids_for(current_user_id)
        if blocked_user_ids:
            posts = [
                post for post in posts if post.user_id not in blocked_user_ids
            ]
        if uses_local_media_storage():
            return posts
        return [
            post.model_copy(
                update={
                    "media": [
                        media
                        for media in post.media
                        if not is_legacy_backend_media_url(media.url)
                    ]
                }
            )
            for post in posts
        ]

    def list_feed_page(
        self, viewer_id: str, *, limit: int = 25, cursor: str | None = None,
        author_user_id: str | None = None, window: FeedWindow | None = None,
    ) -> FeedPage:
        if not 1 <= limit <= FEED_PAGE_MAX_SIZE:
            raise ValueError("Invalid feed page size.")
        cursor_scope = viewer_id if author_user_id is None else f"profile:{viewer_id}:{author_user_id}"
        window = window or decode_feed_cursor(cursor, cursor_scope)
        if self.postgres_social is not None:
            entries = self.postgres_social.list_feed_entries(
                viewer_id, window=window, limit=limit + 1, author_user_id=author_user_id,
            )
        else:
            visible_posts, _blocked = self._local_feed_visible_posts(viewer_id)
            visible = {
                post.id: post for post in visible_posts.values()
                if feed_datetime(post.created_at) <= window.snapshot_at
            }
            entries = [
                FeedEntry(entry_id=f"post:{post.id}", post=post, kind="post", activity_at=feed_datetime(post.created_at))
                for post in visible.values()
                if author_user_id is None or post.user_id == author_user_id
            ]
            entries.extend(
                FeedEntry(entry_id=f"repost:{repost.post_id}", post=visible[repost.post_id], kind="repost",
                          activity_at=feed_datetime(repost.created_at))
                for repost in (self.reposts if viewer_id == self._default_user.id
                               and author_user_id in {None, viewer_id} else ())
                if repost.post_id in visible and feed_datetime(repost.created_at) <= window.snapshot_at
            )
            entries = sorted(
                (entry for entry in entries if window.after is None or feed_position(entry).key < window.after.key),
                key=lambda entry: feed_position(entry).key,
                reverse=True,
            )[:limit + 1]
            entries = [entry.model_copy(update={"post": entry.post.model_copy(update={
                "like_count": 0,
                "repost_count": 0,
                "rsvp_count": len(self.rsvp_user_ids_by_post.get(entry.post.id, set()) - {entry.post.user_id}),
            })}) for entry in entries]
        if not uses_local_media_storage():
            entries = [entry.model_copy(update={"post": entry.post.model_copy(update={
                "media": [media for media in entry.post.media if not is_legacy_backend_media_url(media.url)],
            })}) for entry in entries]
        page = finish_feed_page(entries, viewer_id=cursor_scope, window=window, limit=limit)
        scoped_ids = list(dict.fromkeys(entry.post.id for entry in page.items))
        return page.model_copy(update={
            "engagement": self.social_engagement_state(post_ids=set(scoped_ids)),
            "scoped_post_ids": scoped_ids,
        })

    def list_profile_feed_page(
        self, viewer_id: str, author_id: str, *, limit: int = 25, cursor: str | None = None,
    ) -> ProfileFeedPage:
        window = decode_feed_cursor(cursor, f"profile:{viewer_id}:{author_id}")
        page = self.list_feed_page(viewer_id, limit=limit, cursor=cursor, author_user_id=author_id, window=window)
        if self.postgres_social is not None:
            total = self.postgres_social.count_profile_entries(viewer_id, author_id, snapshot_at=window.snapshot_at)
        else:
            visible, _blocked = self._local_feed_visible_posts(viewer_id)
            visible = {post.id: post for post in visible.values()
                       if feed_datetime(post.created_at) <= window.snapshot_at}
            total = sum(post.user_id == author_id for post in visible.values())
            if author_id == viewer_id == self._default_user.id:
                total += sum(repost.post_id in visible and feed_datetime(repost.created_at) <= window.snapshot_at
                             for repost in self.reposts)
        return ProfileFeedPage(**page.model_dump(), total_count=total)

    def list_event_page(
        self, viewer_id: str, *, limit: int = 25, cursor: str | None = None,
        country: str | None = None, region: str | None = None, area: str | None = None,
    ) -> EventPage:
        if not 1 <= limit <= FEED_PAGE_MAX_SIZE:
            raise ValueError("Invalid event page size.")
        scope = event_scope(country, region, area)
        window = decode_event_cursor(cursor, viewer_id, scope)
        filters = [(key, value.strip().casefold()) for key, value in
                   (("country", country), ("region", region), ("area", area)) if value and value.strip()]
        spot_ids = ({spot.id for spot in self.spots
                     if all(getattr(spot, key).strip().casefold() == value for key, value in filters)}
                    if filters else None)
        if self.postgres_social is not None:
            posts, total = self.postgres_social.list_event_page(
                viewer_id, window=window, limit=limit + 1, spot_ids=spot_ids,
            )
        else:
            visible, _blocked = self._local_feed_visible_posts(viewer_id)
            posts = [post for post in visible.values()
                     if post.post_type in {"surf_plan", "looking_for_buddy"} and post.meetup_date is not None
                     and (post.meetup_end_date or post.meetup_date) >= window.today
                     and feed_datetime(post.created_at) <= window.snapshot_at
                     and (spot_ids is None or post.spot_id in spot_ids)]
            total = len(posts)
            if window.after is not None:
                after = window.after
                posts = [post for post in posts if post.meetup_date > after.day or (
                    post.meetup_date == after.day and (feed_datetime(post.created_at), post.id) < (after.created_at, after.post_id))]
            # Upcoming dates ascend; ties retain the existing newest-first order.
            posts.sort(key=lambda post: (feed_datetime(post.created_at), post.id), reverse=True)
            posts.sort(key=lambda post: post.meetup_date)
            posts = [post.model_copy(update={"like_count": 0, "repost_count": 0,
                     "rsvp_count": len(self.rsvp_user_ids_by_post.get(post.id, set()) - {post.user_id})})
                     for post in posts[:limit + 1]]
        if not uses_local_media_storage():
            posts = [post.model_copy(update={"media": [media for media in post.media
                     if not is_legacy_backend_media_url(media.url)]}) for post in posts]
        page = finish_event_page(posts, viewer_id=viewer_id, scope=scope, window=window, limit=limit, total_count=total)
        ids = [post.id for post in page.items]
        return page.model_copy(update={"scoped_post_ids": ids,
                                     "engagement": self.social_engagement_state(post_ids=set(ids))})

    def list_upcoming_events(self, *, limit: int = 300) -> list[SocialPost]:
        today = datetime.now(timezone.utc).date()
        if self.postgres_social is not None:
            return self.postgres_social.list_posts(
                limit=limit,
                viewer_user_id=self.user.id,
                upcoming_events_since=today,
            )
        followed = set(self.social_relationship_state()["followed_user_ids"])
        blocked = self._blocked_user_ids_for(self.user.id)
        events = [
            post for post in self.posts
            if post.post_type in {"surf_plan", "looking_for_buddy"}
            and post.meetup_date is not None
            and (post.meetup_end_date or post.meetup_date) >= today
            and post.user_id not in blocked
            and (post.visibility == "public" or post.user_id == self.user.id or post.user_id in followed)
        ]
        return [
            post.model_copy(update={"rsvp_count": len(
                self.rsvp_user_ids_by_post.get(post.id, set()) - {post.user_id}
            )})
            for post in sorted(events, key=lambda post: post.meetup_date)[:limit]
        ]

    def list_event_chat_posts(self, *, limit: int = 200) -> list[SocialPost]:
        if self.postgres_social is not None:
            return self.postgres_social.list_event_chat_posts(self.user.id, limit)
        with self._state_lock:
            left_post_ids = {
                post_id for post_id, preferences in self.event_chat_preferences.get(self.user.id, {}).items()
                if preferences.get("left", False)
            }
        posts = [
            post for post in self.list_posts(self.user.id, limit=len(self.posts))
            if post.post_type in {"surf_plan", "looking_for_buddy"}
            and (post.user_id == self.user.id
                 or self.user.id in self.rsvp_user_ids_by_post.get(post.id, set()))
            and post.id not in left_post_ids
        ]
        return posts[:limit]

    def event_chat_activity_for_posts(self, post_ids: list[str]) -> dict[str, datetime]:
        # Only use the already-authorized inbox IDs, in one batch, not N reads.
        if self.postgres_social is not None:
            return self.postgres_social.event_chat_activity(post_ids)
        wanted = set(post_ids)
        activity = {}
        with self._state_lock:
            for message in self.event_chat_messages:
                if message.post_id in wanted:
                    previous = activity.get(message.post_id)
                    if previous is None or message.created_at > previous:
                        activity[message.post_id] = message.created_at
        return activity

    def event_chat_preferences_for_posts(self, post_ids: list[str]) -> dict[str, dict[str, bool]]:
        """One account-scoped batch for the inbox; never changes stored posts."""
        if self.postgres_social is not None:
            return self.postgres_social.event_chat_preferences(self.user.id, post_ids)
        with self._state_lock:
            preferences = self.event_chat_preferences.get(self.user.id, {})
            return {post_id: dict(preferences[post_id]) for post_id in post_ids if post_id in preferences}

    def get_event_chat_settings(self, post_id: str) -> dict[str, object] | None:
        # A person who left may inspect settings and explicitly rejoin, but
        # cannot use these endpoints to bypass host/RSVP/visibility/block rules.
        if not self._eligible_for_event_chat(post_id):
            return None
        preferences = self.event_chat_preferences_for_posts([post_id]).get(post_id, {})
        return {"user_id": self.user.id, "post_id": post_id,
                "muted": preferences.get("muted", False), "left": preferences.get("left", False)}

    def set_event_chat_settings(
        self, post_id: str, *, muted: bool | None = None, left: bool | None = None,
    ) -> dict[str, object] | None:
        if not self._eligible_for_event_chat(post_id):
            return None
        user_id = self.user.id
        if self.postgres_social is not None:
            preferences = self.postgres_social.set_event_chat_preferences(user_id, post_id, muted=muted, left=left)
        else:
            with self._state_lock:
                previous = self.event_chat_preferences.get(user_id, {}).get(post_id)
                preferences = {"muted": False, "left": False, **(previous or {})}
                if muted is not None:
                    preferences["muted"] = muted
                if left is not None:
                    preferences["left"] = left
                self.event_chat_preferences.setdefault(user_id, {})[post_id] = preferences
                try:
                    self._save_state()
                except Exception:
                    if previous is None:
                        self.event_chat_preferences[user_id].pop(post_id, None)
                        if not self.event_chat_preferences[user_id]:
                            self.event_chat_preferences.pop(user_id)
                    else:
                        self.event_chat_preferences[user_id][post_id] = previous
                    raise
        return {"user_id": user_id, "post_id": post_id, **preferences}

    def count_user_posts_since(self, user_id: str, since: datetime) -> int:
        if self.postgres_social is not None:
            return self.postgres_social.count_user_posts_since(user_id, since)
        return sum(
            1
            for post in self.posts
            if post.user_id == user_id and post.created_at >= since
        )

    def add_post(self, post: SocialPost) -> SocialPost:
        if self.postgres_social is not None:
            self.postgres_social.save_post(post)
            return post
        self.posts.append(post)
        if post.post_type in {"surf_plan", "looking_for_buddy"}:
            self.rsvp_user_ids_by_post.setdefault(post.id, set()).add(post.user_id)
            if post.user_id == self.user.id:
                self.rsvp_post_ids.add(post.id)
        self._save_state()
        return post

    def delete_post(self, post_id: str, user_id: str) -> SocialPost | None:
        post = self.get_post(post_id)
        if post is None or post.user_id != user_id:
            return None
        if self.postgres_social is not None:
            self.postgres_social.delete_post(post_id)
            return post
        from app.core.media_uploads import upload_ledger
        upload_ledger.queue_chat_scope_deletion("event", post_id)
        self.posts = [item for item in self.posts if item.id != post_id]
        removed_comment_ids = {
            comment.id for comment in self.comments if comment.post_id == post_id
        }
        self.comments = [
            comment for comment in self.comments if comment.post_id != post_id
        ]
        self.social_notifications = [
            item for item in self.social_notifications if item.post_id != post_id
        ]
        self.liked_post_ids.discard(post_id)
        self.reposts = [item for item in self.reposts if item.post_id != post_id]
        self.rsvp_post_ids.discard(post_id)
        self.rsvp_user_ids_by_post.pop(post_id, None)
        self.event_chat_messages = [
            message
            for message in self.event_chat_messages
            if message.post_id != post_id
        ]
        self.event_chat_preferences = {
            owner: {event_id: preferences for event_id, preferences in events.items() if event_id != post_id}
            for owner, events in self.event_chat_preferences.items()
            if any(event_id != post_id for event_id in events)
        }
        self.event_chat_reads = {
            owner: {event_id: marker for event_id, marker in events.items() if event_id != post_id}
            for owner, events in self.event_chat_reads.items()
            if any(event_id != post_id for event_id in events)
        }
        self.liked_comment_ids.difference_update(removed_comment_ids)
        self._save_state()
        return post

    def social_engagement_state(self, post_ids: set[str] | None = None) -> SocialEngagementState:
        if self.postgres_social is not None:
            return self.postgres_social.engagement_state(self.user.id, post_ids=post_ids)
        return self._local_social_engagement_state(post_ids=post_ids)

    def _local_feed_visible_posts(self, viewer_id: str) -> tuple[dict[str, SocialPost], set[str]]:
        from pathlib import Path
        from app.core.direct_messages import JsonDirectMessageRepository

        legacy_owner = viewer_id == self._default_user.id
        # Legacy JSON sets have no owner column. Only the persisted local
        # owner's requests may inherit them; another signed-in user fails closed.
        blocked = set(self.blocked_user_ids) if legacy_owner else set()
        blocked.update(JsonDirectMessageRepository(
            Path(self.state_file).with_name("direct_messages.json")
        ).blocked_users_either_direction(viewer_id))
        followed = set(self.followed_user_ids) if legacy_owner else set()
        return ({post.id: post for post in self.posts if post.user_id not in blocked
                 and (post.visibility == "public" or post.user_id == viewer_id or post.user_id in followed)}, blocked)

    def _local_social_engagement_state(self, post_ids: set[str] | None = None) -> SocialEngagementState:
        visible, blocked = self._local_feed_visible_posts(self.user.id)
        legacy_owner = self.user.id == self._default_user.id
        allowed = set(visible) if post_ids is None else set(visible) & post_ids
        comments = sorted(
            (comment for comment in self.comments if comment.post_id in allowed and comment.user_id not in blocked),
            key=lambda comment: (feed_datetime(comment.created_at), comment.id),
            reverse=True,
        )[:500]
        allowed_comment_ids = {comment.id for comment in comments}
        reposts = sorted(
            (repost for repost in self.reposts if legacy_owner and repost.post_id in allowed),
            key=lambda repost: (feed_datetime(repost.created_at), repost.post_id), reverse=True,
        )
        return SocialEngagementState(
            liked_post_ids=sorted(self.liked_post_ids & allowed) if legacy_owner else [],
            reposted_post_ids=[repost.post_id for repost in reposts],
            reposts=reposts,
            liked_comment_ids=sorted(self.liked_comment_ids & allowed_comment_ids) if legacy_owner else [],
            rsvp_post_ids=sorted(
                {
                    post_id
                    for post_id, user_ids in self.rsvp_user_ids_by_post.items()
                    if self.user.id in user_ids and post_id in allowed
                } | {
                    post.id for post in self.posts if post.id in allowed and post.user_id == self.user.id
                    and post.post_type in {"surf_plan", "looking_for_buddy"}
                }
            ),
            comments=comments,
        )

    def set_post_like(self, post_id: str, liked: bool) -> SocialEngagementState | None:
        post = self._get_engagement_post(post_id)
        if post is None:
            return None
        notification = self._post_activity_notification(post, "like")
        if self.postgres_social is not None:
            self.postgres_social.set_post_like(
                self.user.id, post_id, liked, notification=notification,
            )
            return self.social_engagement_state()
        with self._state_lock:
            previous_likes = self.liked_post_ids.copy()
            previous_notifications = self.social_notifications
            if liked:
                self.liked_post_ids.add(post_id)
            else:
                self.liked_post_ids.discard(post_id)
            self._sync_local_activity_notification(notification, liked)
            try:
                self._save_state()
            except Exception:
                self.liked_post_ids = previous_likes
                self.social_notifications = previous_notifications
                raise
        return self.social_engagement_state()

    def set_post_repost(self, post_id: str, reposted: bool) -> SocialEngagementState | None:
        post = self._get_engagement_post(post_id)
        if post is None:
            return None
        notification = self._post_activity_notification(post, "repost")
        if self.postgres_social is not None:
            self.postgres_social.set_repost(
                self.user.id, post_id, reposted, notification=notification,
            )
            return self.social_engagement_state()
        with self._state_lock:
            previous_reposts, previous_notifications = self.reposts, self.social_notifications
            existing = next((item for item in self.reposts if item.post_id == post_id), None)
            self.reposts = [item for item in self.reposts if item.post_id != post_id]
            if reposted:
                self.reposts.insert(0, existing or SocialRepost(
                    post_id=post_id, created_at=datetime.now(timezone.utc),
                ))
            self._sync_local_activity_notification(notification, reposted)
            try:
                self._save_state()
            except Exception:
                self.reposts, self.social_notifications = previous_reposts, previous_notifications
                raise
        return self.social_engagement_state()

    def set_event_rsvp(self, post_id: str, joined: bool) -> SocialEngagementState | None:
        post = self._get_engagement_post(post_id)
        if post is None:
            return None
        if post.post_type not in {"surf_plan", "looking_for_buddy"}:
            return None
        # The organizer is always going and cannot leave their own event.
        joined = joined or post.user_id == self.user.id
        notification = self._post_activity_notification(post, "event")
        if self.postgres_social is not None:
            self.postgres_social.set_rsvp(
                self.user.id, post_id, joined, notification=notification,
            )
            return self.social_engagement_state()
        with self._state_lock:
            previous_ids = self.rsvp_post_ids.copy()
            previous_members = {key: value.copy() for key, value in self.rsvp_user_ids_by_post.items()}
            previous_notifications = self.social_notifications
            if joined:
                self.rsvp_post_ids.add(post_id)
                self.rsvp_user_ids_by_post.setdefault(post_id, set()).add(self.user.id)
            else:
                self.rsvp_post_ids.discard(post_id)
                self.rsvp_user_ids_by_post.setdefault(post_id, set()).discard(self.user.id)
            self._sync_local_activity_notification(notification, joined)
            try:
                self._save_state()
            except Exception:
                self.rsvp_post_ids = previous_ids
                self.rsvp_user_ids_by_post = previous_members
                self.social_notifications = previous_notifications
                raise
        return self.social_engagement_state()

    def _get_engagement_post(self, post_id: str) -> SocialPost | None:
        """Social actions must respect the same visibility and blocks as the feed."""
        post = self.get_visible_post(post_id, self.user.id)
        if post is None or self.user.banned:
            return None
        if self._social_interaction_blocked(post.user_id):
            return None
        return post

    def _social_interaction_blocked(self, other_user_id: str) -> bool:
        if (other_user_id in self._blocked_user_ids_for(self.user.id)
                or self.user.id in self._blocked_user_ids_for(other_user_id)):
            return True
        if self.postgres_social is None:
            from app.core.direct_messages import JsonDirectMessageRepository
            blocked = JsonDirectMessageRepository(
                Path(self.state_file).with_name("direct_messages.json")
            ).blocked_users_either_direction(self.user.id)
            return other_user_id in blocked
        return False

    def _post_activity_notification(
        self, post: SocialPost, activity: Literal["event", "repost", "like"],
    ) -> SocialNotification | None:
        if post.user_id == self.user.id:
            return None
        is_event = post.post_type in {"surf_plan", "looking_for_buddy"}
        return SocialNotification(
            id=f"notif_{activity}_{self.user.id}_{post.id}",
            recipient_user_id=post.user_id,
            actor_user_id=self.user.id,
            actor_name=self.user.display_name or self.user.handle or "Someone",
            actor_handle=self.user.handle or None,
            actor_avatar_url=self.user.avatar_url,
            actor_premium=self.user.premium,
            type=activity,
            message=("joined your event." if activity == "event" else
                     "liked your event." if activity == "like" and is_event else
                     "liked your post." if activity == "like" else
                     "reposted your event." if is_event else "reposted your post."),
            post_id=post.id,
            preview=post.body,
            created_at=datetime.now(timezone.utc),
        )

    def _sync_local_activity_notification(
        self, notification: SocialNotification | None, active: bool,
    ) -> None:
        if notification is None:
            return
        if not active:
            self._delete_social_notification(notification.id)
        elif not any(item.id == notification.id for item in self.social_notifications):
            # Idempotent retries must not replace read_at or bump the timestamp.
            self.social_notifications = [notification, *self.social_notifications]

    def list_event_attendees(self, post_id: str) -> list[EventAttendee] | None:
        post = self.get_post(post_id)
        if post is None or post.post_type not in {"surf_plan", "looking_for_buddy"}:
            return None
        if self.postgres_social is not None:
            joined_user_ids = self.postgres_social.list_rsvp_user_ids(post_id)
        else:
            joined_user_ids = sorted(
                self.rsvp_user_ids_by_post.get(post_id, set())
            )
        attendees = [
            EventAttendee(
                user_id=post.user_id,
                display_name=post.author_name.strip() or "Event organizer",
                handle=post.author_handle,
                avatar_url=post.author_avatar_url,
                premium=post.author_premium,
                organizer=True,
            )
        ]
        attendee_ids = set(joined_user_ids) - {post.user_id}
        profiles = self._social_profiles_for_user_ids(attendee_ids)
        profile_by_id = {
            str(profile["user_id"]): profile for profile in profiles
        }
        if self.user.id in attendee_ids and self.user.id not in profile_by_id:
            profile_by_id[self.user.id] = {
                "user_id": self.user.id,
                "display_name": self.user.display_name,
                "handle": self.user.handle,
                "avatar_url": self.user.avatar_url,
                "premium": self.user.premium,
            }
        for user_id in joined_user_ids:
            if user_id == post.user_id:
                continue
            profile = profile_by_id.get(user_id)
            attendees.append(
                EventAttendee(
                    user_id=user_id,
                    display_name=(
                        str(profile.get("display_name"))
                        if profile is not None
                        else "TYDES surfer"
                    ),
                    handle=(
                        str(profile.get("handle"))
                        if profile is not None and profile.get("handle")
                        else None
                    ),
                    avatar_url=(
                        str(profile.get("avatar_url"))
                        if profile is not None and profile.get("avatar_url")
                        else None
                    ),
                    premium=bool(profile.get("premium")) if profile else False,
                )
            )
        return attendees

    def _eligible_for_event_chat(self, post_id: str, *, sender_user_id: str | None = None) -> bool:
        if self.user.banned:
            return False
        post = self.get_visible_post(post_id, self.user.id)
        if post is None or post.post_type not in {"surf_plan", "looking_for_buddy"}:
            return False
        peers = {post.user_id}
        if sender_user_id is not None:
            peers.add(sender_user_id)
        for peer_id in peers - {self.user.id}:
            peer = self.get_auth_user_by_id(peer_id)
            if peer is None or peer.banned or self.user.id in self._blocked_user_ids_for(peer_id):
                return False
            if peer_id in self._blocked_user_ids_for(self.user.id):
                return False
        if self.postgres_social is None:
            from app.core.direct_messages import JsonDirectMessageRepository
            blocked = JsonDirectMessageRepository(Path(self.state_file).with_name("direct_messages.json")).blocked_users_either_direction(self.user.id)
            if peers & blocked:
                return False
        if post.user_id == self.user.id:
            return True
        if self.postgres_social is not None:
            return self.postgres_social.is_rsvped(self.user.id, post_id)
        return self.user.id in self.rsvp_user_ids_by_post.get(post_id, set())

    def can_access_event_chat(self, post_id: str, *, sender_user_id: str | None = None) -> bool:
        if not self._eligible_for_event_chat(post_id, sender_user_id=sender_user_id):
            return False
        return not self.event_chat_preferences_for_posts([post_id]).get(post_id, {}).get("left", False)

    def list_event_chat_messages(self, post_id: str) -> list[EventChatMessage] | None:
        if not self.can_access_event_chat(post_id):
            return None
        if self.postgres_social is not None:
            return self.postgres_social.list_event_messages(post_id)
        return sorted(
            [
                message
                for message in self.event_chat_messages
                if message.post_id == post_id
            ],
            key=lambda message: message.created_at,
        )

    def add_event_chat_message(
        self,
        *,
        post_id: str,
        message_id: str,
        text: str,
        client_message_id: str | None = None,
        attachment_id: str | None = None,
    ) -> EventChatMessage | None:
        if not self.can_access_event_chat(post_id):
            return None
        attachment = None
        claim = None
        if attachment_id is not None:
            from app.core.media_uploads import upload_ledger
            from fastapi import HTTPException
            if client_message_id is None:
                raise HTTPException(status_code=400, detail="A client message ID is required for attachments.")
            try:
                reservation = upload_ledger.validate_chat_media(self.user.id, "event", post_id, [attachment_id])[0]
            except ValueError as error:
                raise HTTPException(status_code=400, detail=str(error)) from error
            attachment = ChatAttachment(id=reservation.id, media_type=reservation.media_type)
            def claim(identifier, connection):
                try:
                    upload_ledger.claim_chat_media(self.user.id, "event", post_id, [attachment_id], identifier, client_message_id, connection=connection)
                except ValueError as error:
                    raise HTTPException(status_code=409, detail=str(error)) from error
        if client_message_id:
            value = "\0".join(("event", post_id, self.user.id, client_message_id))
            message_id = "event_message_" + hashlib.sha256(value.encode()).hexdigest()[:32]
        message = EventChatMessage(
            id=message_id,
            post_id=post_id,
            user_id=self.user.id,
            author_name=self.user.display_name,
            author_handle=self.user.handle,
            author_avatar_url=self.user.avatar_url,
            text=text.strip(),
            created_at=datetime.now(timezone.utc),
            client_message_id=client_message_id,
            attachment=attachment,
        )
        if self.postgres_social is not None:
            return self.postgres_social.save_event_message(message, claim_attachment=claim)
        with self._state_lock:
            previous = next((item for item in self.event_chat_messages if item.id == message.id), None)
            if previous is not None:
                if previous.post_id != post_id or previous.user_id != self.user.id or previous.text != message.text or previous.attachment != attachment:
                    from fastapi import HTTPException
                    raise HTTPException(status_code=409, detail="This message retry has different content.")
                return previous
            if claim is not None:
                claim(message.id, None)
            self.event_chat_messages.append(message)
            try:
                self._save_state()
            except Exception:
                # Do not expose an attachment from an undelivered message.
                # Keep its deterministic ledger claim so the same retry can
                # persist it safely after a transient filesystem failure.
                self.event_chat_messages.remove(message)
                raise
            return message

    def mark_event_chat_read(self, post_id: str, message_id: str) -> bool:
        if not self.can_access_event_chat(post_id):
            return False
        if self.postgres_social is not None:
            return self.postgres_social.mark_event_chat_read(self.user.id, post_id, message_id)
        with self._state_lock:
            message = next((m for m in self.event_chat_messages if m.post_id == post_id and m.id == message_id), None)
            if message is None:
                return False
            marker = (message.created_at, message.id)
            previous = self.event_chat_reads.get(self.user.id, {}).get(post_id)
            if previous is not None and previous >= marker:
                return True
            old_reads = {owner: dict(events) for owner, events in self.event_chat_reads.items()}
            old_notices = self.social_notifications
            read_ids = {m.id for m in self.event_chat_messages if m.post_id == post_id
                        and (m.created_at, m.id) <= marker}
            self.event_chat_reads.setdefault(self.user.id, {})[post_id] = marker
            self.social_notifications = [
                n.model_copy(update={"read_at": datetime.now(timezone.utc)})
                if n.recipient_user_id == self.user.id and n.type == "message" and n.post_id == post_id
                and n.source_message_id in read_ids and n.read_at is None else n
                for n in self.social_notifications
            ]
            try:
                self._save_state()
            except Exception:
                self.event_chat_reads, self.social_notifications = old_reads, old_notices
                raise
            return True

    def event_attachment_message_exists(self, post_id: str, message_id: str, attachment_id: str) -> bool:
        if not self.can_access_event_chat(post_id):
            return False
        if self.postgres_social is not None:
            return self.postgres_social.event_attachment_message_exists(post_id, message_id, attachment_id)
        return any(
            message.id == message_id and message.post_id == post_id
            and message.attachment is not None and message.attachment.id == attachment_id
            for message in self.event_chat_messages
        )

    def add_comment(
        self,
        *,
        post_id: str,
        comment_id: str,
        text: str,
        reply_to_comment_id: str | None,
    ) -> SocialEngagementState | None:
        post = self._get_engagement_post(post_id)
        if post is None:
            return None
        parent = None
        if reply_to_comment_id is not None:
            parent = self.get_comment(reply_to_comment_id)
            if (parent is None or parent.post_id != post_id
                    or self._social_interaction_blocked(parent.user_id)):
                return None
        comment = SocialComment(
            id=comment_id,
            post_id=post_id,
            user_id=self.user.id,
            author_name=self.user.display_name,
            author_handle=self.user.handle,
            author_avatar_url=self.user.avatar_url,
            author_premium=self.user.premium,
            text=text,
            reply_to_comment_id=reply_to_comment_id,
            created_at=datetime.now(timezone.utc),
        )
        notifications = self._comment_activity_notifications(post, comment, parent)
        if self.postgres_social is not None:
            self.postgres_social.save_comment(comment, notifications=notifications, activity=True)
            return self.social_engagement_state()
        with self._state_lock:
            previous = next((item for item in self.comments if item.id == comment_id), None)
            if previous is not None:
                if (previous.post_id != post_id or previous.user_id != self.user.id
                        or previous.text != text or previous.reply_to_comment_id != reply_to_comment_id):
                    from fastapi import HTTPException
                    raise HTTPException(409, "This comment retry has different content.")
                return self.social_engagement_state()
            original_comments = self.comments
            original_notifications = self.social_notifications
            self.comments = [*self.comments, comment]
            for notification in notifications:
                self._sync_local_activity_notification(notification, True)
            try:
                self._save_state()
            except Exception:
                self.comments = original_comments
                self.social_notifications = original_notifications
                raise
        return self.social_engagement_state()

    def _comment_activity_notifications(
        self, post: SocialPost, comment: SocialComment, parent: SocialComment | None,
    ) -> tuple[SocialNotification, ...]:
        recipients = {post.user_id: "comment"}
        if parent is not None:
            recipients[parent.user_id] = "reply"
        notifications = []
        for recipient, activity in recipients.items():
            if recipient == self.user.id or self._social_interaction_blocked(recipient):
                continue
            notifications.append(SocialNotification(
                id=f"notif_{activity}_{comment.id}_{recipient}",
                recipient_user_id=recipient,
                actor_user_id=self.user.id,
                actor_name=self.user.display_name or self.user.handle or "Someone",
                actor_handle=self.user.handle or None,
                actor_avatar_url=self.user.avatar_url,
                actor_premium=self.user.premium,
                type=activity,
                message="replied to your comment." if activity == "reply" else "commented on your post.",
                post_id=post.id,
                comment_id=comment.id,
                preview=comment.text,
                created_at=comment.created_at,
            ))
        return tuple(notifications)

    def delete_comment(self, comment_id: str) -> SocialEngagementState | None:
        comment = self.get_comment(comment_id)
        if comment is None:
            return None
        if comment.user_id != self.user.id:
            post = self.get_post(comment.post_id)
            if post is None or post.user_id != self.user.id:
                return None
        if self.postgres_social is not None:
            self.postgres_social.delete_comment_tree(comment_id)
            return self.social_engagement_state()
        with self._state_lock:
            removed = {comment_id}
            while True:
                descendants = {item.id for item in self.comments if item.reply_to_comment_id in removed}
                if descendants <= removed:
                    break
                removed.update(descendants)
            original_comments = self.comments
            original_notifications = self.social_notifications
            original_likes = self.liked_comment_ids.copy()
            self.comments = [item for item in self.comments if item.id not in removed]
            self.social_notifications = [item for item in self.social_notifications if item.comment_id not in removed]
            self.liked_comment_ids.difference_update(removed)
            try:
                self._save_state()
            except Exception:
                self.comments = original_comments
                self.social_notifications = original_notifications
                self.liked_comment_ids = original_likes
                raise
        return self.social_engagement_state()

    def set_comment_like(
        self,
        comment_id: str,
        liked: bool,
    ) -> SocialEngagementState | None:
        if self.get_comment(comment_id) is None:
            return None
        if self.postgres_social is not None:
            self.postgres_social.set_comment_like(self.user.id, comment_id, liked)
            return self.social_engagement_state()
        if liked:
            self.liked_comment_ids.add(comment_id)
        else:
            self.liked_comment_ids.discard(comment_id)
        self._save_state()
        return self.social_engagement_state()

    def get_post(self, post_id: str) -> SocialPost | None:
        if self.postgres_social is not None:
            return self.postgres_social.get_post(post_id)
        return next((post for post in self.posts if post.id == post_id), None)

    def get_visible_post(self, post_id: str, viewer_id: str) -> SocialPost | None:
        post = self.get_post(post_id)
        if post is None or post.user_id in self._blocked_user_ids_for(viewer_id):
            return None
        if post.visibility == "public" or post.user_id == viewer_id:
            return post
        following = (
            self.postgres_social.relationship_state(viewer_id)["followed_user_ids"]
            if self.postgres_social is not None else self.followed_user_ids
        )
        return post if post.user_id in following else None

    def update_post_media_dimensions(
        self, post_id: str, user_id: str, media_id: str, url: str,
        *, width: int, height: int,
    ) -> bool:
        if self.postgres_social is not None:
            return self.postgres_social.update_post_media_dimensions(
                post_id, user_id, media_id, url, width=width, height=height,
            )
        with self._state_lock:
            post = next((post for post in self.posts if post.id == post_id and post.user_id == user_id), None)
            if post is None:
                return False
            item = next((item for item in post.media if item.id == media_id and item.url == url), None)
            if item is None:
                return False
            previous = item.width, item.height, item.dimensions_verified
            item.width, item.height, item.dimensions_verified = width, height, True
            try:
                self._save_state()
            except Exception:
                item.width, item.height, item.dimensions_verified = previous
                raise
            return True

    def get_comment(self, comment_id: str) -> SocialComment | None:
        if self.postgres_social is not None:
            return self.postgres_social.get_comment(comment_id)
        return next(
            (comment for comment in self.comments if comment.id == comment_id),
            None,
        )

    def create_social_report(
        self,
        *,
        report_id: str,
        target_type: Literal["post", "profile", "comment", "message"],
        target_id: str,
        reason: str,
    ) -> SocialReport:
        report = SocialReport(
            id=report_id,
            reporter_user_id=self.user.id,
            target_type=target_type,
            target_id=target_id.strip(),
            reason=reason.strip()[:500],
            created_at=datetime.now(timezone.utc),
        )
        if self.postgres_social is not None:
            self.postgres_social.save_report(report)
            return report
        self.social_reports.insert(0, report)
        self._save_state()
        return report

    def list_social_reports(self, *, include_dismissed: bool = False) -> list[SocialReport]:
        if self.postgres_social is not None:
            return self.postgres_social.list_reports(include_dismissed=include_dismissed)
        return sorted(
            (
                report for report in self.social_reports
                if include_dismissed or report.status == "open"
            ),
            key=lambda report: report.created_at,
            reverse=True,
        )

    def set_social_report_status(
        self,
        report_id: str,
        status: Literal["open", "dismissed"],
        *,
        admin_user_id: str,
    ) -> SocialReport | None:
        if status not in {"open", "dismissed"}:
            raise ValueError("Unsupported report status.")
        if self.postgres_social is not None:
            return self.postgres_social.set_report_status(report_id, status, admin_user_id)
        with self._state_lock:
            report = next(
                (item for item in self.social_reports if item.id == report_id), None,
            )
            if report is None or report.status == status:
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
            original = self.social_reports
            self.social_reports = [updated if item.id == report_id else item for item in original]
            try:
                self._save_state()
            except Exception:
                self.social_reports = original
                raise
            return updated

    def _follow_notification(self, recipient_user_id: str) -> SocialNotification:
        return SocialNotification(
            id=f"notif_follow_{self.user.id}_{recipient_user_id}",
            recipient_user_id=recipient_user_id,
            actor_user_id=self.user.id,
            actor_name=self.user.display_name or self.user.handle or "Someone",
            actor_handle=self.user.handle or None,
            actor_avatar_url=self.user.avatar_url,
            actor_premium=self.user.premium,
            type="follow",
            message="started following you.",
            post_id=None,
            preview=None,
            created_at=datetime.now(timezone.utc),
        )

    def _save_social_notification(self, notification: SocialNotification) -> None:
        if notification.recipient_user_id == notification.actor_user_id:
            return
        if self.postgres_social is not None:
            self.postgres_social.save_notification(notification)
            return
        self.social_notifications = [
            item for item in self.social_notifications if item.id != notification.id
        ]
        self.social_notifications.insert(0, notification)

    def _delete_social_notification(self, notification_id: str) -> None:
        if self.postgres_social is not None:
            self.postgres_social.delete_notification(notification_id)
            return
        self.social_notifications = [
            item for item in self.social_notifications if item.id != notification_id
        ]

    def _sync_social_from_postgres(self) -> None:
        if self.postgres_social is None:
            return
        self.posts = self.postgres_social.list_posts(limit=500)
        self.comments = self.postgres_social.list_comments(limit=500)

    def _blocked_user_ids_for(self, user_id: str | None) -> set[str]:
        if user_id is None:
            return set()
        if self.postgres_social is not None:
            relationship_state = self.postgres_social.relationship_state(user_id)
            return {
                str(item).strip()
                for item in relationship_state.get("blocked_user_ids", [])
                if str(item).strip()
            }
        if user_id == self.user.id:
            return set(self.blocked_user_ids)
        return set()

    def _load_state(self) -> None:
        if not self.state_file.exists():
            return
        try:
            data = json.loads(self.state_file.read_text())
        except (OSError, json.JSONDecodeError):
            return

        receipts = data.get("billing_webhook_receipts")
        if isinstance(receipts, dict):
            self.billing_webhook_receipts = {
                key: value for key, value in receipts.items()
                if isinstance(key, str) and isinstance(value, str)
            }

        user_data = data.get("user")
        if isinstance(user_data, dict):
            merged = self.user.model_dump(mode="json")
            merged.update(user_data)
            self.user = User.model_validate(merged)
            self._repair_demo_user_profile()

        alerts_data = data.get("alerts")
        if isinstance(alerts_data, list):
            self.alerts = [Alert.model_validate(item) for item in alerts_data]

        posts_data = data.get("posts")
        if isinstance(posts_data, list):
            seed_posts = {post.id: post for post in self.posts}
            stored_posts = [
                SocialPost.model_validate(item)
                for item in posts_data
                if not is_demo_social_user_id(str(item.get("user_id", "")))
            ]
            merged_posts = {post.id: post for post in stored_posts}
            merged_posts.update(seed_posts)
            self.posts = list(merged_posts.values())
            self._sync_demo_user_post_snapshots()

        comments_data = data.get("comments")
        if isinstance(comments_data, list):
            seed_comments = {comment.id: comment for comment in self.comments}
            stored_comments = [
                SocialComment.model_validate(item)
                for item in comments_data
                if not is_demo_social_user_id(str(item.get("user_id", "")))
            ]
            merged_comments = {comment.id: comment for comment in stored_comments}
            merged_comments.update(seed_comments)
            self.comments = list(merged_comments.values())

        messages_data = data.get("event_chat_messages")
        if isinstance(messages_data, list):
            self.event_chat_messages = [
                EventChatMessage.model_validate(item) for item in messages_data
                if isinstance(item, dict) and self.get_post(str(item.get("post_id", ""))) is not None
            ]

        preferences_data = data.get("event_chat_preferences")
        if isinstance(preferences_data, dict):
            self.event_chat_preferences = {
                user_id: {
                    post_id: {"muted": preferences.get("muted") is True, "left": preferences.get("left") is True}
                    for post_id, preferences in events.items()
                    if isinstance(post_id, str) and isinstance(preferences, dict)
                    and self.get_post(post_id) is not None
                }
                for user_id, events in preferences_data.items()
                if isinstance(user_id, str) and isinstance(events, dict)
            }

        notifications_data = data.get("social_notifications")
        reads_data = data.get("event_chat_reads")
        if isinstance(reads_data, dict):
            self.event_chat_reads = {}
            for owner, events in reads_data.items():
                if not isinstance(owner, str) or not isinstance(events, dict):
                    continue
                for post_id, marker in events.items():
                    if not isinstance(marker, dict) or self.get_post(post_id) is None:
                        continue
                    try:
                        created = datetime.fromisoformat(marker["created_at"])
                        identifier = marker["message_id"]
                        if created.tzinfo is None or not isinstance(identifier, str):
                            continue
                    except (ValueError, TypeError, KeyError):
                        continue
                    self.event_chat_reads.setdefault(owner, {})[post_id] = (created, identifier)
        if isinstance(notifications_data, list):
            self.social_notifications = [
                SocialNotification.model_validate(item)
                for item in notifications_data
                if not is_demo_social_user_id(
                    str(item.get("actor_user_id", ""))
                )
            ]

        reports_data = data.get("social_reports")
        if isinstance(reports_data, list):
            self.social_reports = [
                SocialReport.model_validate(item)
                for item in reports_data
            ]

        engagement_data = data.get("social_engagement")
        if isinstance(engagement_data, dict):
            state = SocialEngagementState.model_validate(engagement_data)
            self.liked_post_ids = {
                post_id
                for post_id in state.liked_post_ids
                if self.get_post(post_id) is not None
            }
            if state.reposts:
                self.reposts = [
                    repost
                    for repost in state.reposts
                    if self.get_post(repost.post_id) is not None
                ]
            else:
                self.reposts = [
                    SocialRepost(
                        post_id=post_id,
                        created_at=(self.get_post(post_id) or self.posts[0]).created_at,
                    )
                    for post_id in dict.fromkeys(state.reposted_post_ids)
                    if self.get_post(post_id) is not None and self.posts
                ]
            comment_ids = {comment.id for comment in self.comments}
            self.liked_comment_ids = {
                comment_id
                for comment_id in state.liked_comment_ids
                if comment_id in comment_ids
            }
            self.rsvp_post_ids = {
                post_id
                for post_id in state.rsvp_post_ids
                if self.get_post(post_id) is not None
            }
            for post_id in self.rsvp_post_ids:
                self.rsvp_user_ids_by_post.setdefault(post_id, set()).add(
                    self.user.id
                )

        relationship_data = data.get("social_relationships")
        if isinstance(relationship_data, dict):
            followed_user_ids = relationship_data.get("followed_user_ids")
            if isinstance(followed_user_ids, list):
                self.followed_user_ids = {
                    str(user_id).strip()
                    for user_id in followed_user_ids
                    if str(user_id).strip()
                    and not is_demo_social_user_id(str(user_id).strip())
                }
            follower_user_ids = relationship_data.get("follower_user_ids")
            if isinstance(follower_user_ids, list):
                self.follower_user_ids = {
                    str(user_id).strip()
                    for user_id in follower_user_ids
                    if str(user_id).strip()
                    and not is_demo_social_user_id(str(user_id).strip())
                }
            blocked_user_ids = relationship_data.get("blocked_user_ids")
            if isinstance(blocked_user_ids, list):
                self.blocked_user_ids = {
                    str(user_id).strip()
                    for user_id in blocked_user_ids
                    if str(user_id).strip()
                    and not is_demo_social_user_id(str(user_id).strip())
                }

        emails = data.get("waitlist_emails")
        if isinstance(emails, list):
            self.waitlist_emails = [
                str(email).strip().lower()
                for email in emails
                if str(email).strip()
            ]

        verified_emails = data.get("verified_emails")
        if isinstance(verified_emails, list):
            self.verified_emails = {
                str(email).strip().lower()
                for email in verified_emails
                if str(email).strip()
            }

        password_reset_codes = data.get("password_reset_codes")
        if isinstance(password_reset_codes, dict):
            self.password_reset_codes = {
                str(email).strip().lower(): str(code)
                for email, code in password_reset_codes.items()
                if str(email).strip() and str(code).strip()
            }

        verification_codes = data.get("email_verification_codes")
        if isinstance(verification_codes, dict):
            self.email_verification_codes = {
                str(email).strip().lower(): code
                for email, code in verification_codes.items()
                if isinstance(code, str) and str(email).strip()
            }

        auth_accounts = data.get("auth_accounts")
        if isinstance(auth_accounts, dict):
            self.auth_accounts = {
                str(email).strip().lower(): account
                for email, account in auth_accounts.items()
                if isinstance(account, dict) and str(email).strip()
            }

        session_tokens = data.get("session_tokens")
        if isinstance(session_tokens, dict):
            self.session_tokens = {
                str(token_hash): str(email).strip().lower()
                for token_hash, email in session_tokens.items()
                if str(token_hash).strip() and str(email).strip()
            }

    def _repair_demo_user_profile(self) -> None:
        if self.user.id != "usr_demo":
            return
        if self.user.handle == "tytan":
            self.user.handle = "ty"
        if self.user.avatar_url is None:
            self.user.avatar_url = public_media_url("media_c19db8e5b6_thumb.jpg")

    def _sync_demo_user_post_snapshots(self) -> None:
        if self.user.id != "usr_demo":
            return
        for post in self.posts:
            if post.user_id == self.user.id:
                post.author_name = self.user.display_name
                post.author_handle = self.user.handle
                post.author_avatar_url = self.user.avatar_url
                post.author_premium = self.user.premium
        for comment in self.comments:
            if comment.user_id == self.user.id:
                comment.author_name = self.user.display_name
                comment.author_handle = self.user.handle
                comment.author_avatar_url = self.user.avatar_url
                comment.author_premium = self.user.premium

    def _save_state(self) -> None:
        with self._state_lock:
            self._write_state()

    def _write_state(self) -> None:
        self._repair_demo_user_profile()
        self._sync_demo_user_post_snapshots()
        # Auth mutations are persisted by their explicit owning operation.
        # An unrelated post/cache save must never write a stale User snapshot.
        payload = {
            "user": self.user.model_dump(mode="json"),
            "alerts": [alert.model_dump(mode="json") for alert in self.alerts],
            "posts": [post.model_dump(mode="json") for post in self.posts],
            "comments": [
                comment.model_dump(mode="json") for comment in self.comments
            ],
            "event_chat_messages": [message.model_dump(mode="json") for message in self.event_chat_messages],
            "event_chat_preferences": self.event_chat_preferences,
            "event_chat_reads": {
                owner: {post_id: {"created_at": marker[0].isoformat(), "message_id": marker[1]}
                        for post_id, marker in events.items()}
                for owner, events in self.event_chat_reads.items()
            },
            "social_notifications": [
                notification.model_dump(mode="json")
                for notification in self.social_notifications
            ],
            "social_reports": [
                report.model_dump(mode="json")
                for report in self.social_reports
            ],
            "social_engagement": self.social_engagement_state().model_dump(
                mode="json"
            ),
            "social_relationships": self.social_relationship_state(),
            "waitlist_emails": self.waitlist_emails,
            "verified_emails": sorted(self.verified_emails),
            "password_reset_codes": self.password_reset_codes,
            "email_verification_codes": self.email_verification_codes,
            "auth_accounts": self.auth_accounts,
            "billing_webhook_receipts": self.billing_webhook_receipts,
            "session_tokens": self.session_tokens,
        }
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps(payload, indent=2))

    def _can_access_live_forecast(self, spot_id: str) -> bool:
        return self._can_access_live_data(spot_id)

    def _featured_spot(self) -> Spot:
        if not self.user.premium and self.user.free_live_spot_id is not None:
            spot = self.get_spot(self.user.free_live_spot_id)
            if spot is not None:
                return spot
        return self.spots[0]

    def _can_access_live_data(self, spot_id: str) -> bool:
        return self.user.premium or self.user.free_live_spot_id == spot_id

    def _evaluate_alert(self, alert: Alert, *, snapshots: AlertForecastSnapshots | None = None) -> None:
        now = datetime.now(timezone.utc)
        previous_status = alert.status
        alert.last_evaluated_at = now

        if not alert.enabled:
            alert.status = "watching"
            if alert.pause_reason is None:
                alert.status_reason = "Alert is turned off."
            alert.next_check_at = now + timedelta(hours=4)
            return

        # All public mutations/listing reconcile the active cap atomically.
        # Keep this direct evaluation guard too: locked alerts must never make
        # even a cache-fill request to a paid forecast/tide provider.
        try:
            policy_user = self.user
        except AttributeError:
            policy_user = None
        if (policy_user is not None and alert.user_id == policy_user.id
                and not alert_policy.eligible(policy_user, alert.spot_id, {spot.id for spot in self.spots})):
            alert_policy.pause(alert, policy_user, "spot_access")
            return

        spot = self.get_spot(alert.spot_id)
        if spot is None:
            alert.status = "waiting"
            alert.status_reason = "Spot not found."
            alert.next_check_at = now + timedelta(hours=4)
            return

        unmet: list[str] = []
        waiting: list[str] = []
        forecast = None
        if alert.wave_enabled or alert.wind_enabled:
            # Hourly detail reuses the same shared marine/weather snapshot as
            # the daily cards: this does not introduce a new provider endpoint.
            # Today's maximum/mean cannot describe the hour an alert is for.
            detail = (self.get_detailed_forecast(alert.spot_id, snapshots=snapshots) if snapshots is not None
                      else self.get_detailed_forecast(alert.spot_id))
            forecast = current_alert_hour(
                detail, spot_id=spot.id, local_day=spot_local_date(spot),
                now=now, max_snapshot_age=FRESH_FORECAST_MAX_AGE,
            )

        if alert.wave_enabled:
            wave_value = forecast.wave_height_m if forecast is not None else None
            if wave_value is None or not math.isfinite(wave_value) or wave_value < 0:
                waiting.append("wave data")
            elif alert.min_wave_height_m is not None and wave_value < alert.min_wave_height_m:
                unmet.append(f"wave below {alert.min_wave_height_m}m")

        if alert.wind_enabled:
            wind_value = forecast.wind_kts if forecast is not None else None
            if wind_value is None or not math.isfinite(wind_value) or wind_value < 0:
                waiting.append("wind data")
            elif alert.max_wind_kts is not None and wind_value > alert.max_wind_kts:
                unmet.append(f"wind above {alert.max_wind_kts}kts")

        if alert.tide_enabled:
            tide = (self.get_tides(alert.spot_id, now.date(), snapshots=snapshots) if snapshots is not None
                    else self.get_tides(alert.spot_id, now.date()))
            if not tide.available or alert.tide_type is None or alert.tide_offset_hours is None:
                waiting.append("tide data")
            else:
                matching_events = [
                    event for event in tide.events if event.type == alert.tide_type
                ]
                if not matching_events:
                    waiting.append("tide events")
                else:
                    target_times = [
                        event.time + timedelta(hours=alert.tide_offset_hours)
                        for event in matching_events
                    ]
                    in_window = any(
                        abs((target - now).total_seconds()) <= 90 * 60
                        for target in target_times
                    )
                    if not in_window:
                        tide_label = "high tide" if alert.tide_type == "high" else "low tide"
                        offset = alert.tide_offset_hours
                        if offset == 0:
                            unmet.append(f"not at {tide_label}")
                        elif offset is not None and offset < 0:
                            unmet.append(f"not {abs(offset)}h before {tide_label}")
                        else:
                            unmet.append(f"not {abs(offset or 0)}h after {tide_label}")

        if not (alert.wave_enabled or alert.wind_enabled or alert.tide_enabled):
            waiting.append("an alert condition to be selected")

        if waiting:
            alert.status = "waiting"
            alert.status_reason = f"Waiting on {', '.join(waiting)}."
        elif unmet:
            alert.status = "watching"
            alert.status_reason = "Watching: " + " • ".join(unmet)
        else:
            alert.status = "triggered"
            alert.status_reason = (
                "Model forecast values match your alert settings at the last check. "
                "This is forecast guidance, not an observation or safety rating."
            )
            if previous_status != "triggered":
                alert.last_triggered_at = now

        alert.next_check_at = now + timedelta(hours=1 if alert.tide_enabled else 4)


def _hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        _PASSWORD_HASH_ITERATIONS,
    ).hex()
    return f"{_PASSWORD_HASH_ALGORITHM}${_PASSWORD_HASH_ITERATIONS}${salt}${digest}"


def _verify_password(password: str, password_hash: str) -> bool:
    try:
        algorithm, iterations, salt, expected_digest = password_hash.split("$", 3)
        if algorithm != _PASSWORD_HASH_ALGORITHM:
            return False
        actual_digest = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt.encode("utf-8"),
            int(iterations),
        ).hex()
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual_digest, expected_digest)


def _generate_verification_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


store = DemoStore()
