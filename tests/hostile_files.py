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
