from contextlib import nullcontext
import importlib.util
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest


_path = Path(__file__).resolve().parents[1] / "tool" / "verify_protected_media.py"
_spec = importlib.util.spec_from_file_location("verify_protected_media_tool", _path)
probe = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = probe
_spec.loader.exec_module(probe)

IDENTIFIER = "media_0123456789abcdef"
SECRET = "https://signed.example.invalid/private?token=never-print-this"


class _Fixture:
    def __init__(self):
        self.user_id = "synthetic-owner"
        self.row = SimpleNamespace(id=IDENTIFIER, user_id=self.user_id, purpose="social",
            storage_provider="bunny_stream", status="pending", external_id="owned-test-video",
            expected_bytes=1234, media_width=32, media_height=32)
        self.video = SimpleNamespace(fully_encoded=True, encode_progress=100, storage_size=1234,
            width=32, height=32, length_seconds=1.0)
        self.attachment = SimpleNamespace(width=32, height=32, dimensions_verified=True)
        self.headers = {"access-control-allow-origin": probe.ORIGIN,
            "access-control-allow-methods": "GET, PUT, HEAD, OPTIONS",
            "access-control-allow-headers": "Content-Type, If-None-Match"}
        self.requests = []
        self.queued = []
        self.complete_calls = 0
        self.processing_count = 0
        self.complete_status = None
        self.replay_status = 412
        self.queue_fails = False
        self.reserved_sizes = []
        self.time = 0

    def reserve(self, size):
        self.reserved_sizes.append(size)
        return SimpleNamespace(id=IDENTIFIER, upload=SimpleNamespace(url=SECRET, protocol="put",
            headers={"Content-Type": "video/mp4", "If-None-Match": "*"}))

    def complete(self, identifier):
        assert identifier == IDENTIFIER
        self.complete_calls += 1
        if self.complete_status or self.complete_calls <= self.processing_count:
            error = RuntimeError(SECRET)
            error.status_code = self.complete_status or 425
            raise error
        self.row.status = "complete"
        return self.attachment

    def queue(self, identifier):
        self.queued.append(identifier)
        if self.queue_fails:
            raise RuntimeError(SECRET)
        self.row.status = "deletion_pending"
        return [self.row]

    def options(self, url, *, headers):
        self.requests.append(("OPTIONS", url, headers, None))
        return SimpleNamespace(status_code=200, headers=self.headers)

    def put(self, url, *, content, headers):
        self.requests.append(("PUT", url, headers, content))
        count = sum(item[0] == "PUT" for item in self.requests)
        return SimpleNamespace(status_code=200 if count == 1 else self.replay_status,
            headers={"access-control-allow-origin": probe.ORIGIN})

    def sleep(self, seconds):
        self.time += seconds

    def dependencies(self):
        return probe.ProbeDependencies(user_id=self.user_id, reserve=self.reserve,
            complete=self.complete, get_reservation=lambda identifier: self.row,
            queue_deletion=self.queue, provider_video=lambda identifier: self.video)

    def run(self, clip=b"tiny fixture clip"):
        events = []
        result = probe.run_probe(self.dependencies(), self, clip,
            lambda step, status: events.append({"step": step, "status": status}),
            clock=lambda: self.time, sleep=self.sleep,
            deadline_context=lambda seconds: nullcontext())
        return result, events


def test_without_explicit_opt_in_imports_no_live_adapters_and_does_not_generate(monkeypatch, capsys):
    def forbidden():
        raise AssertionError("Must not run without approval flag")
    monkeypatch.setattr(probe, "generate_clip", forbidden)
    monkeypatch.setattr(probe, "_real_dependencies", forbidden)
    assert probe.main([]) == 2
    assert json.loads(capsys.readouterr().out) == {"step": "opt_in", "status": "not_run"}


