"""Offline transport/security checks using ephemeral, generated test-only keys."""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import socket
import sys
import threading
from types import SimpleNamespace

import httpx
import pytest
import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils

from app.core import push_transport as push


@pytest.fixture(autouse=True)
def isolated_push_environment(monkeypatch):
    # Do not inspect/copy real provider credentials from the process environment.
    # All configuration used below is a temporary dictionary of test-only keys.
    monkeypatch.setattr(push.os, "environ", {})
    monkeypatch.setattr(push, "_apns_cached", None)
    monkeypatch.setattr(push.socket, "getaddrinfo", lambda *a, **k: pytest.fail("Real DNS is forbidden"))
    monkeypatch.setattr(requests.Session, "request", lambda *a, **k: pytest.fail("Real HTTP is forbidden"))
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: pytest.fail("Real APNs HTTP is forbidden"))


def key_pair(curve=None):
    private = ec.generate_private_key(curve or ec.SECP256R1())
    pem = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
    point = private.public_key().public_bytes(serialization.Encoding.X962,
                                              serialization.PublicFormat.UncompressedPoint)
    return private, pem, push.b64url(point)


def configure_web():
    private, pem, public = key_pair()
    push.os.environ.update(PUSH_VAPID_PRIVATE_KEY=pem, PUSH_VAPID_PUBLIC_KEY=public,
                           PUSH_VAPID_SUBJECT="mailto:test-only@tydes.example")
    return private


def configure_apns(environment="production"):
    private, pem, _ = key_pair()
    push.os.environ.update(PUSH_APNS_PRIVATE_KEY=pem, PUSH_APNS_KEY_ID="TESTKEY123",
                           PUSH_APNS_TEAM_ID="TESTTEAM12", PUSH_APNS_TOPIC="io.tydes.test-only",
                           PUSH_APNS_ENVIRONMENT=environment)
    return private


def subscription(endpoint="https://web.push.apple.com/test-only-subscription"):
    _, _, point = key_pair()
    return {"endpoint": endpoint, "keys": {"p256dh": point, "auth": push.b64url(b"test-only-secret")}}


def notification():
    return push.notification_payload({"id": "event_test_only", "alert_id": "alert_test_only",
                                      "recipient_user_id": "user_test_only", "spot_id": "spot_test_only",
                                      "message": "PRIVATE TEXT MUST NOT BE FORWARDED"},
                                     {"installation_id": "installation_test_only_123",
                                      "generation": "generation_test_only_12345"})


@pytest.mark.parametrize("activity", sorted(push.SOCIAL_PUSH_ACTIVITIES))
def test_social_payload_describes_actor_and_event_without_private_content(activity):
    value = push.social_notification_payload(
        {"id": "social_event_test_only", "recipient_user_id": "user_test_only", "activity": activity,
         "actor_handle": "ty", "subject": "event", "preview": "PRIVATE POST"},
        {"installation_id": "installation_test_only_123", "generation": "generation_test_only_12345"},
    )
    assert value["body"].startswith("@ty ")
    if activity in {"like", "repost", "event", "comment"}:
        assert "event" in value["body"]
    assert "PRIVATE" not in json.dumps(value)


@pytest.mark.parametrize("activity", sorted(push.SOCIAL_PUSH_ACTIVITIES))
def test_social_payload_has_only_fixed_private_presentation_and_safe_identifiers(activity):
    value = push.social_notification_payload(
        {"id": "social_event_test_only", "recipient_user_id": "user_test_only", "activity": activity,
         "message": "PRIVATE MESSAGE", "actor_name": "PRIVATE NAME", "preview": "PRIVATE POST",
         "url": "https://unsafe.example/"},
        {"installation_id": "installation_test_only_123", "generation": "generation_test_only_12345"},
    )
    expected_action = {"like": "liked your post", "repost": "reposted your post", "event": "joined your event",
                       "follow": "started following you", "comment": "commented on your post", "reply": "replied to your comment", "message": "sent you a message"}[activity]
    assert value == {
        "title": "TYDES", "body": f"Someone {expected_action}.",
        "tag": "social_event_test_only",
        "data": {"type": "social_activity", "activity": activity, "user_id": "user_test_only",
                 "event_id": "social_event_test_only", "installation_id": "installation_test_only_123",
                 "generation": "generation_test_only_12345"},
    }
    assert "PRIVATE" not in json.dumps(value)
    assert "unsafe.example" not in json.dumps(value)


