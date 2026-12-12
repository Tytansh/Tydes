"""Generated tiny media only: no provider calls, uploads, or personal files."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.core import public_video_validation as validation
from app.core import social_video_ingest as ingest
from test_video_validation import make_clip


class Source:
    def __init__(self, data):
        self.data = bytes(data)
        self.reads = []

    def read_object_range(self, name, start, end):
        self.reads.append((start, end))
        return self.data[start:end + 1]


@pytest.fixture
def clip(tmp_path):
    return make_clip(tmp_path / "public-generated.mp4").read_bytes()


def checked(data):
    source = Source(data)
    result = validation.mp4_bounded_metadata(source, "source", len(data))
    assert sum(end - start + 1 for start, end in source.reads) <= 512 * 1024 + 2048
    index = data.index(b"mdat") - 4
    size = int.from_bytes(data[index:index + 4], "big")
    assert all(end < index + 16 or start >= index + size for start, end in source.reads)
    return result


def test_generated_h264_with_b_frames_and_edit_list_is_accepted_without_sample_reads(clip):
    assert checked(clip) == (2.0, (320, 240))


def test_one_minute_clip_is_accepted_without_reading_video_samples(tmp_path):
    assert checked(make_clip(tmp_path / "minute.mp4", seconds=60).read_bytes()) == (60.0, (320, 240))


def test_one_minute_policy_is_consistent_across_upload_paths():
    from app.core import video_validation, chat_media
    from app.modules.social import router
    assert validation.MAX_SECONDS == video_validation.MAX_SECONDS == chat_media.VIDEO_MAX_SECONDS == router.MAX_VIDEO_DURATION_SECONDS == 60.5


def test_real_opt_in_tool_clip_passes_strict_preflight_without_live_provider_calls():
    from test_verify_protected_media_tool import probe
    data = probe.generate_clip()
    assert 0 < len(data) <= 20 * 1024
    assert checked(data) == (1.0, (32, 32))


def test_generated_video_with_aac_audio_is_accepted(tmp_path):
    data = make_clip(tmp_path / "audio.mp4", audio=True).read_bytes()
    duration, dimensions = checked(data)
    assert 2 <= duration <= 2.1 and dimensions == (320, 240)


def test_generated_hevc_is_accepted(tmp_path):
    import av
    if "libx265" not in av.codecs_available:
        pytest.skip("PyAV encoder build has no HEVC support")
    target = tmp_path / "hevc.mov"
    with av.open(str(target), mode="w", format="mov") as output:
        video = output.add_stream("libx265", rate=12)
        video.width, video.height, video.pix_fmt = 320, 240, "yuv420p"
        video.options = {"x265-params": "log-level=error:pools=none"}
        for _ in range(24):
            frame = av.VideoFrame(320, 240, format="yuv420p")
            for index, plane in enumerate(frame.planes):
                plane.update(bytes([40 if index == 0 else 128]) * plane.buffer_size)
            for packet in video.encode(frame):
                output.mux(packet)
        for packet in video.encode():
            output.mux(packet)
    assert checked(target.read_bytes()) == (2.0, (320, 240))


@pytest.mark.parametrize("atom", [b"mvhd", b"mdhd", b"stts", b"ctts", b"stsz", b"stco", b"stsc"])
def test_forged_timing_counts_and_sample_bounds_fail_closed(clip, atom):
    data = bytearray(clip)
    index = data.index(atom)
    if atom in {b"mvhd", b"mdhd"}:
        scale = int.from_bytes(data[index + 16:index + 20], "big")
        data[index + 20:index + 24] = (scale * 3600).to_bytes(4, "big")
    elif atom == b"stts":
        data[index + 12:index + 16] = (100_000).to_bytes(4, "big")
    elif atom == b"ctts":
        data[index + 16:index + 20] = (2**30).to_bytes(4, "big")
    elif atom == b"stsz":
        data[index + 12:index + 16] = (100_000).to_bytes(4, "big")
    elif atom == b"stco":
        data[index + 12:index + 16] = (len(data) + 1).to_bytes(4, "big")
    elif atom == b"stsc":
        data[index + 16:index + 20] = (100_000).to_bytes(4, "big")
    with pytest.raises(ValueError):
        checked(data)


def test_short_forged_mvhd_and_mdhd_cannot_hide_long_sample_timestamps(tmp_path):
    data = bytearray(make_clip(tmp_path / "long.mp4", seconds=61).read_bytes())
    for atom in (b"mvhd", b"mdhd"):
        index = data.index(atom)
        scale = int.from_bytes(data[index + 16:index + 20], "big")
        data[index + 20:index + 24] = scale.to_bytes(4, "big")
    with pytest.raises(ValueError):
        checked(data)


def test_uniform_hours_long_composition_offset_cannot_hide_behind_short_span(clip):
    data = bytearray(clip)
    ctts, elst, mdhd = [data.index(kind) for kind in (b"ctts", b"elst", b"mdhd")]
    scale = int.from_bytes(data[mdhd + 16:mdhd + 20], "big")
    count = int.from_bytes(data[ctts + 8:ctts + 12], "big")
    for index in range(count):
        position = ctts + 16 + index * 8
        old = int.from_bytes(data[position:position + 4], "big")
        data[position:position + 4] = (old + 3600 * scale).to_bytes(4, "big")
    old = int.from_bytes(data[elst + 16:elst + 20], "big")
    data[elst + 16:elst + 20] = (old + 3600 * scale).to_bytes(4, "big")
    with pytest.raises(ValueError):
        checked(data)


@pytest.mark.parametrize("kind", [b"moof", b"cmov", b"mvex", b"uuid"])
def test_boxes_after_first_movie_are_checked_to_eof(clip, kind):
    data = clip + (8).to_bytes(4, "big") + kind
    with pytest.raises(ValueError):
        checked(data)


def test_signed_composition_offsets_are_accepted(clip):
    data = bytearray(clip)
    index = data.index(b"ctts")
    data[index + 4] = 1
    assert checked(data) == (2.0, (320, 240))


def test_negative_signed_composition_offsets_and_matching_edit_list_are_accepted(clip):
    data = bytearray(clip)
    ctts, mdhd, elst = [data.index(kind) for kind in (b"ctts", b"mdhd", b"elst")]
    scale = int.from_bytes(data[mdhd + 16:mdhd + 20], "big")
    shift = scale // 12
    data[ctts + 4] = 1
    count = int.from_bytes(data[ctts + 8:ctts + 12], "big")
    offsets = []
    for index in range(count):
        position = ctts + 16 + index * 8
        value = int.from_bytes(data[position:position + 4], "big") - shift
        data[position:position + 4] = value.to_bytes(4, "big", signed=True)
        offsets.append(value)
    assert min(offsets) < 0
    media_start = int.from_bytes(data[elst + 16:elst + 20], "big", signed=True) - shift
    data[elst + 16:elst + 20] = media_start.to_bytes(4, "big", signed=True)
    assert checked(data) == (2.0, (320, 240))


def test_common_leading_empty_edit_is_accepted(clip):
    data = bytearray(clip)
    positions = {kind: data.index(kind) for kind in (b"moov", b"trak", b"edts", b"elst", b"mvhd", b"tkhd")}
    mvhd, tkhd, elst = [positions[kind] for kind in (b"mvhd", b"tkhd", b"elst")]
    movie_scale = int.from_bytes(data[mvhd + 16:mvhd + 20], "big")
    delay = movie_scale // 10
    for position in (mvhd + 20, tkhd + 24):
        old = int.from_bytes(data[position:position + 4], "big")
        data[position:position + 4] = (old + delay).to_bytes(4, "big")
    count = int.from_bytes(data[elst + 8:elst + 12], "big")
    data[elst + 8:elst + 12] = (count + 1).to_bytes(4, "big")
    for kind in (b"moov", b"trak", b"edts", b"elst"):
        position = positions[kind] - 4
        old = int.from_bytes(data[position:position + 4], "big")
        data[position:position + 4] = (old + 12).to_bytes(4, "big")
    data[elst + 12:elst + 12] = delay.to_bytes(4, "big") + b"\xff\xff\xff\xff\0\1\0\0"
    assert checked(data) == (2.1, (320, 240))


def test_real_4k_h264_single_frame_is_not_rejected_by_codec_dimension_cap(tmp_path):
    import av
    target = tmp_path / "4k.mp4"
    with av.open(str(target), mode="w", format="mp4") as output:
        video = output.add_stream("libx264", rate=30)
        video.width, video.height, video.pix_fmt = 3840, 2160, "yuv420p"
        video.options = {"preset": "ultrafast", "threads": "1"}
        frame = av.VideoFrame(3840, 2160, format="yuv420p")
        for index, plane in enumerate(frame.planes):
            plane.update(bytes([40 if index == 0 else 128]) * plane.buffer_size)
        for packet in video.encode(frame):
            output.mux(packet)
        for packet in video.encode():
            output.mux(packet)
    duration, dimensions = checked(target.read_bytes())
    assert duration <= 0.04 and dimensions == (3840, 2160)


def test_oversized_h264_sps_cannot_hide_behind_small_sample_description():
    def ue(value):
        bits = bin(value + 1)[2:]
        return "0" * (len(bits) - 1) + bits
    bits = ue(0) + ue(0) + ue(0) + ue(0) + ue(1) + "0" + ue(512 - 1) + ue(135 - 1) + "11001"
    bits += "0" * ((8 - len(bits) % 8) % 8)
    sps = b"\x67\x42\0\x1e" + int(bits, 2).to_bytes(len(bits) // 8, "big")
    avcc = b"\1\x42\0\x1e\xff\xe1" + len(sps).to_bytes(2, "big") + sps + b"\0"
    entry = bytearray(78)
    entry[6:8], entry[24:26], entry[26:28] = b"\0\1", (320).to_bytes(2, "big"), (240).to_bytes(2, "big")
    entry += (len(avcc) + 8).to_bytes(4, "big") + b"avcC" + avcc
    with pytest.raises(ValueError, match="dimensions"):
        validation._codec_dimensions(b"avc1", bytes(entry))


@pytest.mark.parametrize("data", [b"", b"not-a-movie", b"\0\0\0\x08ftyp", b"\0\0\0\0moov"])
def test_truncated_or_ambiguous_files_raise_validation_error(data):
    with pytest.raises(ValueError):
        validation.mp4_bounded_metadata(Source(data), "source", len(data))


def test_declared_and_codec_dimensions_are_independently_bounded(clip, monkeypatch):
    data = bytearray(clip)
    index = data.index(b"avc1", data.index(b"stsd"))
    data[index + 28:index + 30] = (8192).to_bytes(2, "big")
    with pytest.raises(ValueError, match="dimensions"):
        checked(data)
    monkeypatch.setattr(validation, "MAX_PIXELS", 100)
    with pytest.raises(ValueError, match="dimensions"):
        checked(clip)


def test_preimport_rejection_never_calls_bunny(clip, monkeypatch):
    from test_social_media_cost_guards import video_row, ledger_with, Storage, Bunny
    data = bytearray(clip)
    index = data.index(b"mvhd")
    data[index + 20:index + 24] = (2**31).to_bytes(4, "big")
    source, row, bunny = Source(data), video_row(chat_source_bytes=len(data)), Bunny()
    storage = Storage()
    from dataclasses import replace
    storage.meta = replace(storage.meta, size=len(data))
    storage.read_object_range = source.read_object_range
    ledger = ledger_with(row)
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as error:
        ingest.complete_staged_video(row, storage, ledger, bunny)
    assert error.value.status_code == 400 and bunny.fetches == []
    assert ledger.get(row.id, row.user_id).status == "deletion_pending"
