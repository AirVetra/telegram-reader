"""Reading the text out of an XLSX or PPTX (spec 035, technical spec 2.4 to 2.7).

Standard library only. Every part is opened through `OfficePackage.part`, so one guard and one
limit of opened bytes cover the whole file. The text is built while the parts are read and only
the window from `start` is kept, so a string used in many cells costs no memory. Nothing outside
the ZIP is opened and nothing is written.
"""

import datetime
import math
import posixpath
import re
import zipfile
import zlib
from collections.abc import Iterator
from xml.etree import ElementTree

from tg_reader.attachment_extract import (
    Damaged,
    Extracted,
    NoText,
    OfficePackage,
    TooBigOpened,
)
from tg_reader.attachments import MAX_EXPANDED_BYTES, WINDOW, Kind, normalize_text
from tg_reader.names import LINE_BREAKS

_S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_R_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_RELATIONSHIP = "{http://schemas.openxmlformats.org/package/2006/relationships}Relationship"

_Element = ElementTree.Element
_SPACES = str.maketrans(dict.fromkeys(LINE_BREAKS + "\t", " "))


class _Text:
    """The text as it grows: its whole length, and the part from `start` (one window)."""

    def __init__(self, start: int, window: int = WINDOW) -> None:
        self._first = start - 1
        self._end = self._first + window
        self._kept: list[str] = []
        self._marks: list[tuple[int, int]] = []  # the reader's own words, within the window
        self.total = 0
        self.has_content = False  # a cell value or slide text, not only sheet and slide lines

    def add(self, piece: str) -> None:
        low = max(self._first - self.total, 0)
        high = self._end - self.total
        self.total += len(piece)
        # The same figure as the opened size: it stops a shared string repeated without end.
        if self.total > MAX_EXPANDED_BYTES:
            raise TooBigOpened
        if high > low and (part := piece[low:high]):
            self._kept.append(part)

    def own(self, piece: str) -> None:
        """A piece that the reader wrote, not the file."""
        start = max(self.total - self._first, 0)
        end = min(self.total + len(piece), self._end) - self._first
        if end > start:
            if self._marks and self._marks[-1][1] == start:
                start = self._marks.pop()[0]
            self._marks.append((start, end))
        self.add(piece)

    def new_line(self) -> None:
        if self.total:
            self.add("\n")

    def line(self, text: str) -> None:
        self.new_line()
        self.add(text)

    def result(self, count: int) -> Extracted:
        if not self.has_content:
            raise NoText
        return Extracted("".join(self._kept), count, self.total, tuple(self._marks))


def _flat(value: str) -> str:
    """One value on one line: a line break or a tab is one space; then as all shown text."""
    if value.isprintable():  # the usual case, without a loop in Python
        return value
    return normalize_text(value.replace("\r\n", " ").translate(_SPACES))


def _escaped(value: str) -> str:
    """A value that cannot look like two cells: `\\` and `|` are written with a `\\`."""
    return _flat(value).replace("\\", "\\\\").replace("|", "\\|")


def _walk(
    package: OfficePackage, name: str, wanted: frozenset[str], starts: frozenset[str] = frozenset()
) -> Iterator[tuple[str, _Element, _Element | None]]:
    """`("start", element, parent)` and `("close", element, parent)` as an element of `starts`
    opens and closes, and `("end", element, parent)` for each element of `wanted` with all that
    is inside it. Whatever has been handled, and whatever is outside a wanted element, is
    removed from the tree at once, so the tree does not grow with the part."""
    with package.part(name) as stream:
        stack: list[_Element] = []
        inside = 0
        # The stream refuses a DTD or entity before the parser sees it (no entity expansion).
        for event, elem in ElementTree.iterparse(stream, events=("start", "end")):  # noqa: S314
            if event == "start":
                parent = stack[-1] if stack else None
                stack.append(elem)
                inside += elem.tag in wanted
                if elem.tag in starts:
                    yield "start", elem, parent
                continue
            stack.pop()
            parent = stack[-1] if stack else None
            if elem.tag in wanted:
                inside -= 1
                yield "end", elem, parent
            elif elem.tag in starts:
                yield "close", elem, parent
            if inside == 0 and parent is not None:
                parent.remove(elem)


# --- relationships ----------------------------------------------------------------------------


