"""Which picture of a message to show, and how to clean it (spec 050, technical spec 2.3).

A leaf module like `attachments`: no Telegram client, no third-party package, no input or
output. It never decodes pixels. `clean` walks the structure of a JPEG or PNG file, builds a
new file from the parts that are needed to show it, and refuses anything it does not expect.
The compressed data of a PNG is unpacked only to check its length, and is not kept.
"""

import struct
import zlib
from dataclasses import dataclass
from typing import NamedTuple

from tg_reader.errors import (
    HAS_TIMER,
    NO_PICTURE,
    PICTURE_IN_PREVIEW,
    PICTURE_TOO_LARGE,
    PICTURE_TYPE_NOT_SUPPORTED,
    PROTECTED_MESSAGE,
    RICH_FILES_NOT_READ,
)
from tg_reader.telegram.models import AttachmentFacts, PictureSize

MAX_PHOTO_SIDE = 1600  # longer side of the photo size that is chosen
MAX_FILE_SIDE = 3000  # longer side of a picture sent as a file (the API's safe size)
MAX_ALL_BYTES = 600_000  # picture bytes of one answer: 800,000 characters as base64
MAX_FILE_DOWNLOAD = 2 * 1024 * 1024  # a larger file is not fetched; Telegram's copy is used
_MAX_SEGMENTS = 1_000
_MAX_CHUNKS = 10_000

_PNG_START = b"\x89PNG\r\n\x1a\n"
# Chunks kept besides IHDR, PLTE, IDAT, IEND and tRNS: colour values of a fixed length.
_PNG_FIXED = {b"gAMA": 4, b"cHRM": 32, b"sRGB": 1}
_PNG_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
_PNG_TRANSPARENCY = {0: 2, 2: 6}  # the bytes of tRNS for grey and RGB; indexed: up to the palette
# Adam7: the first column and row and the step of each pass of an interlaced PNG.
_ADAM7 = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2),
          (0, 1, 1, 2))  # fmt: skip
_UNPACK_PIECE = 64 * 1024
_PNG_DEPTHS = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
_JPEG_FRAMES = (0xC0, 0xC1, 0xC2)  # baseline, extended and progressive, Huffman coded


class BadStructure(Exception):
    """The file is not a JPEG or PNG built as expected."""


@dataclass(frozen=True)
class Cleaned:
    """The new file and what its header says."""

    data: bytes
    mime: str  # "image/jpeg" or "image/png"
    width: int
    height: int


def clean(data: bytes) -> Cleaned:
    """The picture without metadata, or `BadStructure`."""
    if data.startswith(b"\xff\xd8"):
        return _clean_jpeg(data)
    if data.startswith(_PNG_START):
        return _clean_png(data)
    raise BadStructure("not a JPEG or PNG")


def classify(facts: AttachmentFacts, chat_protected: bool) -> str | None:
    """The line to show in place of the picture, or `None` when it can be fetched: protected
    message or chat, timer, what the message carries."""
    if facts.protected or chat_protected:
        return PROTECTED_MESSAGE
    if facts.timer:
        return HAS_TIMER
    picture = facts.picture
    if picture is None:
        return RICH_FILES_NOT_READ if facts.message.has_rich_files else NO_PICTURE
    if picture.kind == "preview":
        return PICTURE_IN_PREVIEW
    if picture.kind == "other":
        return PICTURE_TYPE_NOT_SUPPORTED
    if picture.kind == "photo" and not picture.sizes:
        return PICTURE_TOO_LARGE
    return None


def share(left: int, pictures_left: int) -> int:
    """The bytes the next picture may take: an equal share of what is left, so what one picture
    does not use goes to the next."""
    return left // pictures_left


def usable_sizes(sizes: tuple[PictureSize, ...], budget: int) -> list[PictureSize]:
    """The sizes Telegram offers that are at most 1,600 pixels on the longer side and stated to
    fit in `budget`, largest first."""
    fit = [s for s in sizes if max(s.width, s.height) <= MAX_PHOTO_SIDE and s.size <= budget]
    return sorted(fit, key=lambda s: (s.width * s.height, s.size), reverse=True)


# --- JPEG ------------------------------------------------------------------------------------


