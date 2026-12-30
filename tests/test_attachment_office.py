"""The XLSX and PPTX readers of `attachment_office` on synthetic files (spec 035, technical
spec 2.4 to 2.7).

@spec: 035-spreadsheets-and-presentations
"""

import subprocess
import sys
import time
import warnings
import zipfile
from io import BytesIO

import attachment_files as files
import pytest
from attachment_files import cell, row, text_cell, worksheet

from tg_reader import attachment_child
from tg_reader import attachment_extract as ex
from tg_reader import attachment_office as office
from tg_reader.attachments import WINDOW

BUDGET_TEXT = "\n".join(
    [
        "[sheet: Q1]",
        "Row 1: A=Item | B=Cost",
        "Row 2: A=Rent | B=1200",
        "Row 3: A=Total | B=1200",
        "Row 4: C=2026-12-18",
        "Row 5: A=Notes",
        "[sheet: Q2] (hidden)",
    ]
)
DECK_TEXT = "\n".join(
    [
        "[slide 1]",
        "Plan",
        "First step",
        "Second step",
        "[slide 2] (hidden)",
        "[slide 3]",
        "End",
        "Row 1: A | B",
        "Notes: Remember the demo",
    ]
)


def read_xlsx(data: bytes, start: int = 1) -> ex.Extracted:
    return office.read_office("xlsx", data, start)


def read_pptx(data: bytes, start: int = 1) -> ex.Extracted:
    return office.read_office("pptx", data, start)


def one_sheet(*rows: str, **kwargs: object) -> bytes:
    return files.xlsx([("S", "", worksheet(*rows))], **kwargs)  # type: ignore[arg-type]


def lines(data: bytes) -> list[str]:
    return read_xlsx(data).text.split("\n")[1:]


def styled(value: str, fmt: int, *, date1904: bool = False, code: str | None = None) -> str:
    """The shown value of a number cell whose style has the format `fmt`."""
    data = one_sheet(
        row(1, cell("A1", value, s=1)),
        xfs=[0, fmt],
        formats={fmt: code} if code else None,
        date1904=date1904,
    )
    return lines(data)[0].removeprefix("Row 1: A=")


# --- XLSX ------------------------------------------------------------------------------------


def test_budget_is_the_137_characters_of_the_example() -> None:
    got = read_xlsx(files.budget_xlsx())
    assert got == ex.Extracted(BUDGET_TEXT, 2, 137)


def test_extract_routes_the_office_kinds() -> None:
    assert ex.extract("xlsx", files.budget_xlsx()).text == BUDGET_TEXT
    assert ex.extract("pptx", files.deck_pptx()).text == DECK_TEXT


@pytest.mark.parametrize("state", ["hidden", "veryHidden"])
def test_a_hidden_sheet_part_is_never_opened(state: str) -> None:
    """The part is not XML: opening it would make the file damaged."""
    data = files.xlsx(
        [("S", "", worksheet(row(1, text_cell("A1", "x")))), ("H", state, "not xml <")]
    )
    got = read_xlsx(data)
    assert got.text == "[sheet: S]\nRow 1: A=x\n[sheet: H] (hidden)"
    assert got.pages == 2


def test_cell_types_percent_error_boolean_and_numbers() -> None:
    data = one_sheet(
        row(
            1,
            cell("D1", "0.15", s=1),
            cell("E1", "#N/A", t="e"),
            cell("F1", "1", t="b"),
            cell("G1", "0", t="b"),
            cell("H1", "1.4999999999999999E-1"),
            cell("I1", "12345678901234567890"),
            cell("J1", "1.2E3"),
            cell("AA1", "2026-12-18T10:00:00", t="d"),
            cell("AB1", "done", t="str", f="A1"),
        ),
        xfs=[0, 10],
    )
    assert lines(data) == [
        "Row 1: D=0.15 | E=#N/A | F=TRUE | G=FALSE | H=0.15 | I=12345678901234567890 | J=1200"
        " | AA=2026-12-18T10:00:00 | AB=done"
    ]


def test_pipes_backslashes_line_breaks_and_tabs_cannot_make_new_cells_or_rows() -> None:
    data = one_sheet(row(1, text_cell("A1", "a|b\\c&#10;d&#9;e&#13;&#10;f")))
    assert lines(data) == ["Row 1: A=a\\|b\\\\c d e f"]