@pytest.mark.parametrize("activity", ["unknown_message_type", "surf_alert", "admin", "LIKE", "", None, 1, [], {}])
def test_social_payload_rejects_unknown_activity(activity):
    with pytest.raises(ValueError, match="Invalid social notification"):
        push.social_notification_payload(
            {"id": "social_test", "recipient_user_id": "user_test", "activity": activity},
            {"installation_id": "installation_test_only_123", "generation": "generation_test_only_12345"},
        )


@pytest.mark.parametrize("field,value", [("id", "../bad"), ("recipient_user_id", "other user"),
                                        ("id", None), ("recipient_user_id", 1)])
def test_social_payload_rejects_unsafe_target_identifiers(field, value):
    event = {"id": "social_test", "recipient_user_id": "user_test", "activity": "like", field: value}
    with pytest.raises(ValueError, match="Invalid social notification"):
        push.social_notification_payload(event,
            {"installation_id": "installation_test_only_123", "generation": "generation_test_only_12345"})


def public_dns(monkeypatch, address="8.8.8.8"):
    monkeypatch.setattr(push.socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443)),
    ])


@pytest.mark.parametrize("endpoint", [
    "http://web.push.apple.com/test-only-subscription",
    "https://127.0.0.1/test-only-subscription", "https://[::1]/test-only-subscription",
    "https://169.254.169.254/latest/meta-data/", "https://localhost/test-only-subscription",
    "https://web.push.apple.com.evil.example/test-only-subscription",
    "https://evil.example/web.push.apple.com/test-only-subscription",
    "https://user@web.push.apple.com/test-only-subscription",
    "https://web.push.apple.com:8443/test-only-subscription",
    "https://web.push.apple.com:/test-only-subscription#fragment",
    "https://web.push.apple.com./test-only-subscription",
    "https://web.push.apple.com/test-only-subscription\r\nAuthorization: injected",
    "https://web.push.apple.com/é-test-only", "https://web.push.apple.com/x",
    "https://web.push.apple.com/" + "x" * 2048,
    None, 123,
])
def test_endpoint_validation_rejects_ssrf_and_unsupported_destinations(endpoint):
    with pytest.raises(ValueError, match="Unsupported push endpoint"):
        push.validate_endpoint(endpoint)


@pytest.mark.parametrize("host", sorted(push.WEB_PUSH_HOSTS))
def test_endpoint_host_spelling_default_port_is_canonical(host):
    endpoint = f"https://{host.upper()}:443/test-only-path?opaque=a%2Fb"
    assert push.validate_endpoint(endpoint) == f"https://{host}/test-only-path?opaque=a%2Fb"


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.1", "169.254.169.254", "192.168.1.1", "::1", "fc00::1", "fe80::1"])
def test_send_time_dns_rejects_non_global_addresses(monkeypatch, address):
    public_dns(monkeypatch, address)
    with pytest.raises(ValueError, match="temporarily unavailable"):
        push.validate_endpoint("https://web.push.apple.com/test-only-subscription", resolve=True)


def test_send_time_dns_accepts_only_all_global_answers(monkeypatch):
    public_dns(monkeypatch)
    assert push.validate_endpoint("https://web.push.apple.com/test-only-subscription", resolve=True)
    monkeypatch.setattr(push.socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443)),
    ])
    with pytest.raises(ValueError):
        push.validate_endpoint("https://web.push.apple.com/test-only-subscription", resolve=True)


