"""The next-part mark of the public post search (tech spec 2.7). Standard library only.

The version byte says which search the mark belongs to: 1 by hashtag (spec 004), 2 by words
(spec 065). It is under the HMAC, so a mark of one kind never works for the other, also when
the text is the same.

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

VERSION = 1  # hashtag
WORDS_VERSION = 2
_LABEL = b"tg-reader next-part mark v1"
_SEALED = struct.Struct(">qqI?qq")  # rate, offset id, skip, peer present, channel id, access hash
_NONCE = 8
_MAC = 16


class MarkInvalid(ValueError):
    """Bad base64, version, shape or seal: "This next-part mark is not valid"."""


class MarkOtherSearch(ValueError):
    """The mark was made for another hashtag or words: "belongs to another search"."""


@dataclass(frozen=True, slots=True)
class MarkData:
    tag: str
    rate: int
    offset_id: int
    skip: int
    peer_channel_id: int | None = field(default=None, repr=False)  # None: InputPeerEmpty start
    peer_access_hash: int | None = field(default=None, repr=False)
    words: bool = False  # the tag holds the words of a search by words


@dataclass(frozen=True, slots=True)
class ParsedMark:
    """Key-free result: the tag and the whole record (the sealed part and the HMAC)."""

    tag: str
    record: bytes = b""
    words: bool = False


def normalize_tag(tag: str) -> str:
    return unicodedata.normalize("NFC", tag).removeprefix("#").casefold()


def normalize_words(words: str) -> str:
    """What makes two word searches the same one: trimmed, NFC, case folded. A "#" stays."""
    folded = unicodedata.normalize("NFC", words.strip()).casefold()
    return unicodedata.normalize("NFC", folded)


def _normalize(tag: str, words: bool) -> str:
    return normalize_words(tag) if words else normalize_tag(tag)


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


def seal_record(record: bytes, label: bytes, session: str) -> str:
    """A short fixed record as opaque text, for the stateless positions of other tools: the
    same seal as above, with `label` under the HMAC so that one kind never opens as another."""
    key, nonce = _key(session), os.urandom(_NONCE)
    body = nonce + _xor(key, nonce, record)
    return base64.urlsafe_b64encode(body + _mac(key, label + body)).rstrip(b"=").decode()


def sealed_record(text: str, size: int) -> bytes:
    """The bytes of a `seal_record` text of a `size`-byte record. No key needed."""
    length = _NONCE + size + _MAC
    if not re.fullmatch(r"[A-Za-z0-9_-]+", text) or len(text) != (length * 4 + 2) // 3:
        raise MarkInvalid("bad mark")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def open_record(raw: bytes, label: bytes, session: str) -> bytes:
    key = _key(session)
    body, mac = raw[:-_MAC], raw[-_MAC:]
    if not hmac.compare_digest(mac, _mac(key, label + body)):
        raise MarkInvalid("bad seal")
    return _xor(key, body[:_NONCE], body[_NONCE:])


def seal(data: MarkData, session: str) -> str:
    key, nonce = _key(session), os.urandom(_NONCE)
    tag = _normalize(data.tag, data.words).encode()
    sealed = _SEALED.pack(
        data.rate,
        data.offset_id,
        data.skip,
        data.peer_channel_id is not None,
        data.peer_channel_id or 0,
        data.peer_access_hash or 0,
    )
    version = WORDS_VERSION if data.words else VERSION
    body = bytes([version]) + len(tag).to_bytes(2, "big") + tag + nonce + _xor(key, nonce, sealed)
    return base64.urlsafe_b64encode(body + _mac(key, body)).rstrip(b"=").decode()


def parse(text: str, expected_tag: str, *, words: bool = False) -> ParsedMark:
    """Check base64, version, shape, kind and tag. No key needed, so it runs before sign-in."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", text):
        raise MarkInvalid("bad mark")
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
        if raw[0] not in (VERSION, WORDS_VERSION):
            raise ValueError("version")
        n = int.from_bytes(raw[1:3], "big")
        tag = raw[3 : 3 + n].decode()
        start = 3 + n
        if len(raw) != start + _NONCE + _SEALED.size + _MAC:
            raise ValueError("length")
    except (binascii.Error, ValueError, IndexError, struct.error) as exc:
        raise MarkInvalid("bad mark") from exc
    if (raw[0] == WORDS_VERSION) != words or tag != _normalize(expected_tag, words):
        raise MarkOtherSearch
    return ParsedMark(tag, raw, words)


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
        parsed.words,
    )
