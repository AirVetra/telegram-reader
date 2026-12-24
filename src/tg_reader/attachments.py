"""What to read from an attachment, and how to show it (spec 023, technical spec 2.3).

A leaf module: no Telegram client, no third-party package and no input or output. It decides
from plain facts only, so every rule of the functional spec can be tested on plain data.
"""

import unicodedata
from dataclasses import dataclass
from typing import Literal, NamedTuple

from tg_reader.errors import (
    HAS_TIMER,
    NO_FILE,
    PROTECTED_MESSAGE,
    RICH_FILES_NOT_READ,
    TOO_BIG,
    TYPE_NOT_SUPPORTED,
)
from tg_reader.names import BIDI, LINE_BREAKS
from tg_reader.telegram.models import AttachmentFacts

MAX_FILE_BYTES = 20 * 1024 * 1024  # exactly 20 MB is read
MAX_EXPANDED_BYTES = 100 * 1024 * 1024
WINDOW = 15_000  # characters of one file shown in one request
MAX_MESSAGES = 3
ATTACHMENT_BUDGET = 30.0  # seconds
STOP_TOLERANCE = 5.0  # seconds allowed for stopping

type Kind = Literal["pdf", "docx", "xlsx", "pptx", "text"]

_KINDS: dict[str, Kind] = {
    "pdf": "pdf",
    "docx": "docx",
    "xlsx": "xlsx",
    "pptx": "pptx",
    "txt": "text",
    "md": "text",
    "csv": "text",
    "tsv": "text",
    "json": "text",
    "log": "text",
}
_TYPE_WORDS: dict[Kind, str] = {
    "pdf": "PDF",
    "docx": "DOCX",
    "xlsx": "XLSX",
    "pptx": "PPTX",
    "text": "text",
}
_COUNT_UNITS: dict[Kind, str] = {"xlsx": "sheet", "pptx": "slide"}  # other kinds count pages
_KEPT_JOINERS = "\u200c\u200d"  # emoji and Persian text need them


@dataclass(frozen=True)
class Readable:
    """The verdict "fetch and read this file as `kind`"."""

    kind: Kind


@dataclass(frozen=True)
class Notice:
    """The verdict "show this line in place of the text; no fetch"."""

    text: str


type Verdict = Readable | Notice


class Window(NamedTuple):
    """One part of a text. Positions are 1-based and inclusive."""

    shown: str
    first: int
    last: int
    total: int
    more: bool


def kind_for_name(name: str | None) -> Kind | None:
    """The kind of file from the text after the last dot (capitals ignored), or `None`."""
    if not name or "." not in name:
        return None
    return _KINDS.get(name.rpartition(".")[2].lower())


def classify(facts: AttachmentFacts, chat_protected: bool) -> Verdict:
    """The first rule that applies, in the order of functional 2.2: protected message or chat,
    timer, no file, type by name, size. An unknown size passes; the stream cap in the reader
    enforces the limit then."""
    if facts.protected or chat_protected:
        return Notice(PROTECTED_MESSAGE)
    if facts.timer:
        return Notice(HAS_TIMER)
    if not facts.has_file:
        return Notice(RICH_FILES_NOT_READ if facts.message.has_rich_files else NO_FILE)
    kind = kind_for_name(facts.file_name)
    if kind is None:
        return Notice(TYPE_NOT_SUPPORTED)
    if facts.size is not None and facts.size > MAX_FILE_BYTES:
        return Notice(TOO_BIG)
    return Readable(kind)


def normalize_text(raw: str) -> str:
    """The text as shown (functional 2.1): every line break kind becomes one line break, a tab
    stays, characters that are not printable are dropped, and leading and trailing line breaks
    of the whole text are removed."""
    text = raw.replace("\r\n", "\n")
    kept: list[str] = []
    for ch in text:
        if ch in LINE_BREAKS:
            kept.append("\n")
        elif ch in ("\n", "\t"):
            kept.append(ch)
        elif ch in BIDI:
            continue
        elif ch in _KEPT_JOINERS:
            kept.append(ch)
        elif unicodedata.category(ch) in ("Cc", "Cs", "Cn", "Cf"):
            continue
        else:
            kept.append(ch)
    return "".join(kept).strip("\n")


def take_window(text: str, start: int) -> Window | None:
    """Up to `WINDOW` characters from the 1-based position `start`. `None` when `start` is
    beyond the end (the caller shows the "after the end" notice)."""
    total = len(text)
    if start > total:
        return None
    shown = text[start - 1 : start - 1 + WINDOW]
    last = start - 1 + len(shown)
    return Window(shown, start, last, total, last < total)


def type_word(kind: Kind) -> str:
    return _TYPE_WORDS[kind]


def count_words(number: int) -> str:
    """A number with a comma from 1,000 ("45,000")."""
    return f"{number:,}"


def size_words(size_bytes: int) -> str:
    """Kilobytes (1 KB = 1,024 bytes), rounded up ("84 KB", "20,480 KB")."""
    return f"{count_words(-(-size_bytes // 1024))} KB"


def page_words(pages: int) -> str:
    return "1 page" if pages == 1 else f"{count_words(pages)} pages"


def count_words_for(kind: Kind, number: int) -> str:
    """The count of the "File:" line: sheets of a spreadsheet, slides of a presentation, pages
    otherwise (spec 035)."""
    unit = _COUNT_UNITS.get(kind)
    if unit is None:
        return page_words(number)
    return f"1 {unit}" if number == 1 else f"{count_words(number)} {unit}s"