def _clean_jpeg(data: bytes) -> Cleaned:
    out = bytearray(b"\xff\xd8")
    at = 2
    frame: tuple[int, int] | None = None
    scans = 0
    tables: set[int] = set()  # the markers of the tables seen so far (DQT, DHT)
    for _ in range(_MAX_SEGMENTS):
        if data[at : at + 1] != b"\xff":
            raise BadStructure("marker expected")
        while data[at : at + 1] == b"\xff":  # fill bytes
            at += 1
        if at >= len(data):
            raise BadStructure("cut")
        marker = data[at]
        at += 1
        if marker == 0xD9:
            if frame is None or not scans:
                raise BadStructure("no picture")
            out += b"\xff\xd9"  # anything after the end is dropped
            return Cleaned(bytes(out), "image/jpeg", *frame)
        length = int.from_bytes(data[at : at + 2], "big")
        if length < 2 or at + length > len(data):
            raise BadStructure("segment length")
        payload = data[at + 2 : at + length]
        at += length
        keep = True
        if marker in _JPEG_FRAMES:
            if frame is not None:
                raise BadStructure("two frames")
            frame = _jpeg_frame(payload)
        elif marker == 0xDB:
            _check_quantization(payload)
            tables.add(marker)
        elif marker == 0xC4:
            _check_huffman(payload)
            tables.add(marker)
        elif marker == 0xDD:
            if len(payload) != 2:
                raise BadStructure("restart interval")
        elif marker == 0xDA:
            if frame is None or not payload or len(payload) != 4 + 2 * payload[0]:
                raise BadStructure("scan header")
            if tables != {0xDB, 0xC4}:
                raise BadStructure("tables missing")
            scans += 1
        elif 0xE0 <= marker <= 0xEF or marker == 0xFE:
            # Metadata. Only Adobe's colour marker, of its fixed form, is needed to show it.
            keep = marker == 0xEE and len(payload) == 12 and payload.startswith(b"Adobe")
        else:
            raise BadStructure("unexpected marker")
        if keep:
            out += bytes((0xFF, marker)) + length.to_bytes(2, "big") + payload
        if marker == 0xDA:
            end = _end_of_scan(data, at)
            out += data[at:end]
            at = end
    raise BadStructure("too many segments")


def _jpeg_frame(payload: bytes) -> tuple[int, int]:
    if len(payload) < 6 or payload[0] != 8 or payload[5] not in (1, 3, 4):
        raise BadStructure("frame")
    if len(payload) != 6 + 3 * payload[5]:
        raise BadStructure("frame length")
    height, width = struct.unpack(">HH", payload[1:5])
    if not width or not height:
        raise BadStructure("size")
    return width, height


def _check_quantization(payload: bytes) -> None:
    at = 0
    while at < len(payload):
        precision = payload[at] >> 4
        if precision > 1:
            raise BadStructure("quantization table")
        at += 1 + 64 * (precision + 1)
    if at != len(payload) or not payload:
        raise BadStructure("quantization table")


def _check_huffman(payload: bytes) -> None:
    at = 0
    while at + 17 <= len(payload):
        at += 17 + sum(payload[at + 1 : at + 17])
    if at != len(payload) or not payload:
        raise BadStructure("huffman table")


def _end_of_scan(data: bytes, at: int) -> int:
    """Where the compressed data that starts at `at` ends: at the next marker that is not a
    stuffed zero or a restart marker."""
    while True:
        at = data.find(b"\xff", at)
        if at < 0 or at + 1 >= len(data):
            raise BadStructure("scan not ended")
        following = data[at + 1]
        if following == 0 or 0xD0 <= following <= 0xD7:
            at += 2
        elif following == 0xFF:
            at += 1
        else:
            return at


# --- PNG -------------------------------------------------------------------------------------


