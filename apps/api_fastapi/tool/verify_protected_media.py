"""Opt-in, tiny protected-upload smoke check; never creates a post/account.

Run only in the deployed API environment after explicit operator approval:
    python tool/verify_protected_media.py --run-live-check

Uses existing server-side credentials implicitly. Output is fixed step/status
JSON only: never print provider responses, URLs, identifiers, secrets or errors.
The single owned reservation is queued for normal grant-aware deletion, not
immediately deleted while its signed PUT/GET grants could still be valid.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import dataclass
from fractions import Fraction
import io
import json
import logging
import math
from pathlib import Path
import re
import signal
import sys
import threading
import time
from typing import Any, Callable
from urllib.parse import urlparse
from uuid import uuid4


MAX_CLIP_BYTES = 20 * 1024
ORIGIN = "https://tydes.io"
COMPLETION_SECONDS = 90


def generate_clip() -> bytes:
    """Generate one second of 32x32 H.264 using planes, without NumPy/files."""
    import av

    output = io.BytesIO()
    with av.open(output, mode="w", format="mp4") as container:
        stream = container.add_stream("libx264", rate=30)
        stream.width = stream.height = 32
        stream.pix_fmt = "yuv420p"
        stream.options = {"preset": "ultrafast", "crf": "32"}
        for index in range(30):
            frame = av.VideoFrame(32, 32, "yuv420p")
            for plane_index, plane in enumerate(frame.planes):
                value = 32 + index * 3 if plane_index == 0 else 128
                plane.update(bytes([value]) * plane.buffer_size)
            frame.pts = index
            frame.time_base = Fraction(1, 30)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    clip = output.getvalue()
    if not 0 < len(clip) <= MAX_CLIP_BYTES:
        raise ValueError("Generated clip exceeds probe budget")
    return clip


@dataclass(frozen=True)
class ProbeDependencies:
    user_id: str
    reserve: Callable[[int], Any]
    complete: Callable[[str], Any]
    get_reservation: Callable[[str], Any]
    queue_deletion: Callable[[str], Any]
    provider_video: Callable[[str], Any]


def _real_dependencies() -> ProbeDependencies:
    # Import only AFTER --run-live-check. No environment values are read or
    # copied by this tool; ordinary server adapters consume their own config.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from starlette.requests import Request
    from app.core.bunny_stream import BunnyStreamClient, bunny_stream_enabled
    from app.core.media_storage import R2MediaStorage, configured_media_storage
    from app.core.models import User
    from app.modules.social.router import (
        DirectMediaUploadCreateRequest, complete_direct_media_upload,
        create_direct_media_upload, upload_ledger,
    )

    if not bunny_stream_enabled() or not isinstance(configured_media_storage(), R2MediaStorage):
        raise ValueError("Protected adapters unavailable")
    user = User(id=f"media_probe_{uuid4().hex}", email="media-probe@tydes.io",
                display_name="Protected media probe", handle="media_probe",
                home_region="", locale="en", email_verified=True)
    request = Request({"type": "http", "method": "POST", "scheme": "https",
                       "path": "/social/media/uploads", "query_string": b"",
                       "server": ("tydes.io", 443), "client": ("127.0.0.1", 0),
                       "headers": [(b"host", b"tydes.io")]})

    def reserve(size: int):
        return create_direct_media_upload(
            DirectMediaUploadCreateRequest(media_type="video", content_type="video/mp4",
                                           size_bytes=size, file_name="protected-probe.mp4"),
            request=request, user=user)

    return ProbeDependencies(
        user_id=user.id, reserve=reserve,
        complete=lambda identifier: complete_direct_media_upload(identifier, user=user),
        get_reservation=lambda identifier: upload_ledger.get(identifier, user.id),
        queue_deletion=lambda identifier: upload_ledger.queue_media_deletion(user.id, [identifier]),
        provider_video=lambda identifier: BunnyStreamClient().get_video(identifier),
    )


@contextmanager
def _completion_deadline(seconds: int):
    """Also bound a synchronous provider call; monotonic checks bound polling."""
    armed = threading.current_thread() is threading.main_thread() and hasattr(signal, "setitimer")
    if not armed:
        raise RuntimeError("Run the live probe in its dedicated main process")

    def expire(_signum, _frame):
        raise TimeoutError("Probe deadline")

    previous = signal.signal(signal.SIGALRM, expire)
    timer = signal.setitimer(signal.ITIMER_REAL, seconds)
    started = time.monotonic()
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
        if timer[0] > 0:
            signal.setitimer(signal.ITIMER_REAL, max(0.001, timer[0] - (time.monotonic() - started)), timer[1])


def _origin_allowed(headers) -> bool:
    return headers.get("access-control-allow-origin") in {ORIGIN, "*"}


def _cors_allowed(response) -> bool:
    methods = {part.strip().lower() for part in response.headers.get("access-control-allow-methods", "").split(",")}
    headers = {part.strip().lower() for part in response.headers.get("access-control-allow-headers", "").split(",")}
    return (200 <= response.status_code < 300 and _origin_allowed(response.headers)
            and ("put" in methods or "*" in methods)
            and ({"content-type", "if-none-match"} <= headers or "*" in headers))


def run_probe(deps: ProbeDependencies, client, clip: bytes, emit: Callable[[str, str], None],
              *, clock=time.monotonic, sleep=time.sleep,
              deadline_context=_completion_deadline) -> bool:
    """Dependency-injected for isolated tests; every cleanup is owner+new-ID scoped."""
    identifier = None
    step = "clip_budget"
    passed = False
    try:
        if not 0 < len(clip) <= MAX_CLIP_BYTES:
            raise ValueError("Probe size")
        emit(step, "passed")
        step = "reservation"
        reservation = deps.reserve(len(clip))
        if not isinstance(reservation.id, str) or not re.fullmatch(r"media_[0-9a-f]{16}", reservation.id):
            raise ValueError("Unexpected reservation")
        identifier = reservation.id
        row = deps.get_reservation(identifier)
        if row is None or row.user_id != deps.user_id or row.purpose != "social":
            raise ValueError("Unconfirmed owner")
        target = reservation.upload
        headers = dict(target.headers)
        if (target.protocol != "put" or urlparse(target.url).scheme != "https"
                or headers.get("If-None-Match") != "*"
                or headers.get("Content-Type") != "video/mp4"
                or row.storage_provider != "bunny_stream"):
            raise ValueError("Unexpected protected target")
        emit(step, "passed")
        step = "cors_preflight"
        preflight = client.options(target.url, headers={"Origin": ORIGIN,
            "Access-Control-Request-Method": "PUT",
            "Access-Control-Request-Headers": "content-type,if-none-match"})
        if not _cors_allowed(preflight):
            raise ValueError("CORS not confirmed")
        emit(step, "passed")
        step = "exact_put"
        headers.update({"Origin": ORIGIN, "Content-Length": str(len(clip))})
        uploaded = client.put(target.url, content=clip, headers=headers)
        if not 200 <= uploaded.status_code < 300 or not _origin_allowed(uploaded.headers):
            raise ValueError("PUT not confirmed")
        emit(step, "passed")
        step = "immutable_replay"
        replay = client.put(target.url, content=clip, headers=headers)
        if replay.status_code != 412:
            raise ValueError("Replay not rejected")
        emit(step, "passed")
        step = "provider_completion"
        deadline = clock() + COMPLETION_SECONDS
        with deadline_context(COMPLETION_SECONDS):
            for _attempt in range(19):
                if clock() >= deadline:
                    raise TimeoutError("Probe deadline")
                try:
                    attachment = deps.complete(identifier)
                    break
                except Exception as error:
                    if getattr(error, "status_code", None) != 425:
                        raise
                    sleep(min(5, max(0, deadline - clock())))
            else:
                raise TimeoutError("Probe deadline")
            row = deps.get_reservation(identifier)
            if (row is None or row.user_id != deps.user_id or row.status != "complete"
                    or row.storage_provider != "bunny_stream" or not row.external_id):
                raise ValueError("Completion not confirmed")
            video = deps.provider_video(row.external_id)
            if (not video.fully_encoded or video.encode_progress != 100
                    or type(video.storage_size) is not int or video.storage_size <= 0
                    or row.expected_bytes != video.storage_size
                    or type(video.width) is not int or type(video.height) is not int
                    or min(video.width, video.height) <= 0
                    or (row.media_width, row.media_height) != (video.width, video.height)
                    or (attachment.width, attachment.height) != (video.width, video.height)
                    or attachment.dimensions_verified is not True
                    or video.length_seconds is None or not math.isfinite(video.length_seconds)
                    or not 0.5 <= video.length_seconds <= 1.5):
                raise ValueError("Provider metadata not confirmed")
        emit(step, "passed")
        passed = True
    except BaseException:
        # Deliberately omit exception objects/strings (provider URLs can occur).
        emit(step, "failed")
    finally:
        if identifier is not None:
            try:
                queued = deps.queue_deletion(identifier)
                if not any(row.id == identifier and row.user_id == deps.user_id
                           and row.status == "deletion_pending" for row in queued):
                    raise ValueError("Cleanup queue not confirmed")
                emit("owned_cleanup_queue", "passed")
            except BaseException:
                emit("owned_cleanup_queue", "failed")
                passed = False
    return passed


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-live-check", action="store_true",
                        help="Explicitly authorize one tiny generated upload and owned cleanup queue")
    args = parser.parse_args(argv)
    output = sys.stdout

    def emit(step, status):
        output.write(json.dumps({"step": step, "status": status}) + "\n")
        output.flush()

    if not args.run_live_check:
        emit("opt_in", "not_run")
        return 2
    previous_logging = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        # Hide incidental SDK output as well as error strings. Only emit() uses
        # the captured output stream; the suppressed text is never inspected.
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            clip = generate_clip()
            deps = _real_dependencies()
            import httpx
            with httpx.Client(timeout=httpx.Timeout(10, connect=5), follow_redirects=False) as client:
                return 0 if run_probe(deps, client, clip, emit) else 1
    except BaseException:
        emit("probe_setup", "failed")
        return 1
    finally:
        logging.disable(previous_logging)


if __name__ == "__main__":
    raise SystemExit(main())
