"""Pure units for `tg_reader.attachments` (spec 023, technical spec 2.3 and 4.1)."""

import datetime
import itertools

import pytest

from tg_reader import attachments
from tg_reader.attachments import (
    MAX_FILE_BYTES,
    WINDOW,
    Notice,
    Readable,
    classify,
    count_words,
    kind_for_name,
    normalize_text,
    page_words,
    size_words,
    take_window,
)
from tg_reader.errors import HAS_TIMER, NO_FILE, PROTECTED_MESSAGE, TOO_BIG, TYPE_NOT_SUPPORTED
from tg_reader.telegram.models import AttachmentFacts, MessageInfo

MB20 = 20 * 1024 * 1024
_MESSAGE = MessageInfo(
    70, datetime.datetime(2026, 12, 18, 9, 12, tzinfo=datetime.UTC), "Anna", None, ""
)


def _facts(
    *,
    name: str | None = "notes.txt",
    size: int | None = 1024,
    has_file: bool = True,
    protected: bool = False,
    timer: bool = False,
) -> AttachmentFacts:
    return AttachmentFacts(_MESSAGE, has_file, name, size, protected, timer)


def test_constants_are_the_specified_ones() -> None:
    assert MAX_FILE_BYTES == MB20
    assert attachments.MAX_EXPANDED_BYTES == 100 * 1024 * 1024
    assert (WINDOW, attachments.MAX_MESSAGES) == (15_000, 3)
    assert (attachments.ATTACHMENT_BUDGET, attachments.STOP_TOLERANCE) == (30.0, 5.0)


# -- classify: the order of functional 2.2 --------------------------------------------------

# Changed on purpose by spec 035: the unknown type of these cases was "a.xlsx", now "a.xls".

_BAD = {
    "protected": _facts(protected=True, has_file=False, timer=True, name="a.xls", size=MB20 + 1),
    "timer": _facts(timer=True, has_file=False, name="a.xls", size=MB20 + 1),
    "no_file": _facts(has_file=False, name="a.xls", size=MB20 + 1),
    "type": _facts(name="a.xls", size=MB20 + 1),
    "size": _facts(name="a.pdf", size=MB20 + 1),
}
_TEXT = {
    "protected": PROTECTED_MESSAGE,
    "timer": HAS_TIMER,
    "no_file": NO_FILE,
    "type": TYPE_NOT_SUPPORTED,
    "size": TOO_BIG,
}


@pytest.mark.parametrize(
    ("first", "second"), list(itertools.combinations(list(_TEXT), 2)), ids=lambda x: x
)
def test_every_pair_of_the_precedence(first: str, second: str) -> None:
    """Of two rules that both apply, the earlier one is shown."""
    # A message that fails both rules: take the fact set of the later rule and add the earlier.
    facts = {
        "protected": {"protected": True},
        "timer": {"timer": True},
        "no_file": {"has_file": False},
        "type": {"name": "a.xls"},
        "size": {"size": MB20 + 1},
    }
    merged = {**facts[second], **facts[first]}
    assert classify(_facts(**merged), False) == Notice(_TEXT[first])  # type: ignore[arg-type]


@pytest.mark.parametrize("rule", list(_BAD))
def test_each_rule_alone_gives_its_text(rule: str) -> None:
    assert classify(_BAD[rule], False) == Notice(_TEXT[rule])


def test_the_chat_flag_counts_as_protection() -> None:
    assert classify(_facts(), True) == Notice(PROTECTED_MESSAGE)


def test_protection_comes_before_the_timer_and_the_type() -> None:
    assert classify(_facts(protected=True, timer=True, name="a.xls"), False) == Notice(
        PROTECTED_MESSAGE
    )


def test_exactly_20_mb_is_read() -> None:
    """Row e: `>` at the limit, so exactly 20 MB is read."""
    assert classify(_facts(name="a.pdf", size=MB20), False) == Readable("pdf")


def test_one_byte_more_than_20_mb_is_refused() -> None:
    assert classify(_facts(name="a.pdf", size=MB20 + 1), False) == Notice(TOO_BIG)


def test_unknown_size_passes_to_the_stream_cap() -> None:
    assert classify(_facts(size=None), False) == Readable("text")


def test_type_ignores_capitals() -> None:
    """Row f: the ending is compared with capitals ignored."""
    assert classify(_facts(name="Contract.PDF"), False) == Readable("pdf")
    assert classify(_facts(name="Report.DocX"), False) == Readable("docx")
    assert classify(_facts(name="LOG.TXT"), False) == Readable("text")


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("a.txt", "text"),
        ("a.md", "text"),
        ("a.csv", "text"),
        ("a.tsv", "text"),
        ("a.json", "text"),
        ("a.log", "text"),
        ("a.pdf", "pdf"),
        ("a.docx", "docx"),
        ("a.xlsx", "xlsx"),
        ("B.PPTX", "pptx"),
        ("a.b.txt", "text"),
    ],
)
def test_supported_endings(name: str, kind: str) -> None:
    assert kind_for_name(name) == kind