def test_empty_rows_and_cells_are_left_out_and_the_address_keeps_the_position() -> None:
    data = one_sheet(
        row(1, cell("A1"), text_cell("B1", "")),
        row(7, cell("A7", s=1), cell("D7", "4")),
        "<row><c/><c><v>5</v></c></row>",
        xfs=[0, 14],
    )
    assert lines(data) == ["Row 7: D=4", "Row 8: B=5"]


@pytest.mark.parametrize(
    ("fmt", "expected"),
    [
        (14, "2026-12-18"),
        (15, "2026-12-18"),
        (16, "2026-12-18"),
        (17, "2026-12-18"),
        (22, "2026-12-18 13:30:00"),
        (18, "13:30:00"),
        (19, "13:30:00"),
        (20, "13:30:00"),
        (21, "13:30:00"),
        (45, "13:30:00"),
        (47, "13:30:00"),
        (46, "elapsed"),
        (0, "46374.5625"),
        (10, "46374.5625"),
        (27, "46374.5625"),
    ],
)
def test_every_built_in_number_format(fmt: int, expected: str) -> None:
    if fmt == 46:
        hours = int(46374.5625 * 24)
        expected = f"{hours}:30:00"
    assert styled("46374.5625", fmt) == expected


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("yyyy-mm-dd", "2026-12-18"),
        ("d/m/yyyy;@", "2026-12-18"),
        ("mmmm", "2026-12-18"),
        ('[$-409]d\\ mmm\\ yyyy "at" h:mm', "2026-12-18 13:30:00"),
        ("h:mm AM/PM", "13:30:00"),
        ("[Red]hh:mm:ss", "13:30:00"),
        ("[mm]:ss", "elapsed"),
        ('#,##0 "days"', "46374.5625"),
        ("0.00\\h_d*s", "46374.5625"),
        ("General", "46374.5625"),
        ("#,##0;[Red]yyyy", "46374.5625"),
    ],
)
def test_custom_number_formats(code: str, expected: str) -> None:
    if code == "[mm]:ss":
        expected = f"{int(46374.5625 * 24)}:30:00"
    assert styled("46374.5625", 164, code=code) == expected


@pytest.mark.parametrize(
    ("serial", "expected"),
    [
        ("1", "1900-01-01"),
        ("59", "1900-02-28"),
        ("60", "1900-02-29"),
        ("61", "1900-03-01"),
        ("46374", "2026-12-18"),
        ("0", "0"),
        ("-1", "-1"),
        ("2958465", "9999-12-31"),
        ("2958466", "2958466"),
        ("1E300", "1e+300"),
    ],
)
def test_the_1900_date_system(serial: str, expected: str) -> None:
    assert styled(serial, 14) == expected


@pytest.mark.parametrize(("serial", "expected"), [("0", "1904-01-01"), ("44912", "2026-12-18")])
def test_the_1904_date_system(serial: str, expected: str) -> None:
    assert styled(serial, 14, date1904=True) == expected


def test_time_is_rounded_to_the_second() -> None:
    assert styled("46374.999999999", 22) == "2026-12-19 00:00:00"


def test_formula_without_a_value_and_shared_followers() -> None:
    data = one_sheet(
        row(
            1,
            cell("A1", f="SUM(B1:B2)"),
            '<c r="B1"><f t="shared" ref="B1:B2" si="0">A1*2</f></c>',
        ),
        row(2, '<c r="B2"><f t="shared" si="0"/></c>', '<c r="C2"><f t="shared" si="9"/></c>'),
        row(3, cell("A3", "7", f="3+4")),
    )
    assert lines(data) == [
        "Row 1: A==SUM(B1:B2) | B==A1*2",
        "Row 2: B==(shared formula of B1) | C==(shared formula)",
        "Row 3: A=7",
    ]


def test_shared_strings_runs_are_joined_and_phonetic_runs_skipped() -> None:
    data = one_sheet(
        row(1, cell("A1", "0", t="s")),
        shared=["<r><t>Ren</t></r><r><t>t</t></r><rPh><t>PHONETIC</t></rPh>"],
    )
    assert lines(data) == ["Row 1: A=Rent"]


