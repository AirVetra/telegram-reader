"""Reading the text out of a file's bytes (spec 023, technical spec 2.4).

Plain text, PDF (`pypdf`, only `extract_text` is ever called) and DOCX (standard library, only
`word/document.xml`). XLSX and PPTX are read by `attachment_office` (spec 035) through the
guard defined here. The module reads from memory, writes nothing and opens nothing by name.
"""

import contextlib
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from io import BytesIO
from typing import IO
from xml.etree import ElementTree

from tg_reader.attachments import MAX_EXPANDED_BYTES, WINDOW, Kind, normalize_text
from tg_reader.text_match import Passage


class NoText(Exception):
    """The file holds no text at all (for example a scan)."""


class PasswordProtected(Exception):
    """The file is protected by a password."""


class Damaged(Exception):
    """The file is damaged or not of the type its name says."""


class TooBigOpened(Exception):
    """The file expands past the limit once opened."""


class NoLimits(Exception):
    """The reading process could not set its limits, so the file was not opened (spec 036)."""


@dataclass(frozen=True)
class Extracted:
    """The text as shown (`normalize_text`) and the count of pages (PDF), sheets (XLSX) or
    slides (PPTX).

    From the XLSX and PPTX readers and from the child process `text` is only the part from
    `start` and `total` is the length of the whole text; from the other readers `total` is
    `None` and `text` is the whole text.

    `marks`: the parts (start, end) of `text` that the reader wrote itself, such as
    "[page 2]" and "Row 3: A=", in text order; a search looks past them (spec 052)."""

    text: str
    pages: int | None = None
    total: int | None = None
    marks: tuple[tuple[int, int], ...] = field(default=(), compare=False)
    # PDF only (spec 066): the pages with no text, as ranges (first, last), and how many
    # more such pages there are after the last range given.
    empty: tuple[tuple[int, int], ...] = ()
    empty_more: int = 0


MAX_EMPTY_RANGES = 20


def _ranges(numbers: list[int]) -> tuple[tuple[tuple[int, int], ...], int]:
    """`numbers` (rising) as at most `MAX_EMPTY_RANGES` ranges, and the count of the rest."""
    ranges: list[tuple[int, int]] = []
    for at, number in enumerate(numbers):
        if ranges and ranges[-1][1] == number - 1:
            ranges[-1] = (ranges[-1][0], number)
        elif len(ranges) < MAX_EMPTY_RANGES:
            ranges.append((number, number))
        else:
            return tuple(ranges), len(numbers) - at
    return tuple(ranges), 0


@dataclass(frozen=True)
class Searched:
    """What a search of one file's text found (spec 052): the passages (none: not every word
    is there), the length of the whole text, of which only the first
    `text_match.MAX_SEARCHED` characters are searched, and the count of pages, sheets or
    slides. `found` (spec 072, only when one word is enough): the positions of the words that
    are there, in the list of words."""

    passages: tuple[Passage, ...]
    total: int
    pages: int | None = None
    found: tuple[int, ...] = ()


_UTF16_MARKS = (b"\xff\xfe", b"\xfe\xff")


def read_text_file(data: bytes) -> Extracted:
    """UTF-8 with or without a byte order mark, or UTF-16 with a byte order mark; any other
    bytes are `Damaged`."""
    try:
        encoding = "utf-16" if data.startswith(_UTF16_MARKS) else "utf-8-sig"
        raw = data.decode(encoding)
    except UnicodeDecodeError as exc:
        raise Damaged from exc
    return Extracted(normalize_text(raw))


def _trim_breaks(text: str) -> str:
    return text.strip("\r\n")


