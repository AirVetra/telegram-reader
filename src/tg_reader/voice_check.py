"""What is looked at before a file from outside is given to FFmpeg (spec 047).

A leaf module like `voice`: plain Python, no unpacking, linear in the size of the file. FFmpeg
takes memory by the counts a file declares and unpacks some parts while it opens it, so a file
of a few hundred KB could take gigabytes. Two rules answer that:

- No ID3 tag reaches the decoder. The reader needs none, and a tag can hold packed frames and
  pictures. Tags in front are cut off; a tag further on is cut out of an MP3 or AAC stream and
  wiped in place in a container, where other parts are found by their places.
- A count of an MP4, FLAC or WAV table must fit in the bytes that hold it, and the samples an
  MP4 declares, all tracks together, are bounded. A packed or encrypted movie header is refused.

This is not a parser of these formats. A case it misses meets the memory limit of the helper.
"""

import re
import struct
from collections.abc import Iterator

from tg_reader import voice

MAX_TAGS = 4  # ID3 tags one after another in front of the sound
# Samples of all tracks of an MP4 together. 5 minutes of AAC are about 14,000.
MAX_SAMPLES = 2_000_000
MAX_TABLES = 100_000  # tables of one MP4; a long recording in fragments has thousands
MAX_BLOCKS = 1_000  # metadata blocks of a FLAC file

# What FFmpeg takes for the start of a tag, wherever it looks for one.
_TAG = re.compile(rb"ID3(?=[^\xff][^\xff].[\x00-\x7f]{4})", re.DOTALL)
# A packed movie header, encryption tables and picture-file tables: no recording needs them.
_REFUSED = frozenset(
    {b"cmov", b"pssh", b"senc", b"saiz", b"saio", b"iloc", b"iinf", b"iref", b"iprp"}
)
# Tables with one count and entries of one size: (bytes before the count, bytes of an entry).
_PLAIN = {
    b"stco": (4, 4),
    b"co64": (4, 8),
    b"stss": (4, 4),
    b"stps": (4, 4),
    b"stsd": (4, 8),
    b"dref": (4, 8),
    b"keys": (4, 8),
    b"tfra": (12, 1),
}
_OTHER = (b"stsz", b"stz2", b"stts", b"ctts", b"stsc", b"elst", b"sbgp", b"sgpd", b"trun")
# Looked for by name wherever they stand, so that no unusual nesting hides one. `trak` and
# `mdat` are only counted and placed.
_NAMES = re.compile(b"|".join(sorted({*_REFUSED, *_PLAIN, *_OTHER, b"trak"})))


def prepare(data: bytes) -> tuple[bytes, str]:
    """The bytes the decoder gets and the FFmpeg demuxer for them; `voice.Unreadable` if the
    file is not opened."""
    start = _after_tags(data)
    rest = data[start:] if start else data
    demuxer = voice.container_format(rest)
    if demuxer is None and start:
        demuxer = "mp3"  # zeros or junk after a tag: the MP3 reader finds the first frame
    if demuxer is None:
        raise voice.Unreadable
    if b"ID3" in rest:
        if demuxer in ("mp3", "aac"):
            rest = _cut_tags(rest)
        rest = _TAG.sub(b"\x00\x00\x00", rest)
    check = {"mp4": _check_mp4, "flac": _check_flac, "wav": _check_wav}.get(demuxer)
    if check is not None:
        check(rest)
    return rest, demuxer


def _after_tags(data: bytes) -> int:
    """Where the sound starts after the ID3 tags in front, by their stated lengths."""
    at = 0
    for _ in range(MAX_TAGS + 1):
        if data[at : at + 3] != b"ID3":
            return at
        header = data[at : at + 10]
        if len(header) < 10 or header[3] == 0xFF or any(byte & 0x80 for byte in header[6:]):
            break
        at += _tag_length(header)
        if at > len(data):
            break
    raise voice.Unreadable


def _cut_tags(data: bytes) -> bytes:
    """A stream without the tags that stand in it, each cut by its stated length, as joined
    files have them. A header with no true length is left to be wiped."""
    pieces: list[bytes] = []
    kept = 0
    for found in _TAG.finditer(data):
        at = found.start()
        header = data[at : at + 10]
        if at < kept or any(byte & 0x80 for byte in header[6:]):
            continue
        pieces.append(data[kept:at])
        kept = at + _tag_length(header)
    pieces.append(data[kept:])
    return b"".join(pieces)