def _relationships(package: OfficePackage, source: str) -> dict[str, tuple[str, str]]:
    """`Id` -> (last word of the type, member name) for the parts that `source` points to.
    A target outside the package is ignored."""
    folder, _, base = source.rpartition("/")
    found: dict[str, tuple[str, str]] = {}
    name = posixpath.join(folder, "_rels", f"{base}.rels")
    for _, elem, _ in _walk(package, name, frozenset({_RELATIONSHIP})):
        if elem.get("TargetMode") == "External":
            continue
        target = elem.get("Target", "")
        if target.startswith("/"):
            member = posixpath.normpath(target.lstrip("/"))
        else:
            member = posixpath.normpath(posixpath.join(folder, target))
        if member == ".." or member.startswith("../") or "\\" in member or "\0" in member:
            continue  # the target leaves the package, or is no part name at all
        found[elem.get("Id", "")] = (elem.get("Type", "").rpartition("/")[2], member)
    return found


def _of_type(rels: dict[str, tuple[str, str]], kind: str) -> str | None:
    return next((member for type_, member in rels.values() if type_ == kind), None)


# --- number formats and dates (technical spec 2.5) --------------------------------------------

_BUILT_IN = {
    **dict.fromkeys((14, 15, 16, 17), "date"),
    22: "datetime",
    **dict.fromkeys((18, 19, 20, 21, 45, 47), "time"),
    46: "elapsed",
}
_LITERALS = re.compile(r'"[^"]*"|\\.|_.|\*.')
_ELAPSED = re.compile(r"\[(h+|m+|s+)\]")
_BRACKETS = re.compile(r"\[[^\]]*\]")


def _format_kind(code: str) -> str | None:
    """ "date", "datetime", "time", "elapsed" or `None` (a number) for a custom format code."""
    section = _LITERALS.sub("", code).split(";")[0].lower()
    if _ELAPSED.search(section):
        return "elapsed"
    letters = set(_BRACKETS.sub("", section))
    day = bool(letters & {"y", "d"})
    clock = bool(letters & {"h", "s"})
    if day and clock:
        return "datetime"
    if day:
        return "date"
    if clock:
        return "time"
    return "date" if "m" in letters else None


def _clock(seconds: int) -> str:
    minutes, second = divmod(seconds, 60)
    hour, minute = divmod(minutes, 60)
    return f"{hour:02}:{minute:02}:{second:02}"


def _day(days: int, date1904: bool) -> str | None:
    """The date of a serial day, or `None` outside the date range."""
    if date1904:
        base = datetime.date(1904, 1, 1)
    elif days == 60:
        return "1900-02-29"  # Excel counts a day that did not exist
    elif days < 1:
        return None
    else:
        base = datetime.date(1899, 12, 30 if days > 60 else 31)
    try:
        return (base + datetime.timedelta(days=days)).isoformat()
    except OverflowError:
        return None


def _date_text(number: float, kind: str, date1904: bool) -> str | None:
    """The serial `number` as its format shows it, or `None` to show it as a number."""
    if not 0 <= number < 1e9:  # also not a number and infinity
        return None
    total = round(number * 86400)
    days, seconds = divmod(total, 86400)
    if kind == "elapsed":
        minutes, second = divmod(total, 60)
        hour, minute = divmod(minutes, 60)
        return f"{hour}:{minute:02}:{second:02}"
    if kind == "time":
        return _clock(seconds)
    day = _day(days, date1904)
    if day is None or kind == "date":
        return day
    return f"{day} {_clock(seconds)}"


_INTEGER = re.compile(r"-?\d+")


def _number_text(stored: str, kind: str | None, date1904: bool) -> str:
    try:
        number = float(stored)
    except ValueError:
        return _escaped(stored)
    if kind is not None and (shown := _date_text(number, kind, date1904)) is not None:
        return shown
    if _INTEGER.fullmatch(stored):
        return stored
    if not math.isfinite(number):
        return _escaped(stored)
    return repr(number).removesuffix(".0")


# --- XLSX -------------------------------------------------------------------------------------

_WORKBOOK = "xl/workbook.xml"