def read_pdf(data: bytes) -> Extracted:
    """Text of each page after `[page N]`, pages joined by one line break. Locked, damaged and
    too big files raise their exception; a file with no text on any page raises `NoText`."""
    # Imported here, in the reader process: `pypdf` loads `pillow` when it is installed, and
    # the server process must load neither (spec 066).
    from pypdf import PdfReader
    from pypdf.errors import (
        DependencyError,
        FileNotDecryptedError,
        LimitReachedError,
        PyPdfError,
        WrongPasswordError,
    )

    parts: list[str] = []
    marks: list[tuple[int, int]] = []
    place = 0
    has_text = False
    size = 0
    empty: list[int] = []
    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise PasswordProtected
        pages = len(reader.pages)
        for number, page in enumerate(reader.pages, start=1):
            page_text = _trim_breaks(page.extract_text())
            if page_text.strip(" \t\r\n\f\v"):
                has_text = True
            else:
                empty.append(number)
            mark = f"[page {number}]"
            part = mark + (f"\n{page_text}" if page_text else "")
            size += len(part) + 1
            # Each page is made ready for showing by itself, so the place of its mark is
            # known. The guards keep `normalize_text` from trimming the ends of the page.
            parts.append(normalize_text(f"x{part}x")[1:-1])
            marks.append((place, place + len(mark)))
            place += len(parts[-1]) + 1
            if size > MAX_EXPANDED_BYTES:
                raise TooBigOpened
    except LimitReachedError as exc:
        raise TooBigOpened from exc
    except (FileNotDecryptedError, WrongPasswordError, DependencyError) as exc:
        raise PasswordProtected from exc
    except PyPdfError as exc:
        raise Damaged from exc
    if not has_text:
        raise NoText
    ranges, more = _ranges(empty)
    text = "\n".join(parts).strip("\n")
    return Extracted(text, pages, marks=tuple(marks), empty=ranges, empty_more=more)


_OLE_SIGNATURE = bytes.fromhex("D0CF11E0A1B11AE1")
_ENCRYPTED_PACKAGE = "EncryptedPackage".encode("utf-16-le")
_DOCX_MEMBER = "word/document.xml"
_FORBIDDEN = (b"<!DOCTYPE", b"<!ENTITY")
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
MAX_MEMBERS = 10_000  # members of one XLSX or PPTX package (spec 035)


class _Count:
    """The bytes opened so far, shared by all the parts of one file."""

    def __init__(self) -> None:
        self.used = 0

    def add(self, size: int) -> None:
        self.used += size
        if self.used > MAX_EXPANDED_BYTES:
            raise TooBigOpened


class _CappedXml:
    """A read-only stream over the member: stops at the cap and refuses a DTD or entity.

    The search for them is on bytes, so a part with a NUL byte is refused too: UTF-16 and UTF-32
    would hide the words from the search but not from the parser."""

    def __init__(self, source: IO[bytes], count: _Count | None = None) -> None:
        self._source = source
        self._count = count or _Count()
        self._tail = b""

    def read(self, size: int = -1) -> bytes:
        chunk = self._source.read(size if size > 0 else 65536)
        self._count.add(len(chunk))
        if b"\0" in chunk:
            raise Damaged
        window = self._tail + chunk
        if any(word in window for word in _FORBIDDEN):
            raise Damaged
        self._tail = window[-(max(map(len, _FORBIDDEN)) - 1) :]
        return chunk


def _refuse_ole(data: bytes) -> None:
    """A password-protected Office file is an OLE container, not a ZIP; no password is tried."""
    if data.startswith(_OLE_SIGNATURE):
        raise PasswordProtected if _ENCRYPTED_PACKAGE in data else Damaged


class OfficePackage:
    """The ZIP of an XLSX or PPTX. `part` is the only way to read a member: each one goes
    through the guarded stream, and all of them share one limit of `MAX_EXPANDED_BYTES`."""

    def __init__(self, data: bytes) -> None:
        _refuse_ole(data)
        self._zip = zipfile.ZipFile(BytesIO(data))
        infos = self._zip.infolist()
        if len(infos) > MAX_MEMBERS:
            raise TooBigOpened
        # Part names are equal whatever their case; two of them must not let the last win.
        if len({info.filename.casefold() for info in infos}) != len(infos):
            raise Damaged
        self._count = _Count()

    def has(self, name: str) -> bool:
        return name in self._zip.NameToInfo

    @contextlib.contextmanager
    def part(self, name: str) -> Iterator[_CappedXml]:
        """The member `name`; `KeyError` when there is none."""
        info = self._zip.getinfo(name)
        if self._count.used + info.file_size > MAX_EXPANDED_BYTES:
            raise TooBigOpened
        with self._zip.open(info) as member:
            yield _CappedXml(member, self._count)


