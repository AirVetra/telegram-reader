import base64
import struct
from collections.abc import Callable

import pytest

from tg_reader import marks
from tg_reader.marks import MarkData, MarkInvalid, MarkOtherSearch

SESSION = "synthetic-session-A"
CHANNEL = 1234567890123
HASH = -987654321098765


def _data(**kw: object) -> MarkData:
    base = {
        "tag": "Starship",
        "rate": 77,
        "offset_id": 4242,
        "skip": 3,
        "peer_channel_id": CHANNEL,
        "peer_access_hash": HASH,
    }
    return MarkData(**{**base, **kw})  # type: ignore[arg-type]


def _raw(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _open(text: str, tag: str = "starship", session: str = SESSION) -> MarkData:
    return marks.unseal(marks.parse(text, tag), session)


def test_round_trip() -> None:
    got = _open(marks.seal(_data(), SESSION))
    assert got == _data(tag="starship")


def test_round_trip_empty_peer() -> None:
    got = _open(marks.seal(_data(peer_channel_id=None, peer_access_hash=None), SESSION))
    assert got.peer_channel_id is None and got.peer_access_hash is None


@pytest.mark.parametrize("asked", ["STARSHIP", "#starship", "#StarShip"])
def test_tag_compare_ignores_case_and_hash(asked: str) -> None:
    assert marks.parse(marks.seal(_data(), SESSION), asked).tag == "starship"


COMPOSED = "Caf\u00e9"
DECOMPOSED = "Cafe\u0301"


@pytest.mark.parametrize(("sealed", "asked"), [(DECOMPOSED, COMPOSED), (COMPOSED, DECOMPOSED)])
def test_tag_compare_uses_nfc(sealed: str, asked: str) -> None:
    assert sealed != asked
    assert marks.parse(marks.seal(_data(tag=sealed), SESSION), asked).tag == "caf\u00e9"


def test_tag_compare_uses_casefold() -> None:
    assert marks.parse(marks.seal(_data(tag="Stra\u00dfe"), SESSION), "STRASSE").tag == "strasse"


def test_tag_in_the_clear_before_sign_in() -> None:
    parsed = marks.parse(marks.seal(_data(), SESSION), "starship")
    assert parsed.tag == "starship"
    assert not hasattr(parsed, "skip") and not hasattr(parsed, "rate")


def test_no_rate_offset_or_skip_in_the_mark_bytes() -> None:
    values = (777_001, 888_002, 99_003)  # rate, offset id, skip: distinctive
    text = marks.seal(_data(rate=values[0], offset_id=values[1], skip=values[2]), SESSION)
    raw = base64.urlsafe_b64decode(text + "==")
    for value in values:
        for fmt in (">q", "<q", ">I", "<I", ">i", "<i"):
            assert struct.pack(fmt, value) not in raw
        assert str(value) not in text
    got = _open(text)
    assert (got.rate, got.offset_id, got.skip) == values


def test_other_tag_is_other_search() -> None:
    with pytest.raises(MarkOtherSearch):
        marks.parse(marks.seal(_data(), SESSION), "other")


@pytest.mark.parametrize("text", ["!!!not base64!!!", "", "A", "AAAA", "x" * 7])
def test_garbage_is_invalid(text: str) -> None:
    with pytest.raises(MarkInvalid):
        marks.parse(text, "starship")


def test_bad_version() -> None:
    raw = bytearray(base64.urlsafe_b64decode(marks.seal(_data(), SESSION) + "=="))
    raw[0] = 9
    bad = base64.urlsafe_b64encode(bytes(raw)).rstrip(b"=").decode()
    with pytest.raises(MarkInvalid):
        marks.parse(bad, "starship")


def test_every_tampered_byte_is_rejected() -> None:
    raw = base64.urlsafe_b64decode(marks.seal(_data(), SESSION) + "==")
    tag_bytes = range(3, 3 + len(b"starship"))
    for i in range(len(raw)):
        tampered = bytearray(raw)
        tampered[i] ^= 1
        bad = base64.urlsafe_b64encode(bytes(tampered)).rstrip(b"=").decode()
        allowed = (MarkInvalid, MarkOtherSearch) if i in tag_bytes else MarkInvalid
        with pytest.raises(allowed):
            _open(bad)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda t: t[:5] + "!" + t[5:],
        lambda t: " " + t + " ",
        lambda t: t + "==",
        lambda t: t + "\n",
        lambda t: t[:4] + "+" + t[5:],
        lambda t: t[:4] + "/" + t[5:],
    ],
)
def test_lenient_base64_is_invalid(mutate: Callable[[str], str]) -> None:
    text = marks.seal(_data(), SESSION)
    with pytest.raises(MarkInvalid):
        marks.parse(mutate(text), "starship")


def test_repr_hides_the_peer() -> None:
    text = repr(_data())
    assert str(CHANNEL) not in text and str(HASH) not in text and str(-HASH) not in text


def test_mark_from_another_session_fails() -> None:
    text = marks.seal(_data(), SESSION)
    with pytest.raises(MarkInvalid):
        _open(text, session="synthetic-session-B")


def test_no_chat_number_or_access_hash_in_the_mark() -> None:
    text = marks.seal(_data(), SESSION)
    raw = base64.urlsafe_b64decode(text + "==")
    for number in (CHANNEL, HASH, -CHANNEL, 1000000000000 + CHANNEL):
        for fmt in (">q", "<q"):
            assert struct.pack(fmt, number) not in raw
        assert str(abs(number)) not in text and str(abs(number)) not in raw.decode("latin-1")
    assert "=" not in text


def test_marks_differ_per_call_but_both_open() -> None:
    a, b = marks.seal(_data(), SESSION), marks.seal(_data(), SESSION)
    assert a != b and _open(a) == _open(b)


# --- spec 065: marks of a search by words ------------------------------------


def test_a_word_mark_round_trips_and_keeps_a_leading_hash() -> None:
    text = marks.seal(_data(tag="#News", words=True), SESSION)
    data = marks.unseal(marks.parse(text, "#news", words=True), SESSION)
    assert (data.words, data.tag, data.rate, data.skip) == (True, "#news", 77, 3)
    with pytest.raises(MarkOtherSearch):
        marks.parse(text, "news", words=True)


@pytest.mark.parametrize("words", [True, False])
def test_a_mark_of_the_other_kind_is_another_search(words: bool) -> None:
    text = marks.seal(_data(tag="news", words=words), SESSION)
    with pytest.raises(MarkOtherSearch):
        marks.parse(text, "news", words=not words)


def test_the_kind_of_a_mark_cannot_be_rewritten() -> None:
    raw = bytearray(_raw(marks.seal(_data(tag="news"), SESSION)))
    raw[0] = 2
    forged = base64.urlsafe_b64encode(bytes(raw)).rstrip(b"=").decode()
    with pytest.raises(MarkInvalid):
        marks.unseal(marks.parse(forged, "news", words=True), SESSION)


def test_words_are_compared_after_nfc_and_case_folding() -> None:
    text = marks.seal(_data(tag="Straße Café", words=True), SESSION)
    marks.parse(text, "  STRASSE CAFE\u0301 ".strip(), words=True)