def _rich_text(elem: _Element) -> str:
    """The text of a `si` or `is`: its `t` and `r/t`; phonetic runs are not part of it."""
    pieces: list[str] = []
    for child in elem:
        if child.tag == f"{_S}t":
            pieces.append(child.text or "")
        elif child.tag == f"{_S}r":
            pieces.extend(t.text or "" for t in child.findall(f"{_S}t"))
    return "".join(pieces)


class _SharedStrings:
    """The shared strings, each made into a shown value once, when a cell first uses it."""

    def __init__(self, package: OfficePackage, name: str | None) -> None:
        self._raw: list[str] = []
        if name is not None:
            for _, elem, _ in _walk(package, name, frozenset({f"{_S}si"})):
                self._raw.append(_rich_text(elem))
        self._done = bytearray(len(self._raw))

    def shown(self, index: str) -> str:
        number = int(index)
        if not 0 <= number < len(self._raw):
            raise Damaged
        if not self._done[number]:
            self._raw[number] = _escaped(self._raw[number])
            self._done[number] = 1
        return self._raw[number]


def _styles(package: OfficePackage, name: str | None) -> list[str | None]:
    """The kind of date or time (or `None`) of each cell style, by its number."""
    if name is None:
        return []
    custom: dict[int, str | None] = {}
    used: list[int] = []
    wanted = frozenset({f"{_S}numFmt", f"{_S}xf"})
    for _, elem, parent in _walk(package, name, wanted):
        if elem.tag == f"{_S}numFmt":
            custom[int(elem.get("numFmtId", "0"))] = _format_kind(elem.get("formatCode", ""))
        elif parent is not None and parent.tag == f"{_S}cellXfs":
            used.append(int(elem.get("numFmtId", "0")))
    return [custom[fmt] if fmt in custom else _BUILT_IN.get(fmt) for fmt in used]


def _column_number(ref: str) -> int:
    number = 0
    for ch in ref:
        if not "A" <= ch <= "Z":
            break
        number = number * 26 + ord(ch) - ord("A") + 1
    return number


def _column_letters(number: int) -> str:
    letters = ""
    while number > 0:
        number, rest = divmod(number - 1, 26)
        letters = chr(ord("A") + rest) + letters
    return letters


class _Own(str):
    """A cell value that the reader wrote in place of the file's."""


class _Workbook:
    def __init__(self, package: OfficePackage, text: _Text) -> None:
        self.package = package
        self.text = text
        self.date1904 = False
        sheets: list[tuple[str, str, str]] = []  # name, state, relationship id
        wanted = frozenset({f"{_S}sheet", f"{_S}workbookPr"})
        root = frozenset({f"{_S}workbook"})
        is_workbook = False
        for event, elem, parent in _walk(package, _WORKBOOK, wanted, root):
            if event == "start":
                is_workbook = is_workbook or parent is None
            elif event == "close":
                continue
            elif elem.tag == f"{_S}workbookPr":
                self.date1904 = elem.get("date1904") in ("1", "true")
            else:
                sheets.append((elem.get("name", ""), elem.get("state", ""), elem.get(_R_ID, "")))
        if not is_workbook:  # for example a strict Open XML file, with other namespaces
            raise Damaged
        self.sheets = sheets
        self.rels = _relationships(package, _WORKBOOK)
        self.strings = _SharedStrings(package, _of_type(self.rels, "sharedStrings"))
        self.styles = _styles(package, _of_type(self.rels, "styles"))

    def read(self) -> Extracted:
        for name, state, rid in self.sheets:
            self.text.new_line()
            self.text.own("[sheet: ")
            self.text.add(_flat(name))  # the name of the sheet is the file's
            self.text.own("]")
            if state in ("hidden", "veryHidden"):
                self.text.own(" (hidden)")
                continue
            type_, member = self.rels[rid]
            if type_ == "worksheet":  # a chart or dialog sheet has no cells
                self._sheet(member)
        return self.text.result(len(self.sheets))

    def _sheet(self, member: str) -> None:
        row_number = column = 0
        shown_row = False
        masters: dict[str, str] = {}  # shared formula number -> the cell that holds its text
        wanted = frozenset({f"{_S}c"})
        for event, elem, _ in _walk(self.package, member, wanted, frozenset({f"{_S}row"})):
            if event == "start":
                row_number = int(elem.get("r") or row_number + 1)
                column = 0
                shown_row = False
                continue
            if event == "close":
                continue
            ref = elem.get("r", "")
            column = _column_number(ref) or column + 1
            address = f"{_column_letters(column)}{row_number}"
            value = self._value(elem, address, masters)
            if not value:
                continue
            if shown_row:
                self.text.own(" | ")
            else:
                self.text.new_line()
                self.text.own(f"Row {row_number}: ")
                shown_row = True
            self.text.own(f"{_column_letters(column)}=")
            (self.text.own if isinstance(value, _Own) else self.text.add)(value)
            self.text.has_content = self.text.has_content or not value.isspace()

    def _value(self, cell: _Element, address: str, masters: dict[str, str]) -> str:
        """The shown value of a cell; "" for a cell with nothing in it."""
        type_ = cell.get("t", "n")
        formula = cell.find(f"{_S}f")
        if formula is not None and formula.text and formula.get("t") == "shared":
            masters[formula.get("si", "")] = address
        if type_ == "inlineStr":
            inline = cell.find(f"{_S}is")
            return "" if inline is None else _escaped(_rich_text(inline))
        stored_element = cell.find(f"{_S}v")
        stored = None if stored_element is None else stored_element.text
        if stored is None:
            if type_ == "str" and stored_element is not None:
                return ""  # the stored value of the formula is an empty text
            return self._formula(formula, masters)
        if type_ == "s":
            return self.strings.shown(stored)
        if type_ == "b":
            return "TRUE" if stored in ("1", "true") else "FALSE"
        if type_ != "n":  # str, e, d: as stored
            return _escaped(stored)
        style = int(cell.get("s", "0"))
        kind = self.styles[style] if 0 <= style < len(self.styles) else None
        return _number_text(stored, kind, self.date1904)

    def _formula(self, formula: _Element | None, masters: dict[str, str]) -> str:
        if formula is None:
            return ""
        if formula.text:
            return f"={_escaped(formula.text)}"
        if formula.get("t") != "shared":
            return ""
        master = masters.get(formula.get("si", ""))
        return _Own(f"=(shared formula of {master})" if master else "=(shared formula)")