def test_subscription_requires_real_p256_point_and_exact_auth_length():
    value = subscription()
    value["expirationTime"] = None
    result = push.validate_web_subscription(value)
    assert set(result) == {"endpoint", "keys"}
    assert len(push.decode_key(result["keys"]["p256dh"], 65)) == 65
    for key, replacement in [
        ("p256dh", push.b64url(b"\x04" + b"\x00" * 64)),
        ("p256dh", push.b64url(b"\x02" + b"\x00" * 32)),
        ("auth", push.b64url(b"short")), ("auth", "x" * 100000),
        ("auth", "not/base64+url"),
    ]:
        invalid = {**value, "keys": {**value["keys"], key: replacement}}
        with pytest.raises(ValueError):
            push.validate_web_subscription(invalid)
    for invalid in [[], {**value, "user_id": "other_user"}, {**value, "keys": {**value["keys"], "extra": "x"}}]:
        with pytest.raises(ValueError):
            push.validate_web_subscription(invalid)


def test_configuration_is_off_without_matching_valid_private_keys():
    assert not push.delivery_enabled()
    assert push.web_configuration() == (False, None)
    assert not push.apns_configuration()
    configure_web()
    assert push.web_configuration()[0]
    _, _, other_public = key_pair()
    push.os.environ["PUSH_VAPID_PUBLIC_KEY"] = other_public
    assert push.web_configuration() == (False, None)
    configure_web()
    push.os.environ["PUSH_VAPID_SUBJECT"] = "mailto:test-only@tydes.example\r\ninjected"
    assert push.web_configuration() == (False, None)
    configure_apns()
    assert push.apns_configuration()
    _, invalid_curve, _ = key_pair(ec.SECP384R1())
    push.os.environ["PUSH_APNS_PRIVATE_KEY"] = invalid_curve
    assert not push.apns_configuration()


@pytest.mark.parametrize("token,environment", [
    ("a" * 31, "production"), ("a" * 33, "production"), ("A" * 64, "production"),
    ("a" * 514, "production"), ("a" * 64, "invalid"), ("a/../" * 16, "production"),
])
def test_apns_token_is_variable_but_bounded_lowercase_hex(token, environment):
    with pytest.raises(ValueError):
        push.validate_apns_token(token, environment)


def test_apns_token_does_not_assume_exactly_32_bytes():
    for length in [32, 64, 128, 512]:
        assert push.validate_apns_token("a" * length, "production") == "a" * length


@pytest.mark.parametrize("status,web,apns", [
    (200, "accepted", "accepted"), (201, "accepted", "rejected"),
    (202, "accepted", "rejected"), (301, "rejected", "rejected"),
    (400, "rejected", "rejected"), (403, "rejected", "rejected"),
    (404, "gone", "rejected"), (410, "gone", "gone"),
    (413, "rejected", "rejected"), (429, "retry", "retry"),
    (500, "retry", "retry"), (503, "retry", "retry"),
])
def test_http_status_semantics_do_not_confuse_acceptance_with_device_delivery(status, web, apns):
    assert push.result_for_status(status).status == web
    assert push.result_for_status(status, apns=True).status == apns


def test_notification_metadata_is_bounded_and_private_presentation_is_omitted():
    value = notification()
    assert "PRIVATE" not in json.dumps(value)
    assert value["title"] == "TYDES surf alert"
    assert value["body"] == "Conditions match one of your surf alerts. Open TYDES to review."
    assert "url" not in value and "url" not in value["data"]
    assert len(json.dumps(value).encode()) < 4096
    for key in ["installation_id", "generation"]:
        with pytest.raises(ValueError, match="Invalid notification"):
            push.notification_payload({"id": "event", "alert_id": "alert", "recipient_user_id": "user", "spot_id": "spot"},
                                      {"installation_id": "installation_test_only_123", "generation": "generation_test_only_12345", key: "short"})


