from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import os
import secrets
from typing import Any, Callable

from app.core.models import User


@dataclass(frozen=True)
class AuthSnapshot:
    auth_accounts: dict[str, dict[str, object]]
    session_tokens: dict[str, str]
    verified_emails: set[str]
    email_verification_codes: dict[str, str]
    password_reset_codes: dict[str, str]


class PostgresAuthRepository:
    _SESSION_MAX_AGE = timedelta(days=180)
    _EMAIL_VERIFICATION_MAX_AGE = timedelta(hours=24)
    _PASSWORD_RESET_MAX_AGE = timedelta(minutes=30)
    PROFILE_FIELDS = frozenset({
        "display_name", "handle", "bio", "surf_skill", "avatar_url", "cover_url",
        "home_region", "locale", "favorite_spot_ids", "free_live_spot_id",
        "free_live_spot_changed_at",
    })

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url
        self._ensure_schema()

    @classmethod
    def from_env(cls) -> "PostgresAuthRepository | None":
        database_url = os.getenv("DATABASE_URL", "").strip()
        if not database_url:
            return None
        return cls(database_url)

    def bootstrap_from_state(
        self,
        *,
        auth_accounts: dict[str, dict[str, object]],
        session_tokens: dict[str, str],
        verified_emails: set[str],
        email_verification_codes: dict[str, str],
        password_reset_codes: dict[str, str],
    ) -> None:
        if self.account_count() > 0:
            return
        for email, account in auth_accounts.items():
            user = account.get("user")
            password_hash = str(account.get("password_hash", ""))
            if not isinstance(user, dict) or not password_hash:
                continue
            self.create_account(email, password_hash, user)
        migrated_emails = {
            email
            for email in auth_accounts
            if self.get_account(email) is not None
        }
        for token_hash, email in session_tokens.items():
            if _normalize_email(email) in migrated_emails:
                self.create_session_hash(token_hash, email)
        for email in verified_emails:
            if _normalize_email(email) in migrated_emails:
                self.set_verified_email(email)
        for email, code in email_verification_codes.items():
            if _normalize_email(email) in migrated_emails:
                self.set_email_verification_code(email, code)
        for email, code in password_reset_codes.items():
            if _normalize_email(email) in migrated_emails:
                self.set_password_reset_code(email, code)

    def snapshot(self) -> AuthSnapshot:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT email, password_hash, user_payload, google_subject FROM auth_accounts"
            ).fetchall()
            accounts = {
                row["email"]: {
                    "password_hash": row["password_hash"],
                    "user": dict(row["user_payload"]),
                    "google_subject": row["google_subject"],
                }
                for row in rows
            }
            token_rows = connection.execute(
                "SELECT token_hash, email FROM auth_session_tokens"
            ).fetchall()
            verified_rows = connection.execute(
                "SELECT email FROM auth_verified_emails"
            ).fetchall()
            verification_rows = connection.execute(
                "SELECT email, code FROM auth_email_verification_codes"
            ).fetchall()
            reset_rows = connection.execute(
                "SELECT email, code FROM auth_password_reset_codes"
            ).fetchall()
        return AuthSnapshot(
            auth_accounts=accounts,
            session_tokens={
                row["token_hash"]: row["email"]
                for row in token_rows
            },
            verified_emails={row["email"] for row in verified_rows},
            email_verification_codes={
                row["email"]: row["code"]
                for row in verification_rows
            },
            password_reset_codes={
                row["email"]: row["code"]
                for row in reset_rows
            },
        )

    def account_count(self) -> int:
        with self._connect() as connection:
            row = connection.execute("SELECT COUNT(*) AS count FROM auth_accounts").fetchone()
        return int(row["count"])

    def ping(self) -> bool:
        """Return whether the configured database can answer a minimal query."""
        with self._connect() as connection:
            row = connection.execute("SELECT 1 AS healthy").fetchone()
        return bool(row and row["healthy"] == 1)

    def get_account(self, email: str) -> dict[str, object] | None:
        normalized_email = _normalize_email(email)
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT password_hash, user_payload, google_subject
                FROM auth_accounts
                WHERE email = %s
                """,
                (normalized_email,),
            ).fetchone()
        if row is None:
            return None
        return {
            "password_hash": row["password_hash"],
            "user": dict(row["user_payload"]),
            "google_subject": row["google_subject"],
        }

    def resolve_google_account(self, subject: str, email: str, authoritative: bool,
                               new_user: User, *, allow_signup: bool = True) -> dict[str, object]:
        """Create/link atomically; never replace an existing profile or password."""
        with self._connect() as connection, connection.transaction():
            connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ("google:" + subject,))
            connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ("email:" + email,))
            row = connection.execute(
                "SELECT email, password_hash, user_payload, google_subject FROM auth_accounts WHERE google_subject = %s FOR UPDATE",
                (subject,),
            ).fetchone()
            if row is None:
                inserted = connection.execute(
                    """INSERT INTO auth_accounts (email, password_hash, user_payload, google_subject)
                       VALUES (%s, %s, %s, %s) ON CONFLICT (email) DO NOTHING RETURNING email""",
                    (email, "!google-only", self._jsonb(new_user.model_dump(mode="json")), subject),
                ).fetchone() if allow_signup else None
                row = connection.execute(
                    "SELECT email, password_hash, user_payload, google_subject FROM auth_accounts WHERE email = %s FOR UPDATE", (email,),
                ).fetchone()
                if row is None:
                    raise ValueError("No TYDES account exists for this Google email. Choose Sign up to create one, or use your existing account's Google email.")
                if not inserted:
                    if row["user_payload"].get("banned"):
                        raise ValueError("This account has been suspended.")
                    if row["google_subject"] not in {None, subject}:
                        raise ValueError("This TYDES account is already connected to a different Google account.")
                    verified = bool(row["user_payload"].get("email_verified")) or connection.execute(
                        "SELECT 1 FROM auth_verified_emails WHERE email = %s", (email,),
                    ).fetchone() is not None
                    if not authoritative or not verified:
                        raise ValueError("For security, sign in with email and password and verify your existing TYDES email before connecting Google.")
                    connection.execute("UPDATE auth_accounts SET google_subject = %s WHERE email = %s", (subject, email))
            if row["user_payload"].get("banned"):
                raise ValueError("This account has been suspended.")
            if row["user_payload"].get("email_verified"):
                connection.execute("INSERT INTO auth_verified_emails (email) VALUES (%s) ON CONFLICT DO NOTHING", (row["email"],))
        return {"password_hash": row["password_hash"], "user": dict(row["user_payload"]), "google_subject": subject}

    def create_google_challenge(self, challenge_id: str, value: dict) -> None:
        with self._connect() as connection:
            connection.execute("DELETE FROM auth_google_challenges WHERE expires_at <= NOW()")
            connection.execute(
                "INSERT INTO auth_google_challenges (id, nonce, verifier_hash, expires_at) VALUES (%s, %s, %s, %s)",
                (challenge_id, value["nonce"], value["verifier_hash"], value["expires_at"]),
            )

    def get_google_challenge(self, challenge_id: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute("SELECT nonce, verifier_hash, expires_at FROM auth_google_challenges WHERE id = %s AND expires_at > NOW()", (challenge_id,)).fetchone()
        return dict(row) if row else None

    def consume_google_challenge(self, challenge_id: str, proof: str) -> bool:
        with self._connect() as connection:
            row = connection.execute("DELETE FROM auth_google_challenges WHERE id = %s AND verifier_hash = %s AND expires_at > NOW() RETURNING id", (challenge_id, proof)).fetchone()
        return row is not None

    def get_user_by_id(self, user_id: str) -> User | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT user_payload FROM auth_accounts WHERE user_payload->>'id' = %s",
                (user_id,),
            ).fetchone()
        return User.model_validate(dict(row["user_payload"])) if row else None

    def update_subscription_fields(
        self, user_id: str, subscription, *, email_override: bool
    ) -> User | None:
        now = datetime.now(timezone.utc)
        fields = {
            "subscription_active": subscription.active,
            "subscription_expires_at": subscription.expires_at.isoformat() if subscription.expires_at else None,
            "subscription_checked_at": now.isoformat(),
            "subscription_management_url": subscription.management_url,
        }
        # Patch billing fields atomically: a callback must not overwrite a
        # concurrent profile edit, ban, or complimentary Premium grant.
        with self._connect() as connection:
            row = connection.execute(
                """
                UPDATE auth_accounts
                SET user_payload = user_payload || %s || jsonb_build_object(
                    'premium', (%s OR %s OR coalesce((user_payload->>'admin_premium')::boolean, FALSE)),
                    'ads_enabled', NOT (%s OR %s OR coalesce((user_payload->>'admin_premium')::boolean, FALSE))
                ), updated_at = NOW()
                WHERE user_payload->>'id' = %s
                RETURNING user_payload
                """,
                (self._jsonb(fields), subscription.active, email_override,
                 subscription.active, email_override, user_id),
            ).fetchone()
        return User.model_validate(dict(row["user_payload"])) if row else None

    def billing_event_completed(self, event_id: str) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT 1 FROM billing_webhook_receipts WHERE event_id = %s",
                (event_id,),
            ).fetchone()
        return row is not None

    def complete_billing_event(self, event_id: str) -> None:
        # Store only the event identity, never the raw customer/payment payload.
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO billing_webhook_receipts (event_id) VALUES (%s) ON CONFLICT DO NOTHING",
                (event_id,),
            )
            connection.execute(
                "DELETE FROM billing_webhook_receipts WHERE completed_at < NOW() - INTERVAL '90 days'"
            )

    def create_account(
        self,
        email: str,
        password_hash: str,
        user_payload: dict[str, Any],
    ) -> bool:
        normalized_email = _normalize_email(email)
        with self._connect() as connection:
            inserted = connection.execute(
                """
                INSERT INTO auth_accounts (email, password_hash, user_payload)
                VALUES (%s, %s, %s)
                ON CONFLICT (email) DO NOTHING
                RETURNING email
                """,
                (normalized_email, password_hash, self._jsonb(user_payload)),
            ).fetchone()
        return inserted is not None

    def discard_unverified_signup(self, email: str, user_id: str) -> bool:
        """Roll back only this newly claimed identity, never another signup."""
        with self._connect() as connection:
            row = connection.execute(
                """DELETE FROM auth_accounts WHERE email=%s
                   AND user_payload->>'id'=%s
                   AND NOT coalesce((user_payload->>'email_verified')::boolean,FALSE)
                   RETURNING email""",
                (_normalize_email(email), user_id),
            ).fetchone()
        return row is not None

    def save_account_user(
        self, email: str, user_payload: dict[str, Any], *, fields: set[str] | frozenset[str] | None = None,
    ) -> User | None:
        """Patch only the ordinary fields owned by the operation.

        Authentication, verification, bans and billing fields never come from a
        request-start User snapshot. A recreated email has a different immutable
        user ID and cannot be overwritten by an old in-flight request either.
        """
        normalized_email = _normalize_email(email)
        selected = self.PROFILE_FIELDS if fields is None else frozenset(fields)
        if not selected <= self.PROFILE_FIELDS:
            raise ValueError("Protected account fields require their owning operation.")
        changes = {field: user_payload[field] for field in selected if field in user_payload}
        with self._connect() as connection:
            row = connection.execute(
                """
                UPDATE auth_accounts
                SET user_payload = user_payload || %s, updated_at = NOW()
                WHERE email = %s AND user_payload->>'id' = %s
                RETURNING user_payload
                """,
                (self._jsonb(changes), normalized_email, user_payload["id"]),
            ).fetchone()
        return User.model_validate(dict(row["user_payload"])) if row else None

    def mutate_current_user(self, user_id: str, mutation: Callable[[User], None]) -> User | None:
        """Own a fresh row for one server-defined operation, not a stale model."""
        with self._connect() as connection, connection.transaction():
            row = connection.execute(
                "SELECT email,user_payload FROM auth_accounts WHERE user_payload->>'id'=%s FOR UPDATE",
                (user_id,),
            ).fetchone()
            if row is None:
                return None
            user = User.model_validate(dict(row["user_payload"]))
            mutation(user)
            connection.execute(
                "UPDATE auth_accounts SET user_payload=%s,updated_at=NOW() WHERE email=%s AND user_payload->>'id'=%s",
                (self._jsonb(user.model_dump(mode="json")), row["email"], user_id),
            )
            return user

    def refresh_access_fields(self, user_id: str, *, email_override: bool) -> User | None:
        def refresh(user: User) -> None:
            paid = user.subscription_active
            if paid is None:
                paid = user.premium
            elif user.subscription_expires_at is not None and user.subscription_expires_at <= datetime.now(timezone.utc):
                paid = False
            user.premium = bool(paid or user.admin_premium or email_override)
            user.ads_enabled = not user.premium
        return self.mutate_current_user(user_id, refresh)

    def update_admin_access(
        self, user_id: str, *, premium: bool | None, banned: bool | None, email_override: bool,
    ) -> User | None:
        with self._connect() as connection, connection.transaction():
            row = connection.execute(
                "SELECT email,user_payload FROM auth_accounts WHERE user_payload->>'id'=%s FOR UPDATE",
                (user_id,),
            ).fetchone()
            if row is None:
                return None
            user = User.model_validate(dict(row["user_payload"]))
            if premium is not None:
                user.admin_premium = premium
            if banned is not None:
                user.banned = banned
            paid = user.subscription_active is True and (
                user.subscription_expires_at is None or user.subscription_expires_at > datetime.now(timezone.utc)
            )
            user.premium = bool(user.admin_premium or paid or email_override)
            user.ads_enabled = not user.premium
            connection.execute(
                "UPDATE auth_accounts SET user_payload=%s,updated_at=NOW() WHERE email=%s AND user_payload->>'id'=%s",
                (self._jsonb(user.model_dump(mode="json")), row["email"], user_id),
            )
            if banned:
                connection.execute("DELETE FROM auth_session_tokens WHERE email=%s", (row["email"],))
            return user

    def reset_password_and_replace_sessions(
        self, email: str, code: str, password_hash: str, token_hash: str,
    ) -> User:
        normalized_email = _normalize_email(email)
        cutoff = datetime.now(timezone.utc) - self._PASSWORD_RESET_MAX_AGE
        with self._connect() as connection, connection.transaction():
            row = connection.execute(
                "SELECT user_payload FROM auth_accounts WHERE email=%s FOR UPDATE", (normalized_email,),
            ).fetchone()
            if row is None:
                raise ValueError("Invalid or expired password reset code.")
            proof = connection.execute(
                "SELECT code FROM auth_password_reset_codes WHERE email=%s AND created_at >= %s FOR UPDATE",
                (normalized_email, cutoff),
            ).fetchone()
            if proof is None or not secrets.compare_digest(str(proof["code"]).encode(), code.strip().encode()):
                raise ValueError("Invalid or expired password reset code.")
            user = User.model_validate(dict(row["user_payload"]))
            if user.banned:
                raise ValueError("This account has been suspended.")
            connection.execute("UPDATE auth_accounts SET password_hash=%s,updated_at=NOW() WHERE email=%s", (password_hash, normalized_email))
            connection.execute("DELETE FROM auth_password_reset_codes WHERE email=%s", (normalized_email,))
            connection.execute("DELETE FROM auth_session_tokens WHERE email=%s", (normalized_email,))
            connection.execute("INSERT INTO auth_session_tokens(token_hash,email) VALUES(%s,%s)", (token_hash, normalized_email))
            return user

    def update_password(self, email: str, password_hash: str) -> None:
        normalized_email = _normalize_email(email)
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE auth_accounts
                SET password_hash = %s, updated_at = NOW()
                WHERE email = %s
                """,
                (password_hash, normalized_email),
            )

    def delete_account(self, email: str) -> None:
        normalized_email = _normalize_email(email)
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM auth_accounts WHERE email = %s",
                (normalized_email,),
            )

    def handle_exists(self, handle: str, current_user_id: str) -> bool:
        normalized_handle = handle.strip().lower().lstrip("@")
        if not normalized_handle:
            return False
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT EXISTS (
                    SELECT 1
                    FROM auth_accounts
                    WHERE lower(coalesce(user_payload->>'handle', '')) = %s
                      AND coalesce(user_payload->>'id', '') <> %s
                ) AS exists
                """,
                (normalized_handle, current_user_id),
            ).fetchone()
        return bool(row["exists"])

    def list_account_users(self, limit: int = 100) -> list[tuple[str, User]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT email, user_payload FROM auth_accounts
                ORDER BY created_at DESC
                LIMIT %s
                """,
                (max(1, min(limit, 200)),),
            ).fetchall()
        users: list[tuple[str, User]] = []
        for row in rows:
            try:
                user = User.model_validate(dict(row["user_payload"]))
            except ValueError:
                continue
            users.append((str(row["email"]), user))
        return users

    def create_session_hash(
        self, token_hash: str, email: str, *, expected_user_id: str | None = None,
        expected_password_hash: str | None = None,
    ) -> bool:
        normalized_email = _normalize_email(email)
        cutoff = datetime.now(timezone.utc) - self._SESSION_MAX_AGE
        with self._connect() as connection, connection.transaction():
            # Serialize issuance with reset/ban. Checking only at password
            # verification time would let a delayed old-password login create
            # a new session after reset has revoked the previous sessions.
            current = connection.execute(
                "SELECT password_hash,user_payload FROM auth_accounts WHERE email=%s FOR UPDATE",
                (normalized_email,),
            ).fetchone()
            if current is None:
                return False
            if expected_password_hash is not None and not secrets.compare_digest(
                str(current["password_hash"]), expected_password_hash,
            ):
                return False
            inserted = connection.execute(
                """
                INSERT INTO auth_session_tokens (token_hash, email)
                SELECT %s, email FROM auth_accounts
                WHERE email=%s AND NOT coalesce((user_payload->>'banned')::boolean,FALSE)
                  AND (%s::text IS NULL OR user_payload->>'id'=%s)
                ON CONFLICT (token_hash) DO UPDATE
                SET email = EXCLUDED.email, created_at = NOW()
                RETURNING token_hash
                """,
                (token_hash, normalized_email, expected_user_id, expected_user_id),
            ).fetchone()
            if inserted is None:
                return False
            connection.execute(
                "DELETE FROM auth_session_tokens WHERE created_at < %s",
                (cutoff,),
            )
            connection.execute(
                """
                DELETE FROM auth_session_tokens
                WHERE token_hash IN (
                    SELECT token_hash FROM auth_session_tokens
                    WHERE email = %s
                    ORDER BY created_at DESC
                    OFFSET 10
                )
                """,
                (normalized_email,),
            )
        return True

    def get_session_email(self, token_hash: str) -> str | None:
        cutoff = datetime.now(timezone.utc) - self._SESSION_MAX_AGE
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT email FROM auth_session_tokens
                WHERE token_hash = %s AND created_at >= %s
                """,
                (token_hash, cutoff),
            ).fetchone()
            if row is None:
                connection.execute(
                    "DELETE FROM auth_session_tokens WHERE token_hash = %s",
                    (token_hash,),
                )
        if row is None:
            return None
        return str(row["email"])

    def get_session_account(
        self, token_hash: str,
    ) -> tuple[str, dict[str, object]] | None:
        """Read a live session and its current account in one database round trip.

        This is a fresh indexed join on every request, not an authorization
        cache. A changed ban, verification flag or entitlement is therefore
        visible on the very next resolution of the same token.
        """
        cutoff = datetime.now(timezone.utc) - self._SESSION_MAX_AGE
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT account.email, account.password_hash,
                       account.user_payload, account.google_subject
                FROM auth_session_tokens AS session
                JOIN auth_accounts AS account ON account.email = session.email
                WHERE session.token_hash = %s AND session.created_at >= %s
                """,
                (token_hash, cutoff),
            ).fetchone()
            if row is None:
                # Keep expiry cleanup on this connection. Restrict the delete
                # so a concurrent renewed session cannot be removed after the
                # lookup's snapshot found the old session expired.
                connection.execute(
                    """
                    DELETE FROM auth_session_tokens
                    WHERE token_hash = %s AND created_at < %s
                    """,
                    (token_hash, cutoff),
                )
        if row is None:
            return None
        return str(row["email"]), {
            "password_hash": row["password_hash"],
            "user": dict(row["user_payload"]),
            "google_subject": row["google_subject"],
        }

    def delete_sessions_for_email(self, email: str) -> None:
        normalized_email = _normalize_email(email)
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM auth_session_tokens WHERE email = %s",
                (normalized_email,),
            )

    def set_verified_email(self, email: str) -> None:
        normalized_email = _normalize_email(email)
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO auth_verified_emails (email)
                VALUES (%s)
                ON CONFLICT (email) DO NOTHING
                """,
                (normalized_email,),
            )

    def delete_verified_email(self, email: str) -> None:
        normalized_email = _normalize_email(email)
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM auth_verified_emails WHERE email = %s",
                (normalized_email,),
            )

    def is_verified_email(self, email: str) -> bool:
        normalized_email = _normalize_email(email)
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT EXISTS (
                    SELECT 1 FROM auth_verified_emails WHERE email = %s
                ) AS exists
                """,
                (normalized_email,),
            ).fetchone()
        return bool(row["exists"])

    def set_email_verification_code(self, email: str, code: str) -> None:
        self._upsert_code("auth_email_verification_codes", email, code)

    def get_email_verification_code(self, email: str) -> str | None:
        return self._get_code(
            "auth_email_verification_codes",
            email,
            self._EMAIL_VERIFICATION_MAX_AGE,
        )

    def delete_email_verification_code(self, email: str) -> None:
        self._delete_code("auth_email_verification_codes", email)

    def verify_current_account_email(self, user_id: str, email: str, code: str) -> User:
        """Consume a current-account proof and verify that same identity atomically."""
        from app.core.current_email_verification import matches_current_email_proof
        normalized_email = _normalize_email(email)
        with self._connect() as connection, connection.transaction():
            row = connection.execute(
                "SELECT user_payload FROM auth_accounts WHERE email=%s FOR UPDATE",
                (normalized_email,),
            ).fetchone()
            if row is None:
                raise ValueError("Your account is unavailable. Sign in again.")
            user = User.model_validate(dict(row["user_payload"]))
            if user.id != user_id or user.email.strip().lower() != normalized_email or user.banned:
                raise ValueError("Your account is unavailable. Sign in again.")
            if user.email_verified:
                return user
            proof = connection.execute(
                "SELECT code FROM auth_email_verification_codes WHERE email=%s FOR UPDATE",
                (normalized_email,),
            ).fetchone()
            if proof is None or not matches_current_email_proof(proof["code"], user.id, normalized_email, code):
                raise ValueError("Invalid or expired verification code. Request a new code.")
            user.email_verified = True
            connection.execute(
                "UPDATE auth_accounts SET user_payload=%s, updated_at=NOW() WHERE email=%s",
                (self._jsonb(user.model_dump(mode="json")), normalized_email),
            )
            connection.execute(
                "INSERT INTO auth_verified_emails(email) VALUES(%s) ON CONFLICT DO NOTHING",
                (normalized_email,),
            )
            connection.execute("DELETE FROM auth_email_verification_codes WHERE email=%s", (normalized_email,))
            return user

    def set_password_reset_code(self, email: str, code: str) -> None:
        self._upsert_code("auth_password_reset_codes", email, code)

    def get_password_reset_code(self, email: str) -> str | None:
        return self._get_code(
            "auth_password_reset_codes",
            email,
            self._PASSWORD_RESET_MAX_AGE,
        )

    def delete_password_reset_code(self, email: str) -> None:
        self._delete_code("auth_password_reset_codes", email)

    def _upsert_code(self, table: str, email: str, code: str) -> None:
        normalized_email = _normalize_email(email)
        with self._connect() as connection:
            connection.execute(
                f"""
                INSERT INTO {table} (email, code)
                VALUES (%s, %s)
                ON CONFLICT (email) DO UPDATE
                SET code = EXCLUDED.code, created_at = NOW()
                """,
                (normalized_email, code),
            )

    def _get_code(
        self,
        table: str,
        email: str,
        max_age: timedelta,
    ) -> str | None:
        normalized_email = _normalize_email(email)
        cutoff = datetime.now(timezone.utc) - max_age
        with self._connect() as connection:
            row = connection.execute(
                f"SELECT code FROM {table} WHERE email = %s AND created_at >= %s",
                (normalized_email, cutoff),
            ).fetchone()
            if row is None:
                connection.execute(
                    f"DELETE FROM {table} WHERE email = %s AND created_at < %s",
                    (normalized_email, cutoff),
                )
        if row is None:
            return None
        return str(row["code"])

    def _delete_code(self, table: str, email: str) -> None:
        normalized_email = _normalize_email(email)
        with self._connect() as connection:
            connection.execute(
                f"DELETE FROM {table} WHERE email = %s",
                (normalized_email,),
            )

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
                CREATE TABLE IF NOT EXISTS billing_webhook_receipts (
                    event_id TEXT PRIMARY KEY,
                    completed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS auth_accounts (
                    email TEXT PRIMARY KEY,
                    password_hash TEXT NOT NULL,
                    user_payload JSONB NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            connection.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS auth_accounts_handle_unique
                ON auth_accounts (lower(user_payload->>'handle'))
                WHERE coalesce(user_payload->>'handle', '') <> ''
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS auth_accounts_user_id_idx ON auth_accounts ((user_payload->>'id'))"
            )
            connection.execute("ALTER TABLE auth_accounts ADD COLUMN IF NOT EXISTS google_subject TEXT")
            connection.execute("CREATE UNIQUE INDEX IF NOT EXISTS auth_accounts_google_subject_unique ON auth_accounts (google_subject) WHERE google_subject IS NOT NULL")
            connection.execute("""CREATE TABLE IF NOT EXISTS auth_google_challenges (
                id TEXT PRIMARY KEY, nonce TEXT NOT NULL, verifier_hash TEXT NOT NULL,
                expires_at TIMESTAMPTZ NOT NULL)""")
            connection.execute("CREATE INDEX IF NOT EXISTS auth_google_challenges_expiry ON auth_google_challenges (expires_at)")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS auth_session_tokens (
                    token_hash TEXT PRIMARY KEY,
                    email TEXT NOT NULL REFERENCES auth_accounts(email) ON DELETE CASCADE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS auth_session_tokens_created_idx
                ON auth_session_tokens (created_at)
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS auth_verified_emails (
                    email TEXT PRIMARY KEY REFERENCES auth_accounts(email) ON DELETE CASCADE,
                    verified_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            self._create_code_table(connection, "auth_email_verification_codes")
            self._create_code_table(connection, "auth_password_reset_codes")

    def _create_code_table(self, connection, table: str) -> None:
        connection.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {table} (
                email TEXT PRIMARY KEY REFERENCES auth_accounts(email) ON DELETE CASCADE,
                code TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )


def _normalize_email(email: str) -> str:
    return email.strip().lower()