@pytest.mark.parametrize(
    "data",
    [
        files.utf8_text("just a note"),
        files.package({"a.xml": "<a/>"}),
        one_sheet(row(1, cell("A1", "9", t="s")), shared=[]),
        files.xlsx([("S", "", "<not xml")]),
        files.package({"xl/workbook.xml": "<other/>"}),
        files.ole_other_file(),
    ],
    ids=["text", "no-workbook", "bad-string-index", "bad-sheet", "wrong-root", "old-xls"],
)
def test_damaged_spreadsheets(data: bytes) -> None:
    with pytest.raises(ex.Damaged):
        read_xlsx(data)


def test_external_target_and_missing_member() -> None:
    """An external target is ignored even when its address names a part of the package."""
    rels = (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Target="{}" Type="x/worksheet"{}/>'
        "</Relationships>"
    )
    for target, mode in (("worksheets/sheet1.xml", ' TargetMode="External"'), ("gone.xml", "")):
        data = files.xlsx(
            [("S", "", worksheet(row(1, text_cell("A1", "x"))))],
            extra={"xl/_rels/workbook.xml.rels": rels.format(target, mode)},
        )
        with pytest.raises(ex.Damaged):
            read_xlsx(data)


@pytest.mark.parametrize(
    ("target", "member"),
    [
        ("../../evil.xml", "../evil.xml"),
        ("/../evil.xml", "../evil.xml"),
        ("worksheets\\evil.xml", "xl/worksheets\\evil.xml"),
    ],
    ids=["relative", "absolute", "backslash"],
)
def test_a_target_that_leaves_the_package_is_ignored(target: str, member: str) -> None:
    """A target whose resolved name is `..` or starts with `../`, or holds a backslash, is
    ignored even when the ZIP has a member with that name; the sheet's relationship is then
    missing and the file is damaged."""
    rels = (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="rId1" Type="x/worksheet" Target="{target}"/>'
        "</Relationships>"
    )
    data = files.xlsx(
        [("S", "", worksheet(row(1, text_cell("A1", "x"))))],
        extra={
            "xl/_rels/workbook.xml.rels": rels,
            member: worksheet(row(1, text_cell("A1", "evil"))),
        },
    )
    with pytest.raises(ex.Damaged):
        read_xlsx(data)


def test_a_chart_sheet_shows_its_name_only() -> None:
    rels = (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Target="chartsheets/c.xml" Type="x/chartsheet"/>'
        '<Relationship Id="rId2" Target="worksheets/sheet2.xml" Type="x/worksheet"/>'
        "</Relationships>"
    )
    data = files.xlsx(
        [("Chart", "", ""), ("S", "", worksheet(row(1, text_cell("A1", "x"))))],
        extra={"xl/_rels/workbook.xml.rels": rels},
    )
    assert read_xlsx(data).text == "[sheet: Chart]\n[sheet: S]\nRow 1: A=x"


def test_locked_and_bomb_and_empty_spreadsheets() -> None:
    with pytest.raises(ex.PasswordProtected):
        read_xlsx(files.ole_password_file())
    bomb = files.bomb_xlsx()
    assert len(bomb) < 1024 * 1024
    started = time.monotonic()
    with pytest.raises(ex.TooBigOpened):
        read_xlsx(bomb)
    assert time.monotonic() - started < 30
    for data in (one_sheet(), files.xlsx([("H", "hidden", worksheet())])):
        with pytest.raises(ex.NoText):
            read_xlsx(data)
    with pytest.raises(ex.NoText):
        read_xlsx(one_sheet(row(1, text_cell("A1", "   "))))


def test_a_window_from_the_middle_has_the_right_total() -> None:
    data = one_sheet(*(row(n, text_cell(f"A{n}", "y" * 90)) for n in range(1, 501)))
    whole = "[sheet: S]" + "".join(f"\nRow {n}: A=" + "y" * 90 for n in range(1, 501))
    for start in (1, 15_001, 30_001, len(whole)):
        got = read_xlsx(data, start)
        assert got.total == len(whole)
        assert got.text == whole[start - 1 : start - 1 + WINDOW]
    past = read_xlsx(data, len(whole) + 1)
    assert (past.text, past.total) == ("", len(whole))