def _tag_length(header: bytes) -> int:
    length = 0
    for byte in header[6:]:
        length = length << 7 | byte
    footer = 10 if header[3] == 4 and header[5] & 0x10 else 0
    return 10 + length + footer


def _require(condition: bool) -> None:
    if not condition:
        raise voice.Unreadable


def _number(data: bytes, at: int, length: int = 4) -> int:
    return int.from_bytes(data[at : at + length], "big")


def _boxes(data: bytes, start: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    """(type, first byte of the body, end) of each box between `start` and `end`, as FFmpeg
    reads sizes: 1 means a 64-bit size, 0 to the end, too large is cut to the end. It stops at
    a size that is smaller than the box's own head; what follows is then not skipped."""
    at = start
    while at + 8 <= end:
        size, body = _number(data, at), at + 8
        if size == 1:
            size, body = _number(data, at + 8, 8), at + 16
        elif size == 0:
            size = end - at
        if size < body - at:
            return
        stop = min(at + size, end)
        yield data[at + 4 : at + 8], body, stop
        at = stop


def _not_scanned(data: bytes) -> list[tuple[int, int]]:
    """The parts that hold no tables, found by the structure: the sound itself, and the values
    of the tags (words and pictures). Their bytes can look like anything."""
    skipped: list[tuple[int, int]] = []
    read = 0
    for kind, body, end in _boxes(data, 0, len(data)):
        read = end
        if kind == b"mdat":
            skipped.append((body, end))
        elif kind == b"moov":
            skipped.extend(_tag_values(data, body, end))
    # A top box with an impossible size: FFmpeg's reading of such a file is not worth a guess.
    _require(len(data) - read < 8)
    return skipped


def _tag_values(data: bytes, start: int, end: int, depth: int = 0) -> Iterator[tuple[int, int]]:
    """The bodies of the `data` boxes of the tags in `udta` or `meta`. Only these: FFmpeg
    reads a table it finds anywhere else in the list of tags."""
    for kind, body, stop in _boxes(data, start, end):
        if kind == b"ilst":
            for _, item, item_end in _boxes(data, body, stop):
                for inner, value, value_end in _boxes(data, item, item_end):
                    if inner == b"data":
                        yield value, value_end
        elif kind in (b"udta", b"meta") and depth < 2:
            # `meta` has 4 bytes of flags before its boxes in MP4 and none in QuickTime.
            flags = 4 if kind == b"meta" and data[body : body + 4] == bytes(4) else 0
            yield from _tag_values(data, body + flags, stop, depth + 1)


class _Totals:
    """What the tables of all tracks declare together."""

    def __init__(self) -> None:
        self.tables = self.tracks = self.sizes = self.times = self.shifts = self.chunks = 0
        self.read = 0  # bytes of entries looked at, so that overlapping boxes cost no more
        self.by_chunks = True  # one time step of 1 per sample: uncompressed sound
        self.runs: list[tuple[int, int, int]] = []  # of `stsc`: first chunk, samples, table


def _check_mp4(data: bytes) -> None:
    skipped = iter(_not_scanned(data))
    hole = next(skipped, None)
    totals = _Totals()
    for found in _NAMES.finditer(data):
        at = found.start()
        while hole is not None and at >= hole[1]:
            hole = next(skipped, None)
        if at < 4 or (hole is not None and at >= hole[0]):
            continue
        size, body = _number(data, at - 4), at + 4
        if size == 1:
            size, body = _number(data, at + 4, 8), at + 12
        elif size == 0:
            size = len(data) - at + 4
        if size < body - at + 4:
            continue  # not a box: FFmpeg reads none here either
        kind = found.group()
        totals.tables += 1
        _require(kind not in _REFUSED and totals.tables <= MAX_TABLES)
        _table(data, kind, body, min(at - 4 + size, len(data)), totals)
    _check_totals(len(data), totals)


def _entries(data: bytes, at: int, end: int, count: int, size: int, totals: _Totals) -> bytes:
    """The bytes of `count` entries, which must lie inside the box."""
    length = count * size
    _require(at + length <= end)
    totals.read += length
    _require(totals.read <= len(data))
    return data[at : at + length]


def _table(data: bytes, kind: bytes, body: int, end: int, totals: _Totals) -> None:
    if kind == b"trak":
        totals.tracks += 1
        return
    _require(body + 8 <= end)
    flags = _number(data, body)
    if kind in _PLAIN:
        before, size = _PLAIN[kind]
        _require(body + before + 4 <= end)
        count = _number(data, body + before)
        _entries(data, body + before + 4, end, count, size, totals)
        if kind in (b"stco", b"co64"):
            totals.chunks = max(totals.chunks, count)
    elif kind == b"elst":
        size = 20 if flags >> 24 == 1 else 12
        _entries(data, body + 8, end, _number(data, body + 4), size, totals)
    elif kind in (b"sbgp", b"sgpd"):
        # One or two 32-bit fields stand before the count, by the version.
        version = flags >> 24
        at = body + (12 if (kind == b"sbgp" and version == 1) or version > 0 else 8)
        _require(at + 4 <= end)
        _entries(data, at + 4, end, _number(data, at), 8 if kind == b"sbgp" else 1, totals)
    elif kind in (b"stts", b"ctts"):
        count = _number(data, body + 4)
        entries = _entries(data, body + 8, end, count, 8, totals)
        samples = sum(number for number, _ in struct.iter_unpack(">II", entries))
        if kind == b"stts":
            totals.times += samples
            totals.by_chunks &= count == 1 and _number(data, body + 12) == 1
        else:
            totals.shifts += samples
    elif kind == b"stsc":
        entries = _entries(data, body + 8, end, _number(data, body + 4), 12, totals)
        table = totals.tables
        totals.runs.extend(
            (first, per, table) for first, per, _ in struct.iter_unpack(">III", entries)
        )
    elif kind == b"stsz":
        _require(body + 12 <= end)
        size, count = _number(data, body + 4), _number(data, body + 8)
        if size == 0:
            _entries(data, body + 12, end, count, 4, totals)
        else:  # one size for all and no table: the samples themselves must fit in the file
            _require(count * size <= len(data))
        totals.sizes += count
    elif kind == b"stz2":
        _require(body + 12 <= end)
        bits, count = data[body + 7], _number(data, body + 8)
        _require(bits in (4, 8, 16))
        _entries(data, body + 12, end, (count * bits + 7) // 8, 1, totals)
        totals.sizes += count
    else:  # trun
        count = _number(data, body + 4)
        at = body + 8 + 4 * bool(flags & 0x1) + 4 * bool(flags & 0x4)
        _require(at <= end)
        _entries(data, at, end, count, 4 * (flags & 0xF00).bit_count(), totals)
        totals.sizes += count
        totals.by_chunks = False


def _check_totals(length: int, totals: _Totals) -> None:
    # Uncompressed sound in one track is read by chunks, so its samples need only fit the file.
    limit = length if totals.by_chunks and totals.tracks <= 1 else MAX_SAMPLES
    _require(max(totals.sizes, totals.times, totals.shifts) <= limit)
    # Samples by the chunk table: each run holds for the chunks up to the next one.
    samples = 0
    runs = totals.runs
    for at, (first, per_chunk, table) in enumerate(runs):
        following = runs[at + 1] if at + 1 < len(runs) and runs[at + 1][2] == table else None
        last = following[0] if following else max(totals.chunks, first) + 1
        _require(0 < first < last)
        samples += per_chunk * max(0, min(last, totals.chunks + 1) - first)
    _require(samples <= limit)


def _check_flac(data: bytes) -> None:
    at = 4
    for _ in range(MAX_BLOCKS):
        _require(at + 4 <= len(data))
        last, length = data[at] & 0x80, _number(data, at + 1, 3)
        at += 4 + length
        _require(at <= len(data))
        if last:
            return
    raise voice.Unreadable


def _check_wav(data: bytes) -> None:
    """The cue list makes one chapter for each entry it declares."""
    at = 12
    while at + 8 <= len(data):
        length = int.from_bytes(data[at + 4 : at + 8], "little")
        if data[at : at + 4] == b"cue ":
            count = int.from_bytes(data[at + 8 : at + 12], "little")
            _require(4 + count * 24 <= min(length, len(data) - at - 8))
        at += 8 + length + length % 2
