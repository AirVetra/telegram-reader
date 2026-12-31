"""Spec 044, slice 1: the rules of voice text on plain data, and the facts the reader gives.
No engine, no network; synthetic data only.
"""

import datetime

import pytest
from test_reader_attachments import _ROUND, _VOICE, _doc_media, _document, _facts, _msg

from tg_reader import errors, voice
from tg_reader.telegram.models import AttachmentFacts, MessageInfo

MESSAGE = MessageInfo(57, datetime.datetime(2026, 12, 25, tzinfo=datetime.UTC), "Anna", None, "")


def facts(**kwargs: object) -> AttachmentFacts:
    values: dict[str, object] = {
        "message": MESSAGE,
        "has_file": False,
        "file_name": None,
        "size": None,
        "protected": False,
        "timer": False,
        "speech": "voice",
        "duration": 42,
        "speech_size": 1000,
    }
    values.update(kwargs)
    return AttachmentFacts(**values)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("changes", "protected_chat", "expected"),
    [
        ({}, False, None),
        ({"speech": "round"}, False, None),
        ({}, True, errors.VOICE_PROTECTED),
        ({"protected": True, "timer": True}, False, errors.VOICE_PROTECTED),
        ({"timer": True, "speech": None}, False, errors.VOICE_TIMER),
        ({"speech": None, "duration": 999}, False, errors.NOT_SPEECH),
        ({"duration": 300}, False, None),
        ({"duration": 3600.5}, False, errors.VOICE_TOO_LONG),
        ({"duration": 3601, "speech_size": 10**9}, False, errors.VOICE_TOO_LONG),
        ({"duration": None}, False, None),
        ({"speech_size": 20 * 1024 * 1024}, False, None),
        ({"speech_size": 20 * 1024 * 1024 + 1}, False, errors.VOICE_TOO_LARGE),
        ({"speech_size": None}, False, None),
    ],
)
def test_classify_takes_the_first_rule(
    changes: dict[str, object], protected_chat: bool, expected: str | None
) -> None:
    assert voice.classify(facts(**changes), protected_chat) == expected


R = 16_000


def seconds(*pairs: tuple[float, float]) -> list[tuple[int, int]]:
    return [(int(a * R), int(b * R)) for a, b in pairs]


def test_cuts_without_speech_are_empty() -> None:
    assert voice.cut_ranges([], 60 * R) == []


def test_a_short_sound_is_one_piece_with_nothing_dropped() -> None:
    assert voice.cut_ranges(seconds((2, 3)), 10 * R) == [(0, 10 * R)]


def test_a_long_sound_is_cut_in_the_middle_of_the_longest_pause_in_reach() -> None:
    # Pauses: 14-15 s (1 s, middle 14.5 s), 25-25.5 s (0.5 s, middle 25.25 s).
    speech = seconds((0, 14), (15, 25), (25.5, 60))
    got = voice.cut_ranges(speech, 60 * R)
    assert got[0] == (0, int(14.5 * R))
    assert got[0][1] == got[1][0]
    assert got[-1][1] == 60 * R


def test_pieces_cover_the_whole_sound_and_stay_within_30_seconds() -> None:
    total = 300 * R
    got = voice.cut_ranges(seconds((0, 300)), total)  # no pause at all
    assert got[0][0] == 0 and got[-1][1] == total
    assert all(a[1] == b[0] for a, b in zip(got, got[1:], strict=False))
    assert all(end - start <= 30 * R for start, end in got)
    assert got[-1][1] - got[-1][0] >= 5 * R


def test_no_tail_shorter_than_5_seconds() -> None:
    got = voice.cut_ranges(seconds((0, 32)), 32 * R)
    assert len(got) == 2
    assert got[1][1] - got[1][0] >= 5 * R


def test_text_is_shortened_at_10_000_characters() -> None:
    assert voice.shorten("a" * 10_000) == "a" * 10_000
    assert voice.shorten("a" * 12_000) == "a" * 10_000 + "… [shortened]"


def test_text_as_shown_drops_controls_and_empty_lines() -> None:
    assert voice.clean("one\u202e\x07\n\n\ntwo \n") == "one\ntwo"


@pytest.mark.parametrize(
    ("value", "words"), [(0, "0:00"), (7.4, "0:07"), (65, "1:05"), (300, "5:00")]
)
def test_clock_words(value: float, words: str) -> None:
    assert voice.clock_words(value) == words


@pytest.mark.parametrize(
    ("attr", "speech"), [(_VOICE, "voice"), (_ROUND, "round")], ids=["voice", "round"]
)
async def test_facts_of_speech(attr: object, speech: str) -> None:
    got = await _facts(_msg(media=_doc_media(_document(attr, name=None, size=5000), ttl=None)))
    assert (got.speech, got.duration, got.speech_size) == (speech, 3, 5000)
    assert (got.has_file, got.file_name, got.size) == (False, None, None)


async def test_facts_of_a_document_have_no_speech() -> None:
    got = await _facts(_msg(media=_doc_media(_document())))
    assert (got.speech, got.duration, got.speech_size) == (None, None, None)


async def test_facts_of_a_view_once_voice_message() -> None:
    got = await _facts(_msg(media=_doc_media(_document(_VOICE, name=None), ttl=2147483647)))
    assert got.timer is True
