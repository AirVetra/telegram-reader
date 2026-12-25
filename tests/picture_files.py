"""Synthetic pictures made by hand with the standard library (spec 050). No real photo.

`jpeg()` is a valid grey baseline JPEG of any size: every block is "DC difference 0, end of
block", with one-bit Huffman codes. `png()` is a valid grey PNG. Both take extra metadata parts.
"""

import struct
import zlib

GPS_MARK = b"GPS-SECRET-48.8584N"
CAMERA_MARK = b"SECRET-CAMERA-9000"
COMMENT_MARK = b"SECRET-COMMENT"
MARKS = (GPS_MARK, CAMERA_MARK, COMMENT_MARK)


def segment(marker: int, payload: bytes) -> bytes:
    return bytes((0xFF, marker)) + struct.pack(">H", len(payload) + 2) + payload


def _scan_data(width: int, height: int) -> bytes:
    bits = 2 * ((width + 7) // 8) * ((height + 7) // 8)
    whole, rest = divmod(bits, 8)
    tail = bytes([0xFF >> rest]) if rest else b""  # padded with ones
    return b"\0" * whole + tail


def jpeg(width: int = 16, height: int = 8, *, extra: bytes = b"", trailing: bytes = b"") -> bytes:
    one_code = bytes([1] + [0] * 15) + b"\0"  # one code of length 1, symbol 0
    return (
        b"\xff\xd8"
        + extra
        + segment(0xDB, b"\0" + b"\x01" * 64)
        + segment(0xC0, b"\x08" + struct.pack(">HH", height, width) + b"\x01\x01\x11\0")
        + segment(0xC4, b"\x00" + one_code)
        + segment(0xC4, b"\x10" + one_code)
        + segment(0xDA, b"\x01\x01\x00\x00\x3f\x00")
        + _scan_data(width, height)
        + b"\xff\xd9"
        + trailing
    )


def jpeg_metadata() -> bytes:
    """JFIF, EXIF with a GPS position and a camera, XMP, a colour profile and a comment."""
    return (
        segment(0xE0, b"JFIF\0\x01\x01\0\0\x01\0\x01\0\0")
        + segment(0xE1, b"Exif\0\0" + GPS_MARK + CAMERA_MARK)
        + segment(0xE1, b"http://ns.adobe.com/xap/1.0/\0" + GPS_MARK)
        + segment(0xE2, b"ICC_PROFILE\0\x01\x01" + CAMERA_MARK)
        + segment(0xED, b"Photoshop 3.0\0" + COMMENT_MARK)
        + segment(0xFE, COMMENT_MARK)
    )


def chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


PNG_START = b"\x89PNG\r\n\x1a\n"


def png(width: int = 16, height: int = 8, *, extra: bytes = b"", trailing: bytes = b"") -> bytes:
    head = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    rows = (b"\0" + b"\x80" * width) * height
    return (
        PNG_START
        + chunk(b"IHDR", head)
        + extra
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
        + trailing
    )


def png_metadata() -> bytes:
    return (
        chunk(b"tEXt", b"Comment\0" + COMMENT_MARK)
        + chunk(b"zTXt", b"Comment\0\0" + zlib.compress(COMMENT_MARK))
        + chunk(b"iTXt", b"XML:com.adobe.xmp\0\0\0\0\0" + GPS_MARK)
        + chunk(b"eXIf", GPS_MARK + CAMERA_MARK)
        + chunk(b"tIME", b"\x07\xea\x0c\x19\x0a\x00\x00")
        + chunk(b"iCCP", CAMERA_MARK + b"\0\0x")
    )
