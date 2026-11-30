from __future__ import annotations

import time

from app.core.media_storage import R2MediaStorage


MP4_DIMENSION_MAX_METADATA_BYTES = 512 * 1024
MP4_DIMENSION_MAX_TOP_LEVEL_BOXES = 32


def mp4_bounded_metadata(storage: R2MediaStorage, object_name: str,
                         object_size: int) -> tuple[float | None, tuple[int, int] | None]:
    """Read at most 512 KiB of movie headers, never the original video body.

    This is a pre-import duration check, not a claim to decode arbitrary user
    input. Bunny's finished duration and storage metadata are checked again.
    """
    if object_size <= 0:
        return None, None
    offset = 0
    deadline = time.monotonic() + 3.0
    for _ in range(MP4_DIMENSION_MAX_TOP_LEVEL_BOXES):
        if offset + 8 > object_size or time.monotonic() >= deadline:
            break
        header = storage.read_object_range(object_name, offset, min(object_size - 1, offset + 15))
        parsed = _box_header(header, 0, object_size - offset)
        if parsed is None:
            break
        size, kind, header_size = parsed
        if kind == b"moov":
            if size > MP4_DIMENSION_MAX_METADATA_BYTES or time.monotonic() >= deadline:
                break
            box = storage.read_object_range(object_name, offset, offset + size - 1)
            if len(box) != size:
                break
            return _duration_from_moov(box, header_size), _dimensions_from_moov(box, header_size)
        offset += size
    return None, None


def mp4_display_dimensions(
    storage: R2MediaStorage,
    object_name: str,
    object_size: int,
) -> tuple[int, int] | None:
    """Probe video-track geometry without downloading mdat/video samples.

    Only small top-level box headers and one bounded moov atom are read. An
    oversized or nonstandard movie stays unknown; no full-file fallback exists.
    """
    if object_size <= 0:
        return None
    offset = 0
    deadline = time.monotonic() + 3.0
    for _ in range(MP4_DIMENSION_MAX_TOP_LEVEL_BOXES):
        if offset + 8 > object_size or time.monotonic() >= deadline:
            break
        header = storage.read_object_range(object_name, offset, min(object_size - 1, offset + 15))
        parsed = _box_header(header, 0, object_size - offset)
        if parsed is None:
            return None
        size, kind, header_size = parsed
        if kind == b"moov":
            if size > MP4_DIMENSION_MAX_METADATA_BYTES or time.monotonic() >= deadline:
                return None
            box = storage.read_object_range(object_name, offset, offset + size - 1)
            if len(box) != size:
                return None
            return _dimensions_from_moov(box, header_size)
        offset += size
    return None


def _child_boxes(data: bytes, start: int, end: int):
    offset = start
    for _ in range(64):
        if offset + 8 > end:
            return
        parsed = _box_header(data, offset, end - offset)
        if parsed is None:
            return
        size, kind, header_size = parsed
        yield kind, offset + header_size, offset + size
        offset += size


def _dimensions_from_moov(data: bytes, header_size: int) -> tuple[int, int] | None:
    for kind, start, end in _child_boxes(data, header_size, len(data)):
        if kind != b"trak":
            continue
        tkhd = None
        video_track = False
        for track_kind, track_start, track_end in _child_boxes(data, start, end):
            if track_kind == b"tkhd":
                tkhd = data[track_start:track_end]
            elif track_kind == b"mdia":
                for media_kind, media_start, media_end in _child_boxes(data, track_start, track_end):
                    if (media_kind == b"hdlr" and media_end - media_start >= 12
                            and data[media_start + 8:media_start + 12] == b"vide"):
                        video_track = True
        if video_track and tkhd is not None:
            dimensions = _dimensions_from_tkhd(tkhd)
            if dimensions is not None:
                return dimensions
    return None


