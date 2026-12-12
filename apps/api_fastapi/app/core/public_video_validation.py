"""Bounded ISO-BMFF proof before public Bunny imports.

Only box headers, movie metadata and codec parameter sets are read. No video
samples are downloaded or decoded by Render. This is deliberately narrower
than a general media player: fragmented, external-reference and ambiguous files
must be re-exported. Provider spending still requires provider-side controls.
"""
from __future__ import annotations

from fractions import Fraction
import time

from app.core.video_metadata import _box_header, _dimensions_from_tkhd

MAX_METADATA_BYTES = 512 * 1024
MAX_VIDEO_FRAMES = 14520  # 60.5 s at 240 fps; do not trust mvhd alone.
MAX_PIXELS = 4096 * 2304
MAX_EDGE = 4096
MAX_SECONDS = Fraction(121, 2)


def _require(condition, message="Video metadata is inconsistent. Re-export as H.264/HEVC MP4 or MOV."):
    if not condition:
        raise ValueError(message)


def _boxes(data, start=0, end=None):
    end = len(data) if end is None else end
    count = 0
    while start < end:
        count += 1
        _require(count <= 256)
        parsed = _box_header(data, start, end - start)
        _require(parsed is not None)
        size, kind, header = parsed
        _require(start + size <= len(data) and kind not in {b"cmov", b"mvex", b"moof"})
        yield kind, data[start + header:start + size]
        start += size
    _require(start == end)


def _one(boxes, kind, *, optional=False):
    found = [payload for name, payload in boxes if name == kind]
    _require(len(found) == 1 or (optional and not found))
    return found[0] if found else None


def _timing(data):
    _require(data is not None and data[0:1] in {b"\0", b"\1"})
    position, size = (12, 4) if data[0] == 0 else (20, 8)
    _require(len(data) >= position + 4 + size)
    scale = int.from_bytes(data[position:position + 4], "big")
    duration = int.from_bytes(data[position + 4:position + 4 + size], "big")
    _require(0 < scale <= 1_000_000_000 and 0 < duration)
    _require(Fraction(duration, scale) <= MAX_SECONDS, "Videos can be up to 60 seconds long. Trim this clip and try again.")
    return scale, duration