def _docx_lines(stream: _CappedXml) -> list[str]:
    lines: list[str] = []
    stack: list[str] = []
    buffers: list[list[str]] = []
    cells: list[list[str]] = []  # paragraphs of the open cell, per table level
    rows: list[list[str]] = []  # cell texts of the open row, per table level
    tables = 0
    boxes = 0
    moved = 0  # open `w:moveFrom`: a tracked move still holds the text at its old place
    body: ElementTree.Element | None = None
    # The stream refuses a DTD or entity before the parser sees it (no entity expansion).
    for event, elem in ElementTree.iterparse(stream, events=("start", "end")):  # noqa: S314
        tag = elem.tag
        if event == "start":
            stack.append(tag)
            if tag == f"{_W}body":
                body = elem
            elif tag == f"{_W}p":
                buffers.append([])
            elif tag == f"{_W}moveFrom":
                moved += 1
            elif tag == f"{_W}txbxContent":
                boxes += 1
            elif tag == f"{_W}tbl":
                tables += 1
            elif tag == f"{_W}tr":
                rows.append([])
            elif tag == f"{_W}tc":
                cells.append([])
            continue
        stack.pop()
        parent = stack[-1] if stack else ""
        if tag == f"{_W}moveFrom":
            moved -= 1
        elif tag == f"{_W}t" and buffers and not moved:
            buffers[-1].append(elem.text or "")
        elif tag == f"{_W}tab" and buffers and not moved:
            buffers[-1].append("\t")
        elif tag in (f"{_W}br", f"{_W}cr") and buffers and not moved:
            buffers[-1].append("\n")
        elif tag == f"{_W}noBreakHyphen" and buffers and not moved:
            buffers[-1].append("-")
        elif tag == f"{_W}txbxContent":
            boxes -= 1
        elif tag == f"{_W}p":
            text = "".join(buffers.pop())
            if boxes == 0:
                if tables == 0 and parent in (f"{_W}body", f"{_W}sdtContent"):
                    lines.append(text)
                elif tables == 1 and cells and parent in (f"{_W}tc", f"{_W}sdtContent"):
                    cells[-1].append(text)
        elif tag == f"{_W}tc":
            texts = cells.pop()
            if tables == 1 and boxes == 0 and rows:
                rows[-1].append(" ".join(texts))
        elif tag == f"{_W}tr":
            row = rows.pop()
            if tables == 1 and boxes == 0:
                lines.append(" | ".join(row))
        elif tag == f"{_W}tbl":
            tables -= 1
        if parent == f"{_W}body" and body is not None:
            body.clear()
        else:
            elem.clear()
    return lines


def read_docx(data: bytes) -> Extracted:
    """Paragraphs and table rows of `word/document.xml`; see technical spec 2.4 for the rules."""
    _refuse_ole(data)
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            info = archive.getinfo(_DOCX_MEMBER)
            if info.file_size > MAX_EXPANDED_BYTES:
                raise TooBigOpened
            with archive.open(info) as member:
                lines = _docx_lines(_CappedXml(member))
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError, EOFError, zlib.error) as exc:
        raise Damaged from exc
    text = normalize_text("\n".join(lines))
    if not text.strip():
        raise NoText
    return Extracted(text)


def extract(kind: Kind, data: bytes, start: int = 1, window: int = WINDOW) -> Extracted:
    """The text of a file of `kind`. For XLSX and PPTX only the window from `start` is kept, at
    most `window` characters, and `total` says how long the whole text is; the other kinds give
    the whole text."""
    if kind in ("xlsx", "pptx"):
        from tg_reader import attachment_office  # here: it imports this module

        return attachment_office.read_office(kind, data, start, window)
    if kind == "text":
        return read_text_file(data)
    if kind == "pdf":
        return read_pdf(data)
    return read_docx(data)
