"""Explicit, fail-closed rollout scope for background surf push testing.

Provider/evaluation flags, verified sessions and all delivery budgets remain
independent requirements. Only an explicit ``public`` mode removes this scope.
No account ID is inferred from an email, handle or request body.
"""
from __future__ import annotations

import os
import re


_USER_ID = re.compile(r"[A-Za-z0-9_-]{1,160}\Z")


def allowed_user_ids() -> frozenset[str] | None:
    """None means explicit public rollout; an empty set always denies all."""
    mode = os.getenv("PUSH_ROLLOUT_MODE", "disabled").strip().lower()
    if mode == "public":
        return None
    if mode != "canary":
        return frozenset()
    raw = os.getenv("PUSH_CANARY_USER_IDS", "")
    if not raw or len(raw) > 2048:
        return frozenset()
    values = raw.split(",")
    if not 1 <= len(values) <= 10:
        return frozenset()
    identifiers = [value.strip() for value in values]
    if any(not _USER_ID.fullmatch(value) for value in identifiers):
        return frozenset()
    return frozenset(identifiers)


def allows_user(user_id: str) -> bool:
    if not isinstance(user_id, str) or not _USER_ID.fullmatch(user_id):
        return False
    allowed = allowed_user_ids()
    return allowed is None or user_id in allowed


def allows_canary_user(user_id: str) -> bool:
    """A public rollout never grants access to the operator's test workflow."""
    if not isinstance(user_id, str) or not _USER_ID.fullmatch(user_id):
        return False
    allowed = allowed_user_ids()
    return allowed is not None and user_id in allowed