def test_one_shared_string_used_many_times_is_stopped_at_the_text_limit() -> None:
    data = one_sheet(
        row(1, *(cell("", "0", t="s") for _ in range(200))),
        shared=["<t>" + "z" * 1_000_000 + "</t>"],
    )
    started = time.monotonic()
    with pytest.raises(ex.TooBigOpened):
        read_xlsx(data)
    assert time.monotonic() - started < 10


# The child measures itself: on Linux `ru_maxrss` also counts the memory of the parent before
# the exec, and Windows has no `resource`. The job limit of Windows counts committed memory.
_PEAK = """
import ctypes, sys
from tg_reader import attachment_child, attachment_extract
attachment_child.set_limits()
got = attachment_extract.extract("xlsx", sys.stdin.buffer.read())

if sys.platform == "linux":
    with open("/proc/self/status") as status:
        peaks = [int(line.split()[1]) * 1024 for line in status if line.startswith("VmHWM:")]
elif sys.platform == "win32":
    from ctypes import wintypes

    class Counters(ctypes.Structure):  # PROCESS_MEMORY_COUNTERS
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
            (name, ctypes.c_size_t)
            for name in ("peak_set", "set", "a", "b", "c", "d", "commit", "peak_commit")
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    info = Counters(cb=ctypes.sizeof(Counters))
    if not kernel32.K32GetProcessMemoryInfo(
        kernel32.GetCurrentProcess(), ctypes.byref(info), info.cb
    ):
        raise OSError(ctypes.get_last_error())
    peaks = [info.peak_set, info.peak_commit]
else:
    import resource

    peaks = [resource.getrusage(resource.RUSAGE_SELF).ru_maxrss]  # bytes on macOS
print(got.total, *peaks)
"""