def _dimensions_from_tkhd(data: bytes) -> tuple[int, int] | None:
    if not data or data[0] not in {0, 1}:
        return None
    matrix_start = 40 if data[0] == 0 else 52
    width_start = matrix_start + 36
    if len(data) < width_start + 8:
        return None
    width_fixed = int.from_bytes(data[width_start:width_start + 4], "big")
    height_fixed = int.from_bytes(data[width_start + 4:width_start + 8], "big")
    width, height = round(width_fixed / 65536), round(height_fixed / 65536)
    if not 0 < width <= 32768 or not 0 < height <= 32768:
        return None
    matrix = [int.from_bytes(data[matrix_start + index:matrix_start + index + 4], "big", signed=True)
              for index in range(0, 36, 4)]
    a, b, u, c, d, v, _x, _y, w = matrix
    unit = 65536
    # Only orthogonal display transforms are supported; reject perspective,
    # scaling and shear rather than claiming an unverified natural size.
    if u != 0 or v != 0 or w != 1 << 30:
        return None
    if (abs(a), abs(b), abs(c), abs(d)) == (unit, 0, 0, unit):
        return width, height
    if (abs(a), abs(b), abs(c), abs(d)) == (0, unit, unit, 0):
        return height, width
    return None


def mp4_duration_seconds(
    storage: R2MediaStorage,
    object_name: str,
    object_size: int,
) -> float | None:
    if object_size <= 0:
        return None
    offset = 0
    boxes_checked = 0
    while offset + 8 <= object_size and boxes_checked < 64:
        header = storage.read_object_range(
            object_name,
            offset,
            min(object_size - 1, offset + 15),
        )
        parsed = _box_header(header, 0, object_size - offset)
        if parsed is None:
            return None
        box_size, box_type, header_size = parsed
        if box_type == b"moov":
            if box_size > 8 * 1024 * 1024:
                return None
            box = storage.read_object_range(
                object_name,
                offset,
                offset + box_size - 1,
            )
            return _duration_from_moov(box, header_size)
        offset += box_size
        boxes_checked += 1
    return None


def mp4_duration_from_bytes(data: bytes) -> float | None:
    parsed = _box_header(data, 0, len(data))
    if parsed is None:
        return None
    box_size, box_type, header_size = parsed
    if box_size > len(data):
        return None
    if box_type == b"moov":
        return _duration_from_moov(data[:box_size], header_size)
    if box_type == b"mvhd":
        return _duration_from_mvhd(data[:box_size], header_size)
    return None


def _duration_from_moov(data: bytes, header_size: int) -> float | None:
    offset = header_size
    while offset + 8 <= len(data):
        parsed = _box_header(data, offset, len(data) - offset)
        if parsed is None:
            return None
        box_size, box_type, child_header_size = parsed
        if offset + box_size > len(data):
            return None
        if box_type == b"mvhd":
            return _duration_from_mvhd(
                data[offset : offset + box_size],
                child_header_size,
            )
        offset += box_size
    return None


def _duration_from_mvhd(data: bytes, header_size: int) -> float | None:
    if header_size + 20 > len(data):
        return None
    version = data[header_size]
    if version == 0:
        timescale_offset = header_size + 12
        duration_offset = header_size + 16
        duration_size = 4
    elif version == 1:
        timescale_offset = header_size + 24
        duration_offset = header_size + 28
        duration_size = 8
    else:
        return None
    if duration_offset + duration_size > len(data):
        return None
    timescale = int.from_bytes(
        data[timescale_offset : timescale_offset + 4],
        "big",
    )
    duration = int.from_bytes(
        data[duration_offset : duration_offset + duration_size],
        "big",
    )
    if timescale <= 0:
        return None
    return duration / timescale


def _box_header(
    data: bytes,
    offset: int,
    available_size: int,
) -> tuple[int, bytes, int] | None:
    if offset + 8 > len(data):
        return None
    short_size = int.from_bytes(data[offset : offset + 4], "big")
    box_type = data[offset + 4 : offset + 8]
    header_size = 8
    if short_size == 1:
        if offset + 16 > len(data):
            return None
        box_size = int.from_bytes(data[offset + 8 : offset + 16], "big")
        header_size = 16
    elif short_size == 0:
        box_size = available_size
    else:
        box_size = short_size
    if box_size < header_size or box_size > available_size:
        return None
    return box_size, box_type, header_size