@pytest.mark.parametrize(
    "name",
    [
        None,
        "",
        "noending",
        "ends.with.dot.",
        "a.pdf.exe",
        "a.doc",
        "a.xls",
        "a.ppt",
        "a.xlsm",
        "a.pptm",
        "a.pdfx",
    ],
)
def test_unsupported_names(name: str | None) -> None:
    assert kind_for_name(name) is None
    assert classify(_facts(name=name), False) == Notice(TYPE_NOT_SUPPORTED)


def test_type_words_and_count_words_of_the_office_kinds() -> None:
    assert (attachments.type_word("xlsx"), attachments.type_word("pptx")) == ("XLSX", "PPTX")
    assert attachments.count_words_for("xlsx", 1) == "1 sheet"
    assert attachments.count_words_for("xlsx", 2) == "2 sheets"
    assert attachments.count_words_for("pptx", 1) == "1 slide"
    assert attachments.count_words_for("pptx", 1_200) == "1,200 slides"
    assert attachments.count_words_for("pdf", 1) == "1 page"
    assert attachments.count_words_for("pdf", 3) == "3 pages"


# -- normalize_text --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("a\r\nb", "a\nb"),
        ("a\rb", "a\nb"),
        ("a\x0bb\x0cc", "a\nb\nc"),
        ("a\x85b", "a\nb"),
        ("a\u2028b\u2029c", "a\nb\nc"),
        ("a\tb", "a\tb"),
        ("a\x00b\x1bc", "abc"),
        ("a\u202eb\u200fc", "abc"),
        ("a\u200cb\u200dc", "a\u200cb\u200dc"),
        ("a\ufeffb\u00adc", "abc"),
        ("a\ud800b", "ab"),
        ("a\U000e0001b", "ab"),
        ("\n\nabc\n\r\n", "abc"),
        ("  abc  ", "  abc  "),
        ("a\n\nb", "a\n\nb"),
        ("\U0001f600", "\U0001f600"),
        ("", ""),
    ],
)
def test_normalize_text(raw: str, expected: str) -> None:
    assert normalize_text(raw) == expected


def test_an_emoji_counts_as_one_character() -> None:
    assert len(normalize_text("a\U0001f600b")) == 3


def test_the_example_of_the_spec_has_19_characters() -> None:
    assert len(normalize_text("Buy milk\r\nCall Boris\r\n")) == 19


# -- take_window -----------------------------------------------------------------------------

TEXT_45K = "x" * 45_000


def test_first_window() -> None:
    w = take_window(TEXT_45K, 1)
    assert w is not None
    assert (len(w.shown), w.first, w.last, w.total, w.more) == (15_000, 1, 15_000, 45_000, True)


def test_second_and_third_windows() -> None:
    w = take_window(TEXT_45K, 15_001)
    assert w is not None
    assert (w.first, w.last, w.more) == (15_001, 30_000, True)
    w = take_window(TEXT_45K, 30_001)
    assert w is not None
    assert (w.first, w.last, w.more) == (30_001, 45_000, False)


def test_window_starts_at_the_given_character() -> None:
    text = "".join(chr(0x4E00 + i % 100) for i in range(20_000))
    w = take_window(text, 15_001)
    assert w is not None
    assert w.shown == text[15_000:]
    assert (w.last, w.more) == (20_000, False)


def test_a_short_text_is_whole() -> None:
    w = take_window("abc", 1)
    assert w is not None
    assert (w.shown, w.first, w.last, w.total, w.more) == ("abc", 1, 3, 3, False)


def test_start_after_the_end_gives_nothing() -> None:
    assert take_window(TEXT_45K, 50_000) is None
    assert take_window(TEXT_45K, 45_001) is None
    assert take_window("", 1) is None


def test_start_at_the_last_character() -> None:
    w = take_window(TEXT_45K, 45_000)
    assert w is not None
    assert (w.shown, w.first, w.last, w.more) == ("x", 45_000, 45_000, False)


# -- words -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("size", "words"),
    [(1, "1 KB"), (1024, "1 KB"), (1025, "2 KB"), (86_016, "84 KB"), (MB20, "20,480 KB")],
)
def test_size_words(size: int, words: str) -> None:
    assert size_words(size) == words


def test_count_words() -> None:
    assert (count_words(999), count_words(1000), count_words(45_000)) == ("999", "1,000", "45,000")


def test_page_words() -> None:
    assert (page_words(1), page_words(2), page_words(1200)) == ("1 page", "2 pages", "1,200 pages")
