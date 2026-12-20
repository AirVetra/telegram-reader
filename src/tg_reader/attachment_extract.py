"""Reading the text out of a file's bytes (spec 023, technical spec 2.4).

Plain text, PDF (`pypdf`, only `extract_text` is ever called) and DOCX (standard library, only
`word/document.xml`). The module reads from memory, writes nothing and opens nothing by name.
"""

import zipfile
import zlib
from dataclasses import dataclass
from io import BytesIO
from typing import IO
from xml.etree import ElementTree

from pypdf import PdfReader
from pypdf.errors import (
    DependencyError,
    FileNotDecryptedError,
    LimitReachedError,
    PyPdfError,
    WrongPasswordError,
)

from tg_reader.attachments import MAX_EXPANDED_BYTES, Kind, normalize_text


class NoText(Exception):
    """The file holds no text at all (for example a scan)."""


class PasswordProtected(Exception):
    """The file is protected by a password."""


class Damaged(Exception):
    """The file is damaged or not of the type its name says."""


class TooBigOpened(Exception):
    """The file expands past the limit once opened."""


@dataclass(frozen=True)
class Extracted:
    """The text as shown (`normalize_text`) and, for a PDF, the page count.

    From the child process `text` is only the part from `start` and `total` is the length of the
    whole text; read in the main process, `total` is `None` and `text` is the whole text."""

    text: str
    pages: int | None = None
    total: int | None = None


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
    parts: list[str] = []
    has_text = False
    size = 0
    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise PasswordProtected
        pages = len(reader.pages)
        for number, page in enumerate(reader.pages, start=1):
            page_text = _trim_breaks(page.extract_text())
            has_text = has_text or bool(page_text.strip(" \t\r\n\f\v"))
            parts.append(f"[page {number}]" + (f"\n{page_text}" if page_text else ""))
            size += len(parts[-1]) + 1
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
    return Extracted(normalize_text("\n".join(parts)), pages)


_OLE_SIGNATURE = bytes.fromhex("D0CF11E0A1B11AE1")
_ENCRYPTED_PACKAGE = "EncryptedPackage".encode("utf-16-le")
_DOCX_MEMBER = "word/document.xml"
_FORBIDDEN = (b"<!DOCTYPE", b"<!ENTITY")
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class _CappedXml:
    """A read-only stream over the member: stops at the cap and refuses a DTD or entity."""

    def __init__(self, source: IO[bytes]) -> None:
        self._source = source
        self._count = 0
        self._tail = b""

    def read(self, size: int = -1) -> bytes:
        chunk = self._source.read(size if size > 0 else 65536)
        self._count += len(chunk)
        if self._count > MAX_EXPANDED_BYTES:
            raise TooBigOpened
        window = self._tail + chunk
        if any(word in window for word in _FORBIDDEN):
            raise Damaged
        self._tail = window[-(max(map(len, _FORBIDDEN)) - 1) :]
        return chunk


def _docx_lines(stream: _CappedXml) -> list[str]:
    lines: list[str] = []
    stack: list[str] = []
    buffers: list[list[str]] = []
    cells: list[list[str]] = []  # paragraphs of the open cell, per table level
    rows: list[list[str]] = []  # cell texts of the open row, per table level
    tables = 0
    boxes = 0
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
        if tag == f"{_W}t" and buffers:
            buffers[-1].append(elem.text or "")
        elif tag == f"{_W}tab" and buffers:
            buffers[-1].append("\t")
        elif tag in (f"{_W}br", f"{_W}cr") and buffers:
            buffers[-1].append("\n")
        elif tag == f"{_W}txbxContent":
            boxes -= 1
        elif tag == f"{_W}p":
            text = "".join(buffers.pop())
            if boxes == 0:
                if tables == 0 and parent in (f"{_W}body", f"{_W}sdtContent"):
                    lines.append(text)
                elif tables == 1 and parent == f"{_W}tc":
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
    if data.startswith(_OLE_SIGNATURE):
        raise PasswordProtected if _ENCRYPTED_PACKAGE in data else Damaged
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


def extract(kind: Kind, data: bytes) -> Extracted:
    """The text of a file of `kind`."""
    if kind == "text":
        return read_text_file(data)
    if kind == "pdf":
        return read_pdf(data)
    return read_docx(data)