# --- PPTX -------------------------------------------------------------------------------------

_PRESENTATION = "ppt/presentation.xml"
_SHAPE = f"{_P}sp"
_FRAME = f"{_P}graphicFrame"


def _paragraph(paragraph: _Element) -> str:
    pieces: list[str] = []
    for child in paragraph:
        if child.tag in (f"{_A}r", f"{_A}fld"):
            pieces.extend(t.text or "" for t in child.findall(f"{_A}t"))
        elif child.tag == f"{_A}br":
            pieces.append("\n")
    return normalize_text("".join(pieces))


def _paragraphs(shape: _Element) -> list[str]:
    body = shape.find(f"{_P}txBody")
    if body is None:
        return []
    return [text for p in body.findall(f"{_A}p") if (text := _paragraph(p))]


def _placeholder(shape: _Element) -> str | None:
    """The placeholder type of a shape, or `None` when it is no placeholder."""
    found = shape.find(f"{_P}nvSpPr/{_P}nvPr/{_P}ph")
    return None if found is None else found.get("type", "")


def _table_lines(frame: _Element) -> tuple[list[tuple[str, str]], bool]:
    """The "Row n:" lines of the tables in a frame, each as the reader's part and the file's,
    and whether any cell holds text."""
    lines: list[tuple[str, str]] = []
    has_text = False
    for table in frame.iter(f"{_A}tbl"):
        for number, table_row in enumerate(table.findall(f"{_A}tr"), start=1):
            cells: list[str] = []
            for cell in table_row.findall(f"{_A}tc"):
                if {cell.get("hMerge"), cell.get("vMerge")} & {"1", "true"}:
                    continue
                paragraphs = [_paragraph(p) for p in cell.iter(f"{_A}p")]
                cells.append(_escaped(" ".join(p for p in paragraphs if p)))
            has_text = has_text or any(cells)
            lines.append((f"Row {number}: ", " | ".join(cells)))
    return lines, has_text


class _Hidden(Exception):
    """The slide has `show="0"`: nothing else of it is used."""