def fake_webpush(monkeypatch, callback):
    monkeypatch.setitem(sys.modules, "pywebpush", SimpleNamespace(webpush=callback))


def test_webpush_uses_fixed_no_redirect_no_proxy_bounded_session(monkeypatch, caplog):
    private = configure_web()
    public_dns(monkeypatch)
    captured = {}

    def request(session, method, url, **kwargs):
        captured.update(method=method, url=url, **kwargs)
        assert session.trust_env is False
        logging.getLogger("urllib3.connectionpool").debug("POST capability %s", url)
        return SimpleNamespace(status_code=201)

    monkeypatch.setattr(requests.Session, "request", request)

    def webpush(**kwargs):
        captured.update(ttl=kwargs["ttl"], topic=kwargs["headers"]["Topic"])
        encoded_key = kwargs["vapid_private_key"]
        raw_key = base64.urlsafe_b64decode(encoded_key + "=" * (-len(encoded_key) % 4))
        key = serialization.load_der_private_key(raw_key, password=None)
        assert key.public_key().public_numbers() == private.public_key().public_numbers()
        assert kwargs["vapid_claims"] == {"sub": "mailto:test-only@tydes.example"}
        return kwargs["requests_session"].post(kwargs["subscription_info"]["endpoint"], data=b"encrypted-test-only", allow_redirects=True, timeout=999)

    fake_webpush(monkeypatch, webpush)
    caplog.set_level(logging.DEBUG)
    result = push.send_web(subscription(), notification(), ttl=999999)
    assert result.status == "accepted"
    assert captured["method"] == "POST" and captured["allow_redirects"] is False
    assert captured["timeout"] == (3, 5)
    assert captured["ttl"] == 1800
    assert len(captured["topic"]) <= 32
    assert captured["topic"] == push.b64url(hashlib.sha256(notification()["tag"].encode()).digest())[:32]
    assert "capability" not in caplog.text
    logging.getLogger("urllib3.connectionpool").debug("ordinary diagnostics retained")
    assert "ordinary diagnostics retained" in caplog.text


def test_sensitive_push_logging_scope_does_not_disable_other_threads(caplog):
    caplog.set_level(logging.DEBUG)
    with push._private_transport_logging():
        logging.getLogger("httpcore.lazy_test_logger").debug("TEST ONLY private routing metadata")
        thread = threading.Thread(target=lambda: logging.getLogger("httpx").info("Parallel request diagnostics retained"))
        thread.start()
        thread.join(timeout=1)
        assert not thread.is_alive()
    assert "private routing metadata" not in caplog.text
    assert "Parallel request diagnostics retained" in caplog.text


def test_webpush_custom_session_rejects_non_post_methods(monkeypatch):
    configure_web()
    fake_webpush(monkeypatch, lambda **kwargs: kwargs["requests_session"].get("https://web.push.apple.com/test-only-subscription"))
    assert push.send_web(subscription(), notification(), ttl=30).status == "retry"


@pytest.mark.parametrize("attempt", ["http://127.0.0.1/private", "https://web.push.apple.com.evil.example/test-only-subscription"])
def test_custom_session_revalidates_every_destination_even_if_library_attempts_redirect(monkeypatch, attempt):
    configure_web()
    public_dns(monkeypatch)
    fake_webpush(monkeypatch, lambda **kwargs: kwargs["requests_session"].post(attempt))
    assert push.send_web(subscription(), notification(), ttl=30).status == "retry"


def test_invalid_web_subscription_is_rejected_without_loading_sender(monkeypatch):
    configure_web()
    fake_webpush(monkeypatch, lambda **kwargs: pytest.fail("Invalid subscription must not reach provider"))
    assert push.send_web(subscription("http://127.0.0.1/private"), notification(), ttl=30).status == "rejected"


