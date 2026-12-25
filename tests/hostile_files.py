"""Spec 047: small files that lie, built byte by byte. No packages; synthetic only."""

import struct
import zlib

MIB = 1 << 20


def box(kind: bytes, body: bytes = b"") -> bytes:
    return struct.pack(">I", 8 + len(body)) + kind + body


def full(kind: bytes, body: bytes, flags: int = 0) -> bytes:
    return box(kind, struct.pack(">I", flags) + body)


def u32(*values: int) -> bytes:
    return struct.pack(f">{len(values)}I", *values)


def movie(*tables: bytes, tracks: int = 1, pad: int = 200, extra: bytes = b"") -> bytes:
    """An MP4 with one AAC track per `tracks`, each with the given sample tables."""
    matrix = u32(0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)
    mvhd = full(
        b"mvhd",
        u32(0, 0, 1000, 1000)
        + struct.pack(">IH", 0x10000, 0x100)
        + bytes(10)
        + matrix
        + bytes(24)
        + u32(2),
    )
    mdhd = full(b"mdhd", struct.pack(">IIIIHH", 0, 0, 48_000, 48_000, 0x55C4, 0))
    hdlr = full(b"hdlr", bytes(4) + b"soun" + bytes(12) + b"s\0")
    config = bytes([0x11, 0x88])
    specific = b"\x05" + bytes([len(config)]) + config
    decoder = b"\x04" + bytes([13 + len(specific)]) + b"\x40\x15" + bytes(11) + specific
    descriptor = b"\x03" + bytes([3 + len(decoder)]) + b"\0\1\0" + decoder
    entry = box(
        b"mp4a",
        bytes(6)
        + b"\0\1"
        + bytes(8)
        + struct.pack(">HHHHI", 1, 16, 0, 0, 48_000 << 16)
        + full(b"esds", descriptor),
    )
    stbl = box(b"stbl", full(b"stsd", u32(1) + entry) + b"".join(tables))
    url = full(b"url ", b"", 1)
    minf = box(b"minf", full(b"smhd", bytes(4)) + box(b"dinf", full(b"dref", u32(1) + url)) + stbl)
    traks = b""
    for number in range(1, tracks + 1):
        tkhd = full(
            b"tkhd",
            u32(0, 0, number, 0, 1000)
            + bytes(8)
            + struct.pack(">HHHH", 0, 0, 0x100, 0)
            + matrix
            + bytes(8),
            7,
        )
        traks += box(b"trak", tkhd + box(b"mdia", mdhd + hdlr + minf))
    head = box(b"ftyp", b"isom\0\0\2\0isomiso2")
    return head + box(b"mdat", bytes(pad)) + box(b"moov", mvhd + traks + extra)


def tables(count: int, delta: int = 1024, size: int = 1, per_chunk: int = -1) -> list[bytes]:
    """Time, chunk, size and offset tables that declare `count` samples."""
    return [
        full(b"stts", u32(1, count, delta)),
        full(b"stsc", u32(1, 1, count if per_chunk < 0 else per_chunk, 1)),
        full(b"stsz", u32(size, count)),
        full(b"stco", u32(1, 40)),
    ]


def cmov_movie(unpacked: int) -> bytes:
    """A movie header that is packed with zlib."""
    packed = zlib.compress(bytes(unpacked), 9)
    body = box(b"dcom", b"zlib") + box(b"cmvd", u32(unpacked) + packed)
    head = box(b"ftyp", b"qt  \0\0\2\0qt  ")
    return head + box(b"mdat", bytes(200)) + box(b"moov", box(b"cmov", body))


def syncsafe(number: int) -> bytes:
    return bytes((number >> shift) & 127 for shift in (21, 14, 7, 0))


def id3(*frames: bytes, version: int = 4) -> bytes:
    body = b"".join(frames)
    return b"ID3" + bytes([version, 0, 0]) + syncsafe(len(body)) + body


def title_frame(text: str = "A title") -> bytes:
    body = b"\x03" + text.encode()
    return b"TIT2" + syncsafe(len(body)) + b"\0\0" + body


