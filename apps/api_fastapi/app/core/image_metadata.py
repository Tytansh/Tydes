"""Small image-header probes: no pixel decoding or whole-object downloads."""
from __future__ import annotations


IMAGE_HEADER_MAX_BYTES = 256 * 1024
_JPEG_START_OF_FRAME = {
    0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
    0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
}


def image_display_dimensions(data: bytes, content_type: str) -> tuple[int, int]:
    """Read the display-oriented size of a standard JPEG, PNG or WebP header.

    The caller bounds input to IMAGE_HEADER_MAX_BYTES. Truncated/unsupported
    headers fail closed rather than returning a guessed layout ratio.
    """
    data = data[:IMAGE_HEADER_MAX_BYTES]
    dimensions = None
    orientation = 1
    if (content_type == "image/png" and len(data) >= 33
            and data[:8] == b"\x89PNG\r\n\x1a\n"
            and data[8:16] == b"\x00\x00\x00\rIHDR"):
        dimensions = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
        offset = 8
        while offset + 12 <= len(data):
            length = int.from_bytes(data[offset:offset + 4], "big")
            tag = data[offset + 4:offset + 8]
            if offset + 12 + length > len(data):
                break
            if tag == b"eXIf":
                orientation = _exif_orientation(data[offset + 8:offset + 8 + length])
                break
            if tag == b"IDAT":
                break
            offset += length + 12
    elif content_type == "image/jpeg" and data.startswith(b"\xff\xd8"):
        offset = 2
        header_complete = False
        while offset < len(data):
            if data[offset] != 0xFF:
                break
            while offset < len(data) and data[offset] == 0xFF:
                offset += 1
            if offset >= len(data):
                break
            marker = data[offset]
            offset += 1
            if marker in {0xD9, 0xDA}:
                header_complete = True
                break
            if offset + 2 > len(data):
                break
            if marker == 0x01 or 0xD0 <= marker <= 0xD8:
                continue
            length = int.from_bytes(data[offset:offset + 2], "big")
            if length < 2 or offset + length > len(data):
                break
            segment = data[offset + 2:offset + length]
            if marker == 0xE1 and segment.startswith(b"Exif\x00\x00"):
                orientation = _exif_orientation(segment[6:])
            elif marker in _JPEG_START_OF_FRAME:
                if length < 11:
                    break
                dimensions = (int.from_bytes(data[offset + 5:offset + 7], "big"),
                              int.from_bytes(data[offset + 3:offset + 5], "big"))
            offset += length
        if not header_complete:
            dimensions = None
    elif (content_type == "image/webp" and data.startswith(b"RIFF")
          and data[8:12] == b"WEBP"):
        offset, canvas, needs_exif, saw_exif = 12, None, False, False
        while offset + 8 <= len(data):
            tag = data[offset:offset + 4]
            length = int.from_bytes(data[offset + 4:offset + 8], "little")
            start = offset + 8
            if tag == b"VP8X" and length >= 10 and start + 10 <= len(data):
                if data[start] & 0x02:
                    raise ValueError("Animated photos are not supported. Send a short video instead.")
                needs_exif = bool(data[start] & 0x08)
                canvas = (1 + int.from_bytes(data[start + 4:start + 7], "little"),
                          1 + int.from_bytes(data[start + 7:start + 10], "little"))
            elif (tag == b"VP8 " and length >= 10 and start + 10 <= len(data)
                  and data[start + 3:start + 6] == b"\x9d\x01\x2a"):
                dimensions = (int.from_bytes(data[start + 6:start + 8], "little") & 0x3FFF,
                              int.from_bytes(data[start + 8:start + 10], "little") & 0x3FFF)
            elif tag == b"VP8L" and length >= 5 and start + 5 <= len(data) and data[start] == 0x2F:
                packed = int.from_bytes(data[start + 1:start + 5], "little")
                dimensions = 1 + (packed & 0x3FFF), 1 + ((packed >> 14) & 0x3FFF)
            elif tag == b"EXIF" and start + length <= len(data):
                exif = data[start:start + length]
                orientation = _exif_orientation(exif[6:] if exif.startswith(b"Exif\x00\x00") else exif)
                saw_exif = True
            offset = start + length + length % 2
        if dimensions is not None and canvas is not None and dimensions != canvas:
            dimensions = None
        if needs_exif and not saw_exif:
            dimensions = None
    if (dimensions is None or min(dimensions) <= 0
            or max(dimensions) > 32768):
        raise ValueError("Could not verify photo dimensions. Export as a standard JPEG, PNG, or WebP and retry.")
    return dimensions[::-1] if orientation in {5, 6, 7, 8} else dimensions


def _exif_orientation(tiff: bytes) -> int:
    if len(tiff) < 8 or tiff[:2] not in {b"II", b"MM"}:
        return 1
    order = "little" if tiff[:2] == b"II" else "big"
    if int.from_bytes(tiff[2:4], order) != 42:
        return 1
    offset = int.from_bytes(tiff[4:8], order)
    if offset < 8 or offset + 2 > len(tiff):
        return 1
    entries = int.from_bytes(tiff[offset:offset + 2], order)
    # An EXIF IFD has bounded header bytes; never follow arbitrary pointers.
    for index in range(min(entries, (len(tiff) - offset - 2) // 12)):
        start = offset + 2 + index * 12
        if int.from_bytes(tiff[start:start + 2], order) != 0x0112:
            continue
        if (int.from_bytes(tiff[start + 2:start + 4], order) == 3
                and int.from_bytes(tiff[start + 4:start + 8], order) == 1):
            value = int.from_bytes(tiff[start + 8:start + 10], order)
            return value if 1 <= value <= 8 else 1
    return 1
