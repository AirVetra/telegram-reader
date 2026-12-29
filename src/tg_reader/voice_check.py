"""What is looked at before a file from outside is given to FFmpeg (spec 047).

A leaf module like `voice`: plain Python, no unpacking, linear in the size of the file. FFmpeg
takes memory by the counts a file declares and unpacks some parts while it opens it, so a file
of a few hundred KB could take gigabytes. Two rules answer that:

- No ID3 tag is read by FFmpeg. The reader needs none, and a tag can hold packed frames and
  pictures. Tags in front are cut off. Further on, only the MP3 and AAC readers and the tag
  chunk of a WAV file look for one: a tag of an MP3 or AAC stream is cut out if its header is
  plausible and it ends where it says, else its first three letters are wiped; in WAV those
  letters are wiped. Ogg, FLAC, MP4 and AMR are left as they are (FFmpeg 9.1 sources).
- A count of an MP4, FLAC or WAV table must fit in the bytes that hold it, and the samples an
  MP4 declares, all tracks together, are bounded. A packed or encrypted movie header is refused.

This is not a parser of these formats. A case it misses meets the memory limit of the helper.
"""

import itertools
import re
import struct
from collections.abc import Iterator

from tg_reader import voice

MAX_TAGS = 4  # ID3 tags one after another in front of the sound
# Zero bytes in front of the first frame of an MP3 that has no tag (spec 051); some recorders
# write them.
MAX_LEADING_ZEROS = 64 * 1024
# Samples of all tracks of an MP4 together. 5 minutes of AAC are about 14,000.
MAX_SAMPLES = 2_000_000
MAX_TABLES = 100_000  # tables of one MP4; a long recording in fragments has thousands
MAX_BLOCKS = 1_000  # metadata blocks of a FLAC file