def packed_frame(kind: bytes, start: bytes, mib: int, version: int) -> bytes:
    """An ID3 frame packed with zlib that unpacks to `mib` MiB."""
    packer = zlib.compressobj(9)
    packed = packer.compress(start)
    zeros = bytes(MIB)
    packed += b"".join(packer.compress(zeros) for _ in range(mib)) + packer.flush()
    length = len(start) + mib * MIB
    if version == 4:
        body = syncsafe(length) + packed
        return kind + syncsafe(len(body)) + b"\0\x09" + body
    body = u32(length) + packed
    return kind + u32(len(body)) + b"\0\x80" + body


def overlapped(kind: bytes, body: bytes) -> bytes:
    """A box whose size field ends with "el": with the name that follows, a search that does not
    look for overlapping names finds "elst" and misses the table."""
    size = 0x656C
    return u32(size) + kind + body + bytes(size - 8 - len(body))


def movie_with_overlapped_tables(count: int) -> bytes:
    return movie(
        overlapped(b"stts", u32(0, 1, count, 1024)),
        overlapped(b"stsc", u32(0, 1, 1, count, 1)),
        overlapped(b"stsz", u32(0, 1, count)),
        full(b"stco", u32(1, 40)),
    )


def video_movie(count: int) -> bytes:
    """One video track with the tables of uncompressed sound."""
    data = movie(*tables(count, delta=1), pad=count + 100)
    return data.replace(b"soun", b"vide")


def movie_with_tables_in_a_tag(count: int) -> bytes:
    """A fragment inside the value of a tag, after a handler box that makes FFmpeg read it."""
    header = full(b"tfhd", u32(1), 0x20000)
    fragment = box(b"moof", box(b"traf", header + full(b"trun", u32(count))))
    handler = full(b"hdlr", bytes(4) + b"mdir" + bytes(12))
    values = box(b"ilst", box(b"xnam", box(b"data", handler + fragment)))
    extra = box(b"mvex", full(b"trex", u32(1, 1, 1024, 1, 0)))
    extra += box(b"udta", full(b"meta", values))
    return movie(*tables(10), pad=count + 100, extra=extra)


def movie_with_many_runs(count: int) -> bytes:
    entries = b"".join(u32(1000 + number, 1000, 1) for number in range(count))
    return movie(full(b"stsc", u32(count) + entries))


def movie_with_many_tag_values(count: int) -> bytes:
    values = box(b"ilst", box(b"xnam", box(b"data") * count))
    return movie(*tables(10), extra=box(b"udta", full(b"meta", values)))


def two_tracks(first: list[bytes], second: list[bytes]) -> bytes:
    """One movie with the sound track of each set of tables."""
    one = movie(*first, pad=4_000_000)
    other = movie(*second)
    track = other[other.index(b"trak") - 4 :]
    at = one.index(b"moov") - 4
    return one[:at] + box(b"moov", one[at + 8 :] + track)


def chunked(chunks: int, per_chunk: int, samples: int) -> list[bytes]:
    """Tables of a track of `samples` samples of 100 bytes in `chunks` chunks."""
    return [
        full(b"stts", u32(1, samples, 1024)),
        full(b"stsc", u32(1, 1, per_chunk, 1)),
        full(b"stsz", u32(100, samples)),
        full(b"stco", u32(chunks, *[40] * chunks)),
    ]


def wav_with_a_hidden_tag_chunk(tag: bytes, sound: bytes) -> bytes:
    """A chunk that ends in "id3 " before the real "id3 " chunk, whose length field then
    starts with the letters "ID3": a search for a chunk head does not see the second one."""

    def chunk(kind: bytes, body: bytes) -> bytes:
        return kind + struct.pack("<I", len(body)) + body + bytes(len(body) % 2)

    fmt = chunk(b"fmt ", struct.pack("<HHIIHH", 1, 1, 44_100, 88_200, 2, 16))
    body = b"WAVE" + fmt + chunk(b"junk", b"id3 ") + b"id3 ID3\0" + tag
    body += chunk(b"data", sound)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def movie_with_a_handler_in_minf(data: bytes, handler: bytes) -> bytes:
    """`data` with one more handler box at the end of `minf`."""
    added = full(b"hdlr", bytes(4) + handler + bytes(13))
    out = bytearray(data)
    table = data.index(b"stbl") - 4
    end = table + struct.unpack(">I", data[table : table + 4])[0]
    for kind in (b"minf", b"mdia", b"trak", b"moov"):
        at = data.index(kind) - 4
        out[at : at + 4] = u32(struct.unpack(">I", data[at : at + 4])[0] + len(added))
    return bytes(out[:end]) + added + bytes(out[end:])