def _shapes(package: OfficePackage, member: str, root: str) -> Iterator[_Element]:
    """The shapes and frames of a slide or notes part in file order, groups included. Of an
    `AlternateContent` only the first `Choice` is read, so no text comes twice. `root` is the
    name the part must start with; a hidden slide raises `_Hidden` at that point."""
    choices: list[int] = []  # choices seen, per open AlternateContent
    skipped: list[bool] = []  # per open Choice or Fallback
    top = f"{_P}{root}"
    containers = frozenset({f"{_MC}AlternateContent", f"{_MC}Choice", f"{_MC}Fallback", top})
    found_root = False
    for event, elem, parent in _walk(package, member, frozenset({_SHAPE, _FRAME}), containers):
        if parent is None:  # the root of the part
            if event == "start" and elem.tag == top:
                found_root = True
                if elem.get("show") in ("0", "false"):
                    raise _Hidden
        elif event == "end":
            if not any(skipped):
                yield elem
        elif elem.tag == f"{_MC}AlternateContent":
            if event == "start":
                choices.append(0)
            else:
                choices.pop()
        elif event == "close":
            skipped.pop()
        elif elem.tag == f"{_MC}Fallback":
            skipped.append(True)
        else:
            skipped.append(bool(choices) and choices[-1] > 0)
            if choices:
                choices[-1] += 1
    if not found_root:
        raise Damaged


def _read_slide(package: OfficePackage, member: str, text: _Text, number: int) -> None:
    """The lines of one visible slide, its "[slide n]" line first."""
    title: list[tuple[str, str]] = []  # the reader's part of a line, then the file's
    body: list[tuple[str, str]] = []
    for shape in _shapes(package, member, "sld"):
        if shape.tag == _FRAME:
            lines, has_text = _table_lines(shape)
            body.extend(lines)
            text.has_content = text.has_content or has_text
            continue
        paragraphs = _paragraphs(shape)
        into = title if _placeholder(shape) in ("title", "ctrTitle") else body
        into.extend(("", paragraph) for paragraph in paragraphs)
        text.has_content = text.has_content or any(p.strip() for p in paragraphs)
    for own, line in ((f"[slide {number}]", ""), *title, *body):
        text.new_line()
        text.own(own)
        text.add(line)


def _read_notes(package: OfficePackage, member: str, text: _Text) -> None:
    lines = [
        line
        for shape in _shapes(package, member, "notes")
        if shape.tag == _SHAPE and _placeholder(shape) == "body"
        for line in _paragraphs(shape)
    ]
    for number, line in enumerate(lines):
        text.new_line()
        text.own("Notes: " if number == 0 else "")
        text.add(line)
        text.has_content = text.has_content or bool(line.strip())


def _presentation(package: OfficePackage, text: _Text) -> Extracted:
    ids: list[str] = []
    is_presentation = False
    wanted, root = frozenset({f"{_P}sldId"}), frozenset({f"{_P}presentation"})
    for event, elem, _ in _walk(package, _PRESENTATION, wanted, root):
        if event == "start":
            is_presentation = True
        elif event == "end":
            ids.append(elem.get(_R_ID, ""))
    if not is_presentation:  # for example a strict Open XML file, with other namespaces
        raise Damaged
    rels = _relationships(package, _PRESENTATION)
    for number, rid in enumerate(ids, start=1):
        member = rels[rid][1]
        try:
            _read_slide(package, member, text, number)
        except _Hidden:
            text.new_line()
            text.own(f"[slide {number}] (hidden)")
            continue
        folder, _, base = member.rpartition("/")
        if package.has(posixpath.join(folder, "_rels", f"{base}.rels")):
            notes = _of_type(_relationships(package, member), "notesSlide")
            if notes is not None:
                _read_notes(package, notes, text)
    return text.result(len(ids))


# --- the entry --------------------------------------------------------------------------------


def read_office(kind: Kind, data: bytes, start: int = 1, window: int = WINDOW) -> Extracted:
    """The window from `start` of the text of an XLSX or PPTX, at most `window` characters,
    with the number of sheets or slides and the length of the whole text."""
    text = _Text(start, window)
    try:
        package = OfficePackage(data)
        if kind == "xlsx":
            return _Workbook(package, text).read()
        return _presentation(package, text)
    except (
        zipfile.BadZipFile,
        KeyError,
        ElementTree.ParseError,
        EOFError,
        zlib.error,
        ValueError,
        NotImplementedError,
        RuntimeError,
    ) as exc:
        raise Damaged from exc