# What FFmpeg takes for the start of a tag, wherever it looks for one.
_TAG = re.compile(rb"ID3(?=[^\xff][^\xff].[\x00-\x7f]{4})", re.DOTALL)
# A packed movie header, encryption tables and picture-file tables: no recording needs them.
# `iacb` starts the immersive audio format, which no recording of speech uses.
_REFUSED = frozenset(
    {b"cmov", b"pssh", b"senc", b"saiz", b"saio", b"iloc", b"iinf", b"iref", b"iprp", b"iacb"}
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
# The handler types by which FFmpeg decides what a track of an MP4 is.
_MEDIA_HANDLERS = frozenset({b"vide", b"soun", b"m1a ", b"subp", b"clcp"})


def prepare(data: bytes) -> tuple[bytes, str]:
    """The bytes the decoder gets and the FFmpeg demuxer for them; `voice.Unreadable` if the
    file is not opened."""
    start = _after_tags(data)
    rest = data[start:] if start else data
    demuxer = voice.container_format(rest)
    if demuxer is None and start:
        demuxer = "mp3"  # zeros or junk after a tag: the MP3 reader finds the first frame
    elif demuxer is None:
        zeros = _leading_zeros(data)
        # Only an MP3 frame may follow them; anything else stays refused.
        if zeros and voice.container_format(data[zeros : zeros + 2]) == "mp3":
            rest, demuxer = data[zeros:], "mp3"
    if demuxer is None:
        raise voice.Unreadable
    if demuxer in ("mp3", "aac") and b"ID3" in rest:
        rest = _wiped(_cut_tags(rest), _TAG)
    elif demuxer == "wav":
        rest = _wiped(rest, _TAG)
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


def _leading_zeros(data: bytes) -> int:
    """How many zero bytes start the file; 0 also for more than `MAX_LEADING_ZEROS`. Only that
    many bytes are looked at, however large the file is."""
    head = data[: MAX_LEADING_ZEROS + 1]
    zeros = len(head) - len(head.lstrip(b"\0"))
    return zeros if zeros <= MAX_LEADING_ZEROS else 0


def _cut_tags(data: bytes) -> bytes:
    """A stream without the tags that stand in it, as joined files have them. The letters can
    stand in the sound by chance, so a tag is cut only if its version and revision are known
    ones and a frame, another tag or the end follows where it says it ends. Nothing else is
    cut; the letters that are left are wiped by the caller."""
    cut = bytearray()  # not a list of pieces: that costs many times the file
    kept = 0
    for found in _TAG.finditer(data):
        at = found.start()
        header = data[at : at + 10]
        if at < kept or header[3] not in (2, 3, 4) or header[4] != 0:
            continue
        end = at + _tag_length(header)
        if not _starts_something(data, end):
            continue
        cut += data[kept:at]
        kept = end
    cut += data[kept:]
    return bytes(cut)


def _wiped(data: bytes, pattern: re.Pattern[bytes]) -> bytes:
    """`data` with the first three letters of each match of `pattern` set to zero. In place:
    `re.sub` keeps an object for every match and for every part between two."""
    wiped = bytearray(data)
    for found in pattern.finditer(data):
        at = found.start()
        wiped[at : at + 3] = bytes(3)
    return bytes(wiped)


def _starts_something(data: bytes, at: int) -> bool:
    """Is `at` the end, the start of an MP3 or AAC frame, or of another tag?"""
    if at >= len(data):
        return at == len(data)
    if data.startswith((b"ID3", b"TAG", b"APETAGEX"), at):
        return True
    return data[at] == 0xFF and at + 1 < len(data) and data[at + 1] >= 0xE0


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


def _layout(data: bytes) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """Found by the structure: the parts that hold no tables (the sound itself, and the values
    of the tags, whose bytes can look like anything), and the tracks of the movie."""
    skipped: list[tuple[int, int]] = []
    tracks: list[tuple[int, int]] = []
    read = 0
    for kind, body, end in _boxes(data, 0, len(data)):
        read = end
        _require(len(skipped) + len(tracks) <= MAX_TABLES)
        if kind == b"mdat" and body < end:
            skipped.append((body, end))
        elif kind == b"moov":
            found = ((b, e) for inner, b, e in _boxes(data, body, end) if inner == b"trak")
            tracks.extend(itertools.islice(found, MAX_TABLES + 1 - len(tracks)))
            for value, value_end in _tag_values(data, body, end):
                # FFmpeg looks for this box anywhere in `meta`, and then reads what follows.
                _require(data.find(b"hdlr", value, value_end) < 0)
                if value < value_end:
                    skipped.append((value, value_end))
                _require(len(skipped) + len(tracks) <= MAX_TABLES)
    # A top box with an impossible size: FFmpeg's reading of such a file is not worth a guess.
    _require(len(data) - read < 8 and len(skipped) + len(tracks) <= MAX_TABLES)
    return skipped, tracks


def video_turn(data: bytes) -> tuple[bool, int]:
    """How to show the pictures of an MP4, by the matrix of the first video track (spec 078):
    whether to mirror them left to right, then how far to turn them counter-clockwise (0, 90,
    180 or 270). FFmpeg does not give it when it opens a file without decoding."""
    for start, end in _layout(data)[1]:
        head = handler = None
        for kind, body, stop in _boxes(data, start, end):
            if kind == b"tkhd":
                head = body
            elif kind == b"mdia":
                for inner, inside, _ in _boxes(data, body, stop):
                    if inner == b"hdlr":
                        handler = data[inside + 8 : inside + 12]
        if handler != b"vide" or head is None:
            continue
        # Version and flags, times, id and length (32 or 36 bytes), then 16 before the matrix.
        at = head + 4 + (32 if data[head : head + 1] == b"\x01" else 20) + 16
        a, b, c, d = (
            int.from_bytes(data[at + place : at + place + 4], "big", signed=True)
            for place in (0, 4, 12, 16)
        )
        mirrored = a * d - b * c < 0
        if mirrored:  # what is left after the mirroring is a turn
            a, b = -a, -b
        if abs(b) > abs(a):
            return mirrored, 270 if b > 0 else 90
        return mirrored, 180 if a < 0 else 0
    return False, 0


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
        self.tables = self.tracks = self.sizes = self.times = self.shifts = 0
        self.read = 0  # bytes of entries looked at, so that overlapping boxes cost no more
        self.by_chunks = True  # one time step of 1 per sample: uncompressed sound
        self.chunks: dict[int, int] = {}  # of each track; -1 is outside every track
        self.runs: list[tuple[int, bytes]] = []  # each `stsc` table: its track and its entries


def _is_sound_track(data: bytes, start: int, end: int) -> bool:
    """Is sound the only media handler named anywhere in this track? FFmpeg reads one in
    `minf` too. The data handlers that QuickTime writes there name no media."""
    found: set[bytes] = set()
    at = data.find(b"hdlr", start, end)
    while at >= 0:
        # After the name: 4 bytes of flags, 4 of the component type, then the handler type.
        kind = data[at + 12 : at + 16]
        if kind in _MEDIA_HANDLERS:
            found.add(kind)
        at = data.find(b"hdlr", at + 1, end)
    return found == {b"soun"}


def _check_mp4(data: bytes) -> None:
    holes, tracks = _layout(data)
    skipped = iter(holes)
    hole = next(skipped, None)
    totals = _Totals()
    track = 0  # the first track that does not end before the name
    found = _NAMES.search(data)
    while found is not None:
        at, kind = found.start(), found.group()
        found = _NAMES.search(data, at + 1)  # names can overlap: "elstsz" holds "stsz" too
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
        totals.tables += 1
        _require(kind not in _REFUSED and totals.tables <= MAX_TABLES)
        while track < len(tracks) and at >= tracks[track][1]:
            track += 1
        inside = track < len(tracks) and at >= tracks[track][0]
        owner = track if inside else -1
        _table(data, kind, body, min(at - 4 + size, len(data)), totals, owner)
    sound = len(tracks) == 1 and _is_sound_track(data, *tracks[0])
    _check_totals(len(data), totals, sound)


def _entries(data: bytes, at: int, end: int, count: int, size: int, totals: _Totals) -> bytes:
    """The bytes of `count` entries, which must lie inside the box."""
    length = count * size
    _require(at + length <= end)
    totals.read += length
    _require(totals.read <= len(data))
    return data[at : at + length]


def _table(data: bytes, kind: bytes, body: int, end: int, totals: _Totals, track: int) -> None:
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
            totals.chunks[track] = max(totals.chunks.get(track, 0), count)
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
        totals.runs.append((track, entries))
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


def _check_totals(length: int, totals: _Totals, sound: bool) -> None:
    # Uncompressed sound in one track is read by chunks, so its samples need only fit the file.
    by_chunks = sound and totals.by_chunks and totals.tracks <= 1
    limit = length if by_chunks else MAX_SAMPLES
    _require(max(totals.sizes, totals.times, totals.shifts) <= limit)
    # Samples by the chunk table: each run holds for the chunks up to the next one. A table
    # outside every track can belong to any of them, so it counts with the largest number.
    largest = max(totals.chunks.values(), default=0)
    outside = totals.chunks.get(-1, 0)
    samples = 0
    for track, entries in totals.runs:
        own = max(totals.chunks.get(track, 0), outside)
        chunks = own if track >= 0 and own else largest
        first = per_chunk = 0
        for following, number, _ in struct.iter_unpack(">III", entries):
            if first:
                _require(first < following)
                samples += per_chunk * max(0, min(following, chunks + 1) - first)
            _require(following > 0)
            first, per_chunk = following, number
        if first:
            samples += per_chunk * max(0, chunks + 1 - first)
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
