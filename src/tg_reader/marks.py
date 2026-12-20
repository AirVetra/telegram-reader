"""The next-part mark of the public post search (tech spec 2.7). Standard library only.

Plain: version and tag only. Sealed: rate, offset id, skip and the page-start peer (the peer can
be an excluded chat; the other fields could show how many hits were dropped). Seal = XOR with an
HMAC-SHA256 counter keystream, plus an HMAC tag over the whole record. The key comes from the
session string and never appears in an error or repr.
"""

import base64
import binascii
import hashlib
import hmac
import os
import re
import struct
import unicodedata
from dataclasses import dataclass, field

VERSION = 1
_LABEL = b"tg-reader next-part mark v1"
_SEALED = struct.Struct(">qqI?qq")  # rate, offset id, skip, peer present, channel id, access hash
_NONCE = 8
_MAC = 16


class MarkInvalid(ValueError):
    """Bad base64, version, shape or seal: "This next-part mark is not valid"."""


class MarkOtherSearch(ValueError):
    """The mark was made for another hashtag: "belongs to another search"."""


@dataclass(frozen=True, slots=True)
class MarkData:
    tag: str
    rate: int
    offset_id: int
    skip: int
    peer_channel_id: int | None = field(default=None, repr=False)  # None: InputPeerEmpty start
    peer_access_hash: int | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class ParsedMark:
    """Key-free result: the tag and the whole record (the sealed part and the HMAC)."""

    tag: str
    record: bytes = b""


def normalize_tag(tag: str) -> str:
    return unicodedata.normalize("NFC", tag).removeprefix("#").casefold()


def _key(session: str) -> bytes:
    return hashlib.sha256(_LABEL + session.encode()).digest()


def _mac(key: bytes, body: bytes) -> bytes:
    return hmac.new(key, b"mac" + body, hashlib.sha256).digest()[:_MAC]


def _xor(key: bytes, nonce: bytes, data: bytes) -> bytes:
    stream = b"".join(
        hmac.new(key, b"ks" + nonce + i.to_bytes(4, "big"), hashlib.sha256).digest()
        for i in range(len(data) // 32 + 1)
    )
    return bytes(a ^ b for a, b in zip(data, stream, strict=False))


def seal(data: MarkData, session: str) -> str:
    key, nonce = _key(session), os.urandom(_NONCE)
    tag = normalize_tag(data.tag).encode()
    sealed = _SEALED.pack(
        data.rate,
        data.offset_id,
        data.skip,
        data.peer_channel_id is not None,
        data.peer_channel_id or 0,
        data.peer_access_hash or 0,
    )
    body = bytes([VERSION]) + len(tag).to_bytes(2, "big") + tag + nonce + _xor(key, nonce, sealed)
    return base64.urlsafe_b64encode(body + _mac(key, body)).rstrip(b"=").decode()


def parse(text: str, expected_tag: str) -> ParsedMark:
    """Check base64, version, shape and tag. No key needed, so it runs before sign-in."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", text):
        raise MarkInvalid("bad mark")
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
        if raw[0] != VERSION:
            raise ValueError("version")
        n = int.from_bytes(raw[1:3], "big")
        tag = raw[3 : 3 + n].decode()
        start = 3 + n
        if len(raw) != start + _NONCE + _SEALED.size + _MAC:
            raise ValueError("length")
    except (binascii.Error, ValueError, IndexError, struct.error) as exc:
        raise MarkInvalid("bad mark") from exc
    if tag != normalize_tag(expected_tag):
        raise MarkOtherSearch
    return ParsedMark(tag, raw)


def unseal(parsed: ParsedMark, session: str) -> MarkData:
    """Check the HMAC and open the sealed part. MarkInvalid: forged or older-session mark."""
    key = _key(session)
    body, mac = parsed.record[:-_MAC], parsed.record[-_MAC:]
    if not hmac.compare_digest(mac, _mac(key, body)):
        raise MarkInvalid("bad seal")
    nonce = body[-(_NONCE + _SEALED.size) : -_SEALED.size]
    rate, offset_id, skip, present, channel, access = _SEALED.unpack(
        _xor(key, nonce, body[-_SEALED.size :])
    )
    return MarkData(
        parsed.tag,
        rate,
        offset_id,
        skip,
        channel if present else None,
        access if present else None,
    )