def _table(data, width, *, versions=(0,)):
    _require(data is not None and len(data) >= 8 and data[0] in versions)
    count = int.from_bytes(data[4:8], "big")
    _require(0 < count <= MAX_METADATA_BYTES // width and len(data) == 8 + width * count)
    return [data[index:index + width] for index in range(8, len(data), width)]


def _dimensions(width, height):
    _require(0 < width <= MAX_EDGE and 0 < height <= MAX_EDGE and width * height <= MAX_PIXELS,
             "Video dimensions exceed 4K. Re-export at 4K or lower.")


class _Bits:
    def __init__(self, data):
        self.data, self.position = data, 0

    def read(self, count):
        _require(0 <= count <= 96 and self.position + count <= len(self.data) * 8)
        value = 0
        for _ in range(count):
            value = value * 2 + ((self.data[self.position // 8] >> (7 - self.position % 8)) & 1)
            self.position += 1
        return value

    def ue(self):
        zeros = 0
        while not self.read(1):
            zeros += 1
            _require(zeros <= 31)
        return (1 << zeros) - 1 + self.read(zeros)

    def se(self):
        value = self.ue()
        return (value + 1) // 2 if value & 1 else -(value // 2)


def _rbsp(data):
    # Emulation-prevention bytes are part of the NAL representation, not bits.
    output, zeros = bytearray(), 0
    for index, value in enumerate(data):
        if zeros >= 2:
            if value == 3:
                _require(index + 1 < len(data) and data[index + 1] <= 3)
                zeros = 0
                continue
            _require(value > 2)
        output.append(value)
        zeros = zeros + 1 if value == 0 else 0
    return bytes(output)


def _h264_dimensions(nal):
    _require(nal and nal[0] & 31 == 7)
    bits = _Bits(_rbsp(nal[1:]))
    profile = bits.read(8)
    bits.read(16)
    bits.ue()  # seq_parameter_set_id
    chroma, separate = 1, 0
    if profile in {100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135}:
        chroma = bits.ue()
        _require(chroma <= 3)
        if chroma == 3:
            separate = bits.read(1)
        _require(bits.ue() <= 6 and bits.ue() <= 6)  # <=14-bit components
        bits.read(1)
        if bits.read(1):
            for index in range(12 if chroma == 3 else 8):
                if bits.read(1):
                    last = current = 8
                    for _ in range(16 if index < 6 else 64):
                        if current:
                            current = (last + bits.se() + 256) % 256
                        last = current or last
    _require(bits.ue() <= 12)
    order = bits.ue()
    _require(order <= 2)
    if order == 0:
        _require(bits.ue() <= 12)
    elif order == 1:
        bits.read(1)
        bits.se()
        bits.se()
        cycle = bits.ue()
        _require(cycle <= 256)
        for _ in range(cycle):
            bits.se()
    _require(bits.ue() <= 32)
    bits.read(1)
    width, height = (bits.ue() + 1) * 16, (bits.ue() + 1) * 16
    frame_only = bits.read(1)
    height *= 2 - frame_only
    _dimensions(width, height)
    if not frame_only:
        bits.read(1)
    bits.read(1)
    if bits.read(1):
        left, right, top, bottom = [bits.ue() for _ in range(4)]
        chroma_array = 0 if separate else chroma
        x = 2 if chroma_array in {1, 2} else 1
        y = (2 if chroma_array == 1 else 1) * (2 - frame_only)
        width -= (left + right) * x
        height -= (top + bottom) * y
    _dimensions(width, height)
    return width, height


def _hevc_dimensions(nal):
    _require(len(nal) > 2 and (nal[0] >> 1) & 63 == 33)
    bits = _Bits(_rbsp(nal[2:]))
    bits.read(4)
    layers = bits.read(3)
    _require(layers <= 6)
    bits.read(1)
    bits.read(96)  # general profile/compatibility/constraints/level
    flags = [(bits.read(1), bits.read(1)) for _ in range(layers)]
    if layers:
        bits.read((8 - layers) * 2)
    for profile, level in flags:
        if profile:
            bits.read(88)
        if level:
            bits.read(8)
    bits.ue()
    chroma = bits.ue()
    _require(chroma <= 3)
    separate = bits.read(1) if chroma == 3 else 0
    width, height = bits.ue(), bits.ue()
    _dimensions(width, height)
    if bits.read(1):
        left, right, top, bottom = [bits.ue() for _ in range(4)]
        x = 2 if not separate and chroma in {1, 2} else 1
        y = 2 if not separate and chroma == 1 else 1
        width -= (left + right) * x
        height -= (top + bottom) * y
    _dimensions(width, height)
    return width, height


def _codec_dimensions(kind, entry):
    _require(kind in {b"avc1", b"avc3", b"hvc1", b"hev1"} and len(entry) >= 78)
    declared = int.from_bytes(entry[24:26], "big"), int.from_bytes(entry[26:28], "big")
    _dimensions(*declared)
    config = _one(list(_boxes(entry, 78)), b"avcC" if kind in {b"avc1", b"avc3"} else b"hvcC")
    dimensions = []
    if kind in {b"avc1", b"avc3"}:
        _require(len(config) >= 7 and config[0] == 1 and config[4] & 3 in {0, 1, 3})
        offset, count = 6, config[5] & 31
        _require(0 < count <= 16)
        for _ in range(count):
            _require(offset + 2 <= len(config))
            size = int.from_bytes(config[offset:offset + 2], "big")
            offset += 2
            _require(0 < size <= len(config) - offset)
            dimensions.append(_h264_dimensions(config[offset:offset + size]))
            offset += size
    else:
        _require(len(config) >= 23 and config[0] == 1)
        offset = 23
        for _ in range(config[22]):
            _require(offset + 3 <= len(config))
            nal_type, count = config[offset] & 63, int.from_bytes(config[offset + 1:offset + 3], "big")
            offset += 3
            _require(count <= 128)
            for _ in range(count):
                _require(offset + 2 <= len(config))
                size = int.from_bytes(config[offset:offset + 2], "big")
                offset += 2
                _require(0 < size <= len(config) - offset)
                if nal_type == 33:
                    dimensions.append(_hevc_dimensions(config[offset:offset + size]))
                offset += size
        _require(offset == len(config))
    _require(dimensions and all(value == declared for value in dimensions))
    return declared


def _sample_ranges(stbl, sample_count, mdats):
    stsz = _one(stbl, b"stsz")
    _require(len(stsz) >= 12 and stsz[0] == 0)
    fixed, count = int.from_bytes(stsz[4:8], "big"), int.from_bytes(stsz[8:12], "big")
    _require(count == sample_count and len(stsz) == 12 + (0 if fixed else 4 * count))
    sizes = None if fixed else [int.from_bytes(stsz[i:i + 4], "big") for i in range(12, len(stsz), 4)]
    _require(fixed > 0 or all(size > 0 for size in sizes))
    stco, co64 = _one(stbl, b"stco", optional=True), _one(stbl, b"co64", optional=True)
    _require((stco is None) != (co64 is None))
    offsets = [int.from_bytes(value, "big") for value in _table(stco or co64, 4 if stco else 8)]
    runs = [tuple(int.from_bytes(value[i:i + 4], "big") for i in (0, 4, 8))
            for value in _table(_one(stbl, b"stsc"), 12)]
    _require(runs[0][0] == 1 and all(0 < run[0] <= len(offsets) and run[1] > 0 and run[2] == 1 for run in runs)
             and all(a[0] < b[0] for a, b in zip(runs, runs[1:])))
    sample, run_index, ranges = 0, 0, []
    for index, offset in enumerate(offsets, 1):
        if run_index + 1 < len(runs) and runs[run_index + 1][0] == index:
            run_index += 1
        chunk_count = runs[run_index][1]
        _require(sample + chunk_count <= count)
        size = fixed * chunk_count if fixed else sum(sizes[sample:sample + chunk_count])
        _require(size > 0 and any(start <= offset and offset + size <= end for start, end in mdats),
                 "Video sample references are outside the uploaded file.")
        ranges.append((offset, offset + size))
        sample += chunk_count
    _require(sample == count)
    return ranges


def _track(data, movie_scale, mdats):
    boxes = list(_boxes(data))
    tkhd = _one(boxes, b"tkhd")
    _require(len(tkhd) >= 84 and tkhd[0] in {0, 1})
    _require(len(tkhd) >= (84 if tkhd[0] == 0 else 96))
    position, width = (20, 4) if tkhd[0] == 0 else (28, 8)
    track_duration = int.from_bytes(tkhd[position:position + width], "big")
    _require(0 < Fraction(track_duration, movie_scale) <= MAX_SECONDS)
    mdia = list(_boxes(_one(boxes, b"mdia")))
    scale, duration = _timing(_one(mdia, b"mdhd"))
    handler = _one(mdia, b"hdlr")
    _require(len(handler) >= 12)
    video = handler[8:12] == b"vide"
    minf = list(_boxes(_one(mdia, b"minf")))
    dref = _one(list(_boxes(_one(minf, b"dinf"))), b"dref")
    _require(len(dref) >= 8 and dref[:8] == b"\0\0\0\0\0\0\0\1")
    references = list(_boxes(dref, 8))
    _require(len(references) == 1 and references[0] == (b"url ", b"\0\0\0\1"),
             "Videos must contain their own media, not external references.")
    stbl = list(_boxes(_one(minf, b"stbl")))
    stsd = _one(stbl, b"stsd")
    _require(len(stsd) >= 8 and stsd[:8] == b"\0\0\0\0\0\0\0\1")
    descriptions = list(_boxes(stsd, 8))
    _require(len(descriptions) == 1 and len(descriptions[0][1]) >= 8
             and descriptions[0][1][6:8] == b"\0\1")
    dimensions = _codec_dimensions(*descriptions[0]) if video else None
    if video:
        display = _dimensions_from_tkhd(tkhd)
        _require(display is not None)
        _dimensions(*display)
        dimensions = display
    stts = _table(_one(stbl, b"stts"), 8)
    runs = [(int.from_bytes(item[:4], "big"), int.from_bytes(item[4:], "big")) for item in stts]
    count = sum(run[0] for run in runs)
    ticks = sum(run[0] * run[1] for run in runs)
    _require(all(n > 0 and delta > 0 for n, delta in runs) and count > 0)
    _require(count <= (MAX_VIDEO_FRAMES if video else 6_000_000)
             and Fraction(ticks, scale) <= MAX_SECONDS,
             "Video sample count or duration exceeds the upload limit.")
    _require(ticks == duration, "Video track duration does not match its sample timestamps.")
    _require(not video or Fraction(count * scale, ticks) <= 240)
    presentation_start, presentation_end = 0, ticks
    ctts = _one(stbl, b"ctts", optional=True)
    if ctts is not None:
        _require(count <= MAX_VIDEO_FRAMES)
        offsets = []
        for entry in _table(ctts, 8, versions=(0, 1)):
            n = int.from_bytes(entry[:4], "big")
            offset = int.from_bytes(entry[4:], "big", signed=ctts[0] == 1)
            _require(0 < n <= count and len(offsets) + n <= count)
            _require(Fraction(abs(offset), scale) <= MAX_SECONDS,
                     "Video composition timestamps exceed the upload limit.")
            offsets.extend([offset] * n)
        _require(len(offsets) == count)
        durations = [delta for n, delta in runs for _ in range(n)]
        clock, starts, ends = 0, [], []
        for delta, offset in zip(durations, offsets):
            starts.append(clock + offset)
            ends.append(clock + offset + delta)
            clock += delta
        presentation_start, presentation_end = min(starts), max(ends)
        _require(Fraction(presentation_end - presentation_start, scale) <= MAX_SECONDS,
                 "Video presentation timestamps exceed 60 seconds.")
    edits = _one(boxes, b"edts", optional=True)
    if edits is not None:
        elst = _one(list(_boxes(edits)), b"elst")
        _require(elst is not None and len(elst) >= 8)
        elapsed, media_seen = 0, False
        for entry in _table(elst, 12 if elst[0] == 0 else 20, versions=(0, 1)):
            width = 4 if elst[0] == 0 else 8
            segment = int.from_bytes(entry[:width], "big")
            start = int.from_bytes(entry[width:width * 2], "big", signed=True)
            _require(entry[width * 2:] == b"\0\1\0\0")  # normal playback rate only
            elapsed += segment
            _require(Fraction(elapsed, movie_scale) <= MAX_SECONDS)
            if start == -1:
                _require(not media_seen)  # ordinary leading empty edit is safe
            else:
                media_seen = True
                _require(start >= 0 and start >= presentation_start
                         and Fraction(start, scale) <= MAX_SECONDS
                         and Fraction(start, scale) + Fraction(segment, movie_scale)
                         <= Fraction(presentation_end + 1, scale) + Fraction(1, movie_scale))
        _require(media_seen and elapsed == track_duration)
    else:
        _require(abs(Fraction(track_duration, movie_scale) - Fraction(ticks, scale)) <= Fraction(1, movie_scale))
    return video, dimensions, track_duration, _sample_ranges(stbl, count, mdats)


def mp4_bounded_metadata(storage, object_name, object_size):
    """Validate every container/timeline before allowing a provider Fetch."""
    _require(0 < object_size <= 250 * 1024 * 1024)
    deadline, offset, movie, mdats, ftyp = time.monotonic() + 3.0, 0, None, [], False
    for _ in range(128):
        if offset == object_size:
            break
        _require(time.monotonic() < deadline and offset + 8 <= object_size)
        header = storage.read_object_range(object_name, offset, min(object_size - 1, offset + 15))
        parsed = _box_header(header, 0, object_size - offset)
        _require(parsed is not None)
        size, kind, header_size = parsed
        _require(kind in {b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide"},
                 "Fragmented or unusual videos must be exported as a standard MP4/MOV.")
        if kind == b"moov":
            _require(movie is None and size <= MAX_METADATA_BYTES)
            data = storage.read_object_range(object_name, offset, offset + size - 1)
            _require(len(data) == size)
            movie = data[header_size:]
        elif kind == b"mdat":
            mdats.append((offset + header_size, offset + size))
        elif kind == b"ftyp":
            _require(not ftyp and size <= 512)
            ftyp = True
        offset += size
    _require(offset == object_size and movie is not None and mdats and ftyp)
    boxes = list(_boxes(movie))
    movie_scale, movie_duration = _timing(_one(boxes, b"mvhd"))
    tracks = [data for kind, data in boxes if kind == b"trak"]
    _require(0 < len(tracks) <= 8 and time.monotonic() < deadline)
    checked = [_track(data, movie_scale, mdats) for data in tracks]
    _require(sum(video for video, *_ in checked) == 1)
    _require(max(duration for _, _, duration, _ in checked) == movie_duration)
    ranges = sorted(item for _, _, _, values in checked for item in values)
    _require(all(previous[1] <= following[0] for previous, following in zip(ranges, ranges[1:])),
             "Video sample ranges overlap or are ambiguous.")
    _require(time.monotonic() < deadline)
    dimensions = next(dimensions for video, dimensions, *_ in checked if video)
    return float(Fraction(movie_duration, movie_scale)), dimensions