@pytest.mark.parametrize("status,expected", [(410, "gone"), (403, "rejected"), (429, "retry"), (503, "retry")])
def test_webpush_provider_errors_are_sanitized(monkeypatch, caplog, status, expected):
    configure_web()

    class ProviderError(Exception):
        response = SimpleNamespace(status_code=status)

    def error(**kwargs):
        raise ProviderError("TEST ONLY capability/key must never appear in logs")

    fake_webpush(monkeypatch, error)
    result = push.send_web(subscription(), notification(), ttl=30)
    assert result.status == expected
    assert "capability" not in caplog.text


def test_apns_jwt_has_valid_es256_signature_reuses_then_rotates(monkeypatch):
    private = configure_apns()
    now = [1700000000]
    monkeypatch.setattr(push.time, "time", lambda: now[0])
    token = push._apns_jwt()
    header, claims, signature = token.split(".")
    decode = lambda value: base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    assert json.loads(decode(header)) == {"alg": "ES256", "kid": "TESTKEY123"}
    assert json.loads(decode(claims)) == {"iss": "TESTTEAM12", "iat": now[0]}
    raw = decode(signature)
    assert len(raw) == 64
    private.public_key().verify(utils.encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
                                f"{header}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
    now[0] += 20 * 60
    assert push._apns_jwt() == token
    now[0] += 25 * 60
    assert json.loads(decode(push._apns_jwt().split(".")[1]))["iat"] == now[0]
    push.os.environ["PUSH_APNS_KEY_ID"] = "NEWKEY1234"
    assert json.loads(decode(push._apns_jwt().split(".")[0]))["kid"] == "NEWKEY1234"


@pytest.mark.parametrize("environment,host", [("production", "api.push.apple.com"), ("sandbox", "api.sandbox.push.apple.com")])
def test_apns_uses_http2_fixed_environment_and_generic_payload(monkeypatch, caplog, environment, host):
    configure_apns(environment)
    captured = {}

    class Client:
        def __init__(self, **kwargs): captured.update(kwargs)
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def post(self, url, **kwargs):
            captured.update(url=url, **kwargs)
            logging.getLogger("httpx").info("HTTP Request: POST %s", url)
            return SimpleNamespace(status_code=200)

    monkeypatch.setattr(httpx, "Client", Client)
    caplog.set_level(logging.DEBUG)
    assert push.send_apns("a" * 64, environment, notification(), ttl=999999).status == "accepted"
    assert captured["url"] == f"https://{host}/3/device/" + "a" * 64
    assert captured["http2"] is True and captured["follow_redirects"] is False and captured["trust_env"] is False
    assert captured["timeout"].connect == 3 and captured["timeout"].read == 5
    assert captured["headers"]["apns-push-type"] == "alert"
    assert captured["headers"]["apns-topic"] == "io.tydes.test-only"
    assert captured["json"]["aps"]["alert"]["title"] == "TYDES surf alert"
    assert "PRIVATE" not in json.dumps(captured["json"])
    assert "a" * 64 not in caplog.text
    logging.getLogger("httpx").info("unrelated HTTP diagnostics retained")
    assert "unrelated HTTP diagnostics retained" in caplog.text


def test_apns_wrong_environment_or_malformed_token_cannot_send():
    configure_apns("production")
    assert push.send_apns("a" * 64, "sandbox", notification(), ttl=30).status == "unavailable"
    assert push.send_apns("../../bad", "production", notification(), ttl=30).status == "rejected"


def test_real_pywebpush_can_use_in_memory_der_key_without_network(monkeypatch):
    pytest.importorskip("pywebpush")
    configure_web()
    public_dns(monkeypatch)
    captured = {}

    def request(session, method, url, **kwargs):
        captured.update(url=url, **kwargs)
        return SimpleNamespace(status_code=201, text="", headers={})

    monkeypatch.setattr(requests.Session, "request", request)
    assert push.send_web(subscription(), notification(), ttl=30).status == "accepted"
    assert isinstance(captured["data"], bytes)
    assert b"Conditions match" not in captured["data"]
    assert captured["headers"].get("content-encoding") == "aes128gcm"
    assert captured["allow_redirects"] is False