def _clean_png(data: bytes) -> Cleaned:
    out = bytearray(_PNG_START)
    at = len(_PNG_START)
    header: _PngHeader | None = None
    seen: set[bytes] = set()
    previous = b""
    colours = 0  # entries of the palette
    packed: list[bytes] = []  # the data chunks
    for _ in range(_MAX_CHUNKS):
        if at + 12 > len(data):
            raise BadStructure("cut")
        length = int.from_bytes(data[at : at + 4], "big")
        kind = data[at + 4 : at + 8]
        end = at + 12 + length
        if end > len(data) or not (kind.isalpha() and len(kind) == 4):
            raise BadStructure("chunk")
        body = data[at + 8 : end - 4]
        if zlib.crc32(data[at + 4 : end - 4]) != int.from_bytes(data[end - 4 : end], "big"):
            raise BadStructure("checksum")
        whole = data[at:end]
        at = end
        if (header is None) != (kind == b"IHDR"):
            raise BadStructure("header")
        keep = True
        if header is None:
            header = _png_header(body)
        elif kind == b"PLTE":
            entries = length // 3
            if kind in seen or b"IDAT" in seen or b"tRNS" in seen or length % 3:
                raise BadStructure("palette")
            if header.colour in (0, 4) or not 0 < entries <= 256:
                raise BadStructure("palette")
            if header.colour == 3 and entries > 2**header.depth:
                raise BadStructure("palette")
            colours = entries
            keep = header.colour == 3  # of a colour picture it is only a suggestion
        elif kind == b"tRNS":
            if kind in seen or b"IDAT" in seen:
                raise BadStructure("transparency")
            fits = (
                0 < length <= colours
                if header.colour == 3
                else length == _PNG_TRANSPARENCY.get(header.colour)
            )
            if not fits:
                raise BadStructure("transparency")
        elif kind == b"IDAT":
            if b"IDAT" in seen and previous != b"IDAT":
                raise BadStructure("data not together")
            if header.colour == 3 and not colours:
                raise BadStructure("no palette")
            packed.append(body)
        elif kind == b"IEND":
            if length or b"IDAT" not in seen:
                raise BadStructure("end")
            # A larger picture is never passed on, so its data is not unpacked.
            if max(header.width, header.height) <= MAX_FILE_SIDE:
                _check_image_data(packed, _png_data_length(header))
            out += whole  # anything after the end is dropped
            return Cleaned(bytes(out), "image/png", header.width, header.height)
        elif kind in _PNG_FIXED:
            keep = length == _PNG_FIXED[kind] and kind not in seen and b"IDAT" not in seen
        elif kind[0] & 0x20:  # a small first letter: not needed to show the picture
            keep = False
        else:
            raise BadStructure("unknown critical chunk")
        if keep:
            out += whole
        seen.add(kind)
        previous = kind
    raise BadStructure("too many chunks")


class _PngHeader(NamedTuple):
    width: int
    height: int
    depth: int
    colour: int
    interlace: int


def _png_header(body: bytes) -> _PngHeader:
    if len(body) != 13:
        raise BadStructure("header length")
    width, height, depth, colour, compression, filtering, interlace = struct.unpack(
        ">IIBBBBB", body
    )
    if (
        not 0 < width < 2**31
        or not 0 < height < 2**31
        or depth not in _PNG_DEPTHS.get(colour, ())
        or compression
        or filtering
        or interlace > 1
    ):
        raise BadStructure("header values")
    return _PngHeader(width, height, depth, colour, interlace)


def _png_data_length(header: _PngHeader) -> int:
    """The bytes the data must unpack to: per row one filter byte and the packed pixels."""
    bits = _PNG_CHANNELS[header.colour] * header.depth
    total = 0
    for x, y, step_x, step_y in _ADAM7 if header.interlace else ((0, 0, 1, 1),):
        columns = (header.width - x + step_x - 1) // step_x
        rows = (header.height - y + step_y - 1) // step_y
        if columns > 0 and rows > 0:
            total += rows * (1 + (columns * bits + 7) // 8)
    return total


def _check_image_data(packed: list[bytes], expected: int) -> None:
    """Unpack the data piece by piece and keep nothing: it must be one whole zlib stream of
    exactly `expected` bytes with nothing after it. The stated size limits the work."""
    stream = zlib.decompressobj()
    made = 0
    try:
        for part in packed:
            while True:
                piece = stream.decompress(part, _UNPACK_PIECE)
                made += len(piece)
                if made > expected:
                    raise BadStructure("too much data")
                part = stream.unconsumed_tail
                if not part and len(piece) < _UNPACK_PIECE:
                    break
    except zlib.error as exc:
        raise BadStructure("data") from exc
    if not stream.eof or stream.unused_data or made != expected:
        raise BadStructure("data length")