def test_peak_memory_of_the_child_with_large_shared_strings() -> None:
    """The worst case found: one shared string of 99 million characters that Python holds in
    4 bytes each (it has one emoji). Measured on macOS: about 570 MiB."""
    word = "\U0001f600" + "a" * (99 * 1024 * 1024)
    data = one_sheet(row(1, cell("A1", "0", t="s")), shared=[f"<t>{word}</t>"])
    done = subprocess.run(  # noqa: S603 - our own interpreter and our own script
        [sys.executable, "-I", "-B", "-c", _PEAK],
        input=data,
        capture_output=True,
        env=attachment_child._environment(),
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    total, *peaks = map(int, done.stdout.split())
    assert total == len("[sheet: S]\nRow 1: A=") + len(word)
    mib = [peak // (1024 * 1024) for peak in peaks]
    warnings.warn(f"peak memory of the reading child on {sys.platform}: {mib} MiB", stacklevel=1)
    assert peaks and max(mib) < 900


# --- PPTX ------------------------------------------------------------------------------------


def test_deck_is_the_108_characters_of_the_example() -> None:
    got = read_pptx(files.deck_pptx())
    assert got == ex.Extracted(DECK_TEXT, 3, 108)


def test_slide_order_comes_from_the_slide_list_and_groups_are_walked() -> None:
    data = files.pptx(
        {
            1: files.slide(files.shape("SECOND")),
            2: files.slide(
                files.group(files.shape("In group"), files.group(files.shape("Deeper"))),
                files.shape("After"),
            ),
        },
        order=[2, 1],
    )
    assert read_pptx(data).text == "[slide 1]\nIn group\nDeeper\nAfter\n[slide 2]\nSECOND"


def test_a_slide_without_a_title_placeholder_keeps_the_file_order() -> None:
    data = files.pptx({1: files.slide(files.shape("one", ph="body"), files.shape("two"))})
    assert read_pptx(data).text == "[slide 1]\none\ntwo"


def test_alternate_content_is_read_once() -> None:
    content = (
        f"<mc:AlternateContent><mc:Choice>{files.shape('chosen')}</mc:Choice>"
        f"<mc:Choice>{files.shape('second choice')}</mc:Choice>"
        f"<mc:Fallback>{files.shape('fallback')}</mc:Fallback></mc:AlternateContent>"
    )
    data = files.pptx({1: files.slide(content, files.shape("after"))})
    assert read_pptx(data).text == "[slide 1]\nchosen\nafter"


def test_breaks_fields_empty_paragraphs_and_table_merges() -> None:
    body = (
        "<p:sp><p:txBody><a:p><a:r><a:t>a</a:t></a:r><a:br/><a:fld><a:t>b</a:t></a:fld></a:p>"
        "<a:p/></p:txBody></p:sp>"
    )
    tc = "<a:tc{}><a:txBody><a:p><a:r><a:t>{}</a:t></a:r></a:p></a:txBody></a:tc>"
    para = "<a:p><a:r><a:t>{}</a:t></a:r></a:p>"
    pipe, backslash = para.format("x|y"), para.format("z\\")
    two = f"<a:tc><a:txBody>{pipe}{backslash}</a:txBody></a:tc>"
    table = (
        "<p:graphicFrame><a:graphic><a:tbl>"
        f"<a:tr>{tc.format(' gridSpan="2"', 'head')}{tc.format(' hMerge="1"', 'no')}</a:tr>"
        f"<a:tr>{two}{tc.format(' vMerge="1"', 'no')}</a:tr>"
        "</a:tbl></a:graphic></p:graphicFrame>"
    )
    data = files.pptx({1: files.slide(body, files.group(table), files.slide_table(["c"]))})
    assert read_pptx(data).text == "[slide 1]\na\nb\nRow 1: head\nRow 2: x\\|y z\\\\\nRow 1: c"


def test_notes_keep_the_body_only_and_further_paragraphs_go_on_lines() -> None:
    data = files.pptx(
        {1: files.slide(files.shape("t"))}, note_parts={1: files.notes("first", "second")}
    )
    assert read_pptx(data).text == "[slide 1]\nt\nNotes: first\nsecond"


@pytest.mark.parametrize("show", ["0", "false"])
def test_a_hidden_slide_and_its_notes_are_not_read(show: str) -> None:
    data = files.pptx(
        {1: files.slide(files.shape("shown")), 2: files.slide(files.shape("x"), show=show)},
        note_parts={2: "not xml <"},
    )
    assert read_pptx(data).text == "[slide 1]\nshown\n[slide 2] (hidden)"


def test_locked_fake_bomb_and_empty_presentations() -> None:
    with pytest.raises(ex.PasswordProtected):
        read_pptx(files.ole_password_file())
    for data in (files.utf8_text("a note"), files.budget_xlsx(), files.pptx({1: "<bad"})):
        with pytest.raises(ex.Damaged):
            read_pptx(data)
    bomb = files.bomb_pptx()
    assert len(bomb) < 1024 * 1024
    started = time.process_time()  # the work of this process, so a busy computer does not count
    with pytest.raises(ex.TooBigOpened):
        read_pptx(bomb)
    assert time.process_time() - started < 30
    for data in (
        files.pptx({1: files.slide()}),
        files.pptx({1: files.slide(files.shape("x"), show="0")}),
    ):
        with pytest.raises(ex.NoText):
            read_pptx(data)


@pytest.mark.parametrize("kind", ["xlsx", "pptx"])
def test_a_strict_open_xml_file_is_damaged(kind: str) -> None:
    """Other namespaces (technical spec 3, R2): "could not be read", not "no text"."""
    main = "spreadsheetml/2006/main" if kind == "xlsx" else "presentationml/2006/main"
    part = "xl/workbook.xml" if kind == "xlsx" else "ppt/presentation.xml"
    data = files.budget_xlsx() if kind == "xlsx" else files.deck_pptx()
    with zipfile.ZipFile(BytesIO(data)) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    old = f"http://schemas.openxmlformats.org/{main}".encode()
    parts[part] = parts[part].replace(old, b"http://purl.oclc.org/ooxml/main")
    with pytest.raises(ex.Damaged):
        office.read_office(kind, files.package(parts), 1)  # type: ignore[arg-type]


def test_a_slide_part_counts_once_against_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """A visible slide is opened once: its bytes are not counted again for the hidden check."""
    data = files.pptx({1: files.slide(files.shape("w" * 50_000))})
    with zipfile.ZipFile(BytesIO(data)) as archive:
        opened = sum(
            archive.getinfo(name).file_size
            for name in ("ppt/presentation.xml", "ppt/_rels/presentation.xml.rels")
        )
        opened += archive.getinfo("ppt/slides/slide1.xml").file_size
    monkeypatch.setattr(ex, "MAX_EXPANDED_BYTES", opened)
    assert read_pptx(data).text.endswith("w" * 100)