def test_generated_clip_is_small_one_second_and_32_square_without_numpy():
    av = pytest.importorskip("av")
    clip = probe.generate_clip()
    assert 0 < len(clip) <= 20 * 1024
    with av.open(io.BytesIO(clip)) as container:
        frames = list(container.decode(video=0))
        assert len(frames) == 30
        assert {(frame.width, frame.height) for frame in frames} == {(32, 32)}
        assert container.duration / av.time_base == pytest.approx(1, abs=0.05)


def test_success_checks_cors_exact_immutable_put_provider_metadata_and_only_owned_cleanup():
    fixture = _Fixture()
    fixture.processing_count = 2
    passed, events = fixture.run()
    assert passed
    assert fixture.complete_calls == 3
    assert fixture.time == 10
    assert fixture.reserved_sizes == [len(b"tiny fixture clip")]
    assert fixture.queued == [IDENTIFIER]
    assert fixture.row.status == "deletion_pending"
    preflight, first, replay = fixture.requests
    assert preflight[2] == {"Origin": probe.ORIGIN, "Access-Control-Request-Method": "PUT",
        "Access-Control-Request-Headers": "content-type,if-none-match"}
    assert first[2]["Content-Length"] == str(len(first[3]))
    assert first[2]["If-None-Match"] == "*"
    assert replay[3] == first[3]
    assert all(set(event) == {"step", "status"} and event["status"] == "passed" for event in events)
    assert SECRET not in json.dumps(events)
    assert IDENTIFIER not in json.dumps(events)


@pytest.mark.parametrize("broken", ["cors", "replay", "geometry", "storage", "encoding", "duration", "queue"])
def test_every_failure_sanitizes_output_and_queues_only_the_new_owned_identifier(broken):
    fixture = _Fixture()
    if broken == "cors":
        fixture.headers["access-control-allow-headers"] = "Content-Type"
    elif broken == "replay":
        fixture.replay_status = 200
    elif broken == "geometry":
        fixture.video.width = 99
    elif broken == "storage":
        fixture.video.storage_size = 888
    elif broken == "encoding":
        fixture.video.encode_progress = 75
    elif broken == "duration":
        fixture.video.length_seconds = float("nan")
    elif broken == "queue":
        fixture.queue_fails = True
    passed, events = fixture.run()
    assert not passed
    assert any(event["status"] == "failed" for event in events)
    assert fixture.queued == [IDENTIFIER]
    assert SECRET not in json.dumps(events)
    assert IDENTIFIER not in json.dumps(events)


@pytest.mark.parametrize("status", [400, 403, 409, 429, 503])
def test_completion_never_retries_anything_except_processing_425(status):
    fixture = _Fixture()
    fixture.complete_status = status
    passed, _ = fixture.run()
    assert not passed
    assert fixture.complete_calls == 1
    assert fixture.time == 0
    assert fixture.queued == [IDENTIFIER]


def test_processing_is_bounded_to_90_seconds_and_still_queues_cleanup():
    fixture = _Fixture()
    fixture.complete_status = 425
    passed, events = fixture.run()
    assert not passed
    assert fixture.time == 90
    assert fixture.complete_calls <= 19
    assert fixture.queued == [IDENTIFIER]
    assert {"step": "provider_completion", "status": "failed"} in events


def test_oversized_clip_never_creates_a_reservation_or_makes_network_requests():
    fixture = _Fixture()
    passed, _ = fixture.run(b"a" * (probe.MAX_CLIP_BYTES + 1))
    assert not passed
    assert fixture.reserved_sizes == fixture.requests == fixture.queued == []


def test_setup_exception_never_prints_url_secret_or_traceback(monkeypatch, capsys):
    def fail():
        raise RuntimeError(SECRET)
    monkeypatch.setattr(probe, "generate_clip", fail)
    assert probe.main(["--run-live-check"]) == 1
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"step": "probe_setup", "status": "failed"}
    assert captured.err == ""
    assert SECRET not in captured.out
