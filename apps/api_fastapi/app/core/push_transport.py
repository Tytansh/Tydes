"""Fixed-destination, bounded push transports. Never log capability endpoints/keys.

Provider acceptance is not device delivery. Neither transport is called unless
the separate durable sender has been explicitly enabled by the operator.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import ipaddress
import json
import logging
import os
import re
import socket
import threading
import time
from urllib.parse import urlsplit, urlunsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils

WEB_PUSH_HOSTS = frozenset({"fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com"})
SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,160}\Z")
INSTALL_ID = re.compile(r"[A-Za-z0-9_-]{16,128}\Z")
_push_logging = ContextVar("tydes_push_logging", default=False)
_transport_log_prefixes = ("httpx", "httpcore", "urllib3", "hpack")


class _PushRoutingLogFilter(logging.Filter):
    def filter(self, record):
        # HTTPX INFO logs include the APNs device-token path. HTTP/2/urllib3
        # DEBUG can include capabilities/authorization headers. Suppress only
        # these libraries in this thread/context's push operation; retain other
        # requests' diagnostics and our own fixed, sanitized outcome metrics.
        return not (_push_logging.get() and any(
            record.name == prefix or record.name.startswith(prefix + ".")
            for prefix in _transport_log_prefixes
        ))


_routing_log_filter = _PushRoutingLogFilter()
_routing_log_filter_lock = threading.Lock()


@contextmanager
def _private_transport_logging():
    with _routing_log_filter_lock:
        names = set(_transport_log_prefixes)
        names.update(name for name in list(logging.root.manager.loggerDict)
                     if any(name.startswith(prefix + ".") for prefix in _transport_log_prefixes))
        for name in names:
            logging.getLogger(name).addFilter(_routing_log_filter)
        # Handler filters also cover a lazily imported child logger (for
        # example HTTP/2's hpack codec) created after entering this context.
        for handler in logging.getLogger().handlers:
            handler.addFilter(_routing_log_filter)
    token = _push_logging.set(True)
    try:
        yield
    finally:
        _push_logging.reset(token)


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def decode_key(value: str, length: int) -> bytes:
    if (not isinstance(value, str) or not (length * 8 + 5) // 6 <= len(value) <= 4 * ((length + 2) // 3) + 2
            or not re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", value)):
        raise ValueError("Invalid push key")
    try:
        decoded = base64.b64decode(value.rstrip("=") + "=" * (-len(value.rstrip("=")) % 4), altchars=b"-_", validate=True)
    except Exception:
        raise ValueError("Invalid push key") from None
    if len(decoded) != length:
        raise ValueError("Invalid push key")
    return decoded


def validate_endpoint(value: str, *, resolve: bool = False) -> str:
    if not isinstance(value, str) or not 20 <= len(value) <= 2048 or any(ord(c) <= 32 or ord(c) >= 127 for c in value):
        raise ValueError("Unsupported push endpoint")
    try:
        url = urlsplit(value)
        valid = (url.scheme == "https" and url.hostname in WEB_PUSH_HOSTS and url.port in {None, 443}
                 and url.username is None and url.password is None and not url.fragment and len(url.path) >= 8)
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("Unsupported push endpoint")
    if resolve:
        try:
            addresses = socket.getaddrinfo(url.hostname, 443, type=socket.SOCK_STREAM)
            if not addresses or any(not ipaddress.ip_address(row[4][0]).is_global for row in addresses):
                raise ValueError()
        except Exception:
            raise ValueError("Push service temporarily unavailable") from None
    # Browser spelling aliases must not evade the device-fingerprint limit.
    # Preserve the opaque path/query, but normalize host/scheme/default port.
    return urlunsplit(("https", url.hostname, url.path, url.query, ""))


def validate_web_subscription(value: dict) -> dict:
    if not isinstance(value, dict) or set(value) - {"endpoint", "keys", "expirationTime"}:
        raise ValueError("Invalid push subscription")
    endpoint = validate_endpoint(value.get("endpoint"))
    keys = value.get("keys")
    if not isinstance(keys, dict) or set(keys) != {"p256dh", "auth"}:
        raise ValueError("Invalid push keys")
    point = decode_key(keys["p256dh"], 65)
    try:
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), point)
    except Exception:
        raise ValueError("Invalid push key") from None
    auth = decode_key(keys["auth"], 16)
    return {"endpoint": endpoint, "keys": {"p256dh": b64url(point), "auth": b64url(auth)}}


def validate_apns_token(token: str, environment: str) -> str:
    if environment not in {"sandbox", "production"} or not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32,512}", token) or len(token) % 2:
        raise ValueError("Invalid device registration")
    return token


def _private_p256(name: str):
    value = os.getenv(name, "").replace("\\n", "\n").strip()
    if not value:
        raise ValueError("Not configured")
    key = serialization.load_pem_private_key(value.encode(), password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
        raise ValueError("Not configured")
    return key


def web_configuration() -> tuple[bool, str | None]:
    try:
        private = _private_p256("PUSH_VAPID_PRIVATE_KEY")
        public = b64url(private.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))
        if public != b64url(decode_key(os.getenv("PUSH_VAPID_PUBLIC_KEY", ""), 65)):
            return False, None
        subject = os.getenv("PUSH_VAPID_SUBJECT", "")
        if not re.fullmatch(r"mailto:[^\s@]+@[^\s@]+\.[^\s@]+", subject):
            return False, None
        return True, public
    except Exception:
        return False, None


def apns_configuration() -> bool:
    try:
        _private_p256("PUSH_APNS_PRIVATE_KEY")
        return (bool(re.fullmatch(r"[A-Z0-9]{10}", os.getenv("PUSH_APNS_KEY_ID", "")))
                and bool(re.fullmatch(r"[A-Z0-9]{10}", os.getenv("PUSH_APNS_TEAM_ID", "")))
                and bool(re.fullmatch(r"[A-Za-z0-9.-]{3,160}", os.getenv("PUSH_APNS_TOPIC", "")))
                and os.getenv("PUSH_APNS_ENVIRONMENT", "") in {"sandbox", "production"})
    except Exception:
        return False


def delivery_enabled() -> bool:
    return os.getenv("PUSH_DELIVERY_ENABLED", "false").strip().lower() == "true"


@dataclass(frozen=True)
class PushResult:
    status: str  # accepted, gone, retry, rejected, unavailable
    retry_seconds: int = 900


def result_for_status(status: int, *, apns: bool = False) -> PushResult:
    if status == 200 or (not apns and status in {201, 202}):
        return PushResult("accepted")
    # APNs 404 is BadPath (a request/configuration defect), not a dead token.
    if status == 410 or (not apns and status == 404):
        return PushResult("gone")
    if status == 429 or status >= 500:
        return PushResult("retry")
    # Includes redirects and auth/configuration failures. Do not revoke a
    # subscription just because server credentials are misconfigured.
    return PushResult("rejected")


def notification_payload(event: dict, registration: dict) -> dict:
    data = {"type": "surf_alert", "user_id": event["recipient_user_id"], "alert_id": event["alert_id"],
            "spot_id": event["spot_id"], "event_id": event["id"],
            "installation_id": registration["installation_id"], "generation": registration["generation"]}
    if any(not isinstance(value, str) or not SAFE_ID.fullmatch(value) for value in data.values()):
        raise ValueError("Invalid notification")
    if not INSTALL_ID.fullmatch(data["installation_id"]) or not INSTALL_ID.fullmatch(data["generation"]):
        raise ValueError("Invalid notification")
    return {"title": "TYDES surf alert", "body": "Conditions match one of your surf alerts. Open TYDES to review.",
            "tag": event["id"], "data": data}


SOCIAL_PUSH_ACTIVITIES = frozenset({"like", "repost", "event", "follow", "comment", "reply", "message"})


def social_notification_payload(event: dict, registration: dict) -> dict:
    """Fixed social-inbox destination; never expose private content on a lock screen."""
    if not isinstance(event.get("activity"), str) or event["activity"] not in SOCIAL_PUSH_ACTIVITIES:
        raise ValueError("Invalid social notification")
    data = {"type": "social_activity", "activity": event["activity"],
            "user_id": event["recipient_user_id"], "event_id": event["id"],
            "installation_id": registration["installation_id"], "generation": registration["generation"]}
    if any(not isinstance(value, str) or not SAFE_ID.fullmatch(value) for value in data.values()):
        raise ValueError("Invalid social notification")
    if not INSTALL_ID.fullmatch(data["installation_id"]) or not INSTALL_ID.fullmatch(data["generation"]):
        raise ValueError("Invalid social notification")
    handle = event.get("actor_handle", "")
    actor = "@" + handle if isinstance(handle, str) and re.fullmatch(r"[A-Za-z0-9_.]{1,30}", handle) else "Someone"
    subject = "event" if event.get("subject") == "event" else "post"
    action = {"like": f"liked your {subject}", "repost": f"reposted your {subject}",
              "event": "joined your event", "follow": "started following you",
              "comment": f"commented on your {subject}", "reply": "replied to your comment",
              "message": "sent you a message"}[event["activity"]]
    return {"title": "TYDES", "body": f"{actor} {action}.",
            "tag": event["id"], "data": data}


def send_web(subscription: dict, payload: dict, *, ttl: int) -> PushResult:
    if not web_configuration()[0]:
        return PushResult("unavailable")
    try:
        subscription = validate_web_subscription(subscription)
    except ValueError:
        return PushResult("rejected")
    try:
        from pywebpush import webpush
        import requests

        class FixedPushSession(requests.Session):
            def request(self, method, url, **kwargs):
                if method.upper() != "POST":
                    raise ValueError("Unsupported push method")
                validate_endpoint(url, resolve=True)
                kwargs.update(allow_redirects=False, timeout=(3, 5))
                return super().request(method, url, **kwargs)

        key = _private_p256("PUSH_VAPID_PRIVATE_KEY")
        # pywebpush accepts DER bytes encoded as base64, not a filesystem path.
        private_der = key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        with _private_transport_logging(), FixedPushSession() as session:
            session.trust_env = False
            response = webpush(subscription_info=subscription, data=json.dumps(payload, separators=(",", ":")),
                vapid_private_key=b64url(private_der), vapid_claims={"sub": os.environ["PUSH_VAPID_SUBJECT"]},
                ttl=min(max(ttl, 1), 1800), timeout=5, requests_session=session,
                headers={"Urgency": "normal", "Topic": b64url(hashlib.sha256(payload["tag"].encode()).digest())[:32]})
            return result_for_status(response.status_code)
    except Exception as error:
        response = getattr(error, "response", None)
        if response is not None and isinstance(getattr(response, "status_code", None), int):
            return result_for_status(response.status_code)
        return PushResult("retry")


_apns_lock = threading.Lock()
_apns_cached: tuple[str, int, str] | None = None


def _apns_jwt() -> str:
    global _apns_cached
    private = _private_p256("PUSH_APNS_PRIVATE_KEY")
    identity = hashlib.sha256((os.environ["PUSH_APNS_KEY_ID"] + os.environ["PUSH_APNS_TEAM_ID"] +
        b64url(private.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo))).encode()).hexdigest()
    now = int(time.time())
    with _apns_lock:
        if _apns_cached and _apns_cached[0] == identity and 0 <= now - _apns_cached[1] < 45 * 60:
            return _apns_cached[2]
        header = b64url(json.dumps({"alg": "ES256", "kid": os.environ["PUSH_APNS_KEY_ID"]}, separators=(",", ":")).encode())
        claims = b64url(json.dumps({"iss": os.environ["PUSH_APNS_TEAM_ID"], "iat": now}, separators=(",", ":")).encode())
        signing = (header + "." + claims).encode()
        r, s = utils.decode_dss_signature(private.sign(signing, ec.ECDSA(hashes.SHA256())))
        token = signing.decode() + "." + b64url(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
        _apns_cached = (identity, now, token)
        return token


def send_apns(token: str, environment: str, payload: dict, *, ttl: int) -> PushResult:
    if not apns_configuration() or environment != os.getenv("PUSH_APNS_ENVIRONMENT"):
        return PushResult("unavailable")
    try:
        token = validate_apns_token(token, environment)
    except ValueError:
        return PushResult("rejected")
    try:
        import httpx
        host = "api.sandbox.push.apple.com" if environment == "sandbox" else "api.push.apple.com"
        body = {"aps": {"alert": {"title": payload["title"], "body": payload["body"]}, "sound": "default"}, "tydes": payload["data"]}
        with _private_transport_logging(), httpx.Client(http2=True, timeout=httpx.Timeout(5, connect=3), follow_redirects=False, trust_env=False) as client:
            response = client.post("https://" + host + "/3/device/" + token, json=body, headers={
                "authorization": "bearer " + _apns_jwt(), "apns-topic": os.environ["PUSH_APNS_TOPIC"],
                "apns-push-type": "alert", "apns-priority": "5",
                "apns-expiration": str(int(time.time()) + min(max(ttl, 1), 1800)),
                "apns-collapse-id": payload["tag"][:64],
            })
        return result_for_status(response.status_code, apns=True)
    except Exception:
        return PushResult("retry")
