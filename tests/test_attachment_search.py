"""Spec 052, slice 2: the search mode of the reader process. Real subprocesses on synthetic
files; positions are compared with what `attachment_text` shows for the same file.
"""

import json
import sys

import pytest
from attachment_files import (
    all_blank_pdf,
    build_pdf,
    cell,
    docx,
    fake_pdf,
    notes,
    para,
    pptx,
    rc4_locked_pdf,
    row,
    shape,
    slide,
    text_cell,
    utf16_text,
    worksheet,
    xlsx,
)

from tg_reader import attachment_child, attachment_extract, attachments, text_match
from tg_reader.text_match import parse_words

PAD = "Nothing to see in this line. " * 40


async def search(kind: attachments.Kind, data: bytes, words: str) -> attachment_extract.Searched:
    return await attachment_child.search_in_child(kind, data, parse_words(words), 60)


async def shown_from(kind: attachments.Kind, data: bytes, start: int) -> str:
    """What `attachment_text` shows from `start`: the child window, or for plain text the
    parent's own cut of the whole text."""
    if kind == "text":
        whole = attachment_extract.extract(kind, data).text
        window = attachments.take_window(whole, start)
        assert window is not None
        return window.shown
    return (await attachment_child.run_in_child(kind, data, start, 60)).text


def long_pdf() -> bytes:
    pages = ["Nothing to see on this page."] * 34
    pages[32] = "The early termination right needs notice."
    return build_pdf(pages)


def long_docx() -> bytes:
    body = "".join(para(PAD) for _ in range(20))
    return docx(body + para("Early\u00a0termination\u200b \u202eneeds notice.") + para(PAD))


def long_xlsx() -> bytes:
    rows = [row(n, text_cell(f"A{n}", PAD[:200])) for n in range(1, 120)]
    rows.append(row(120, text_cell("A120", "Early\ntermination|notice\u200e"), cell("B120", "300")))
    return xlsx([("Costs", "", worksheet(*rows))])


def long_pptx() -> bytes:
    slides = [slide(shape(PAD))] * 20 + [slide(shape("Early termination needs notice."))]
    return pptx(dict(enumerate(slides, 1)))


def text_file() -> bytes:
    return (PAD * 20 + "\r\n\r\nearly\x00 termination\u2028needs notice\r\n" + PAD).encode()


FILES: list[tuple[attachments.Kind, bytes]] = [
    ("pdf", long_pdf()),
    ("docx", long_docx()),
    ("xlsx", long_xlsx()),
    ("pptx", long_pptx()),
    ("text", text_file()),
    ("text", utf16_text("😀" * 20_000 + " early termination needs notice")),
]


@pytest.mark.parametrize(
    ("kind", "data"), FILES, ids=[f"{i}-{k}" for i, (k, _) in enumerate(FILES)]
)
async def test_the_position_is_that_of_attachment_text(kind: attachments.Kind, data: bytes) -> None:
    got = await search(kind, data, "terminat notice")
    assert got.passages
    for passage in got.passages:
        assert (await shown_from(kind, data, passage.position)).startswith(passage.text)
    assert "termination" in got.passages[0].text.lower()
    if kind != "pdf":  # the text is long enough that the hit is past the first window start
        assert got.passages[0].position > 1
    assert got.total >= got.passages[0].position


async def test_a_word_after_character_15000_and_after_page_30_is_found() -> None:
    far = await search("docx", long_docx(), "termination")
    assert far.passages[0].position > 15_000
    data = long_pdf()
    pdf = await search("pdf", data, "termination")
    passage = pdf.passages[0]
    place = passage.position - 1 + passage.text.index("termination")
    whole = attachment_extract.extract("pdf", data).text
    assert whole[:place].rpartition("[page ")[2].startswith("33]")


async def test_no_hit_gives_no_passage_and_the_whole_length() -> None:
    data = long_pdf()
    got = await search("pdf", data, "termination penalty")
    whole = attachment_extract.extract("pdf", data).text
    assert got == attachment_extract.Searched((), len(whole), 34)


@pytest.mark.parametrize(
    ("kind", "data", "error"),
    [
        ("pdf", all_blank_pdf(), attachment_extract.NoText),
        ("pdf", rc4_locked_pdf(), attachment_extract.PasswordProtected),
        ("pdf", fake_pdf(), attachment_extract.Damaged),
        ("text", b"\xff\x00\xfe", attachment_extract.Damaged),
    ],
)
async def test_the_failures_of_a_file_are_the_same_exceptions(
    kind: attachments.Kind, data: bytes, error: type[Exception]
) -> None:
    with pytest.raises(error):
        await search(kind, data, "word")


async def test_only_the_start_of_a_very_long_text_is_searched() -> None:
    data = ("x " * (text_match.MAX_SEARCHED // 2) + "deposit").encode()
    got = await search("text", data, "deposit")
    assert got.passages == () and got.total == text_match.MAX_SEARCHED + 7


async def test_a_sheet_longer_than_one_window_is_searched_to_its_end() -> None:
    rows = [row(n, text_cell(f"A{n}", "y" * 1000)) for n in range(1, 2100)]
    rows.append(row(2100, text_cell("A2100", "deposit")))
    data = xlsx([("S", "", worksheet(*rows))])
    got = await search("xlsx", data, "deposit")
    assert got.total > text_match.MAX_SEARCHED and got.passages == ()
    near = await search("xlsx", xlsx([("S", "", worksheet(*rows[-200:]))]), "deposit")
    assert near.passages[0].position > attachments.WINDOW


async def test_the_answer_line_stays_under_its_limit() -> None:
    """The largest passages in the widest escape: three of them, all four-byte characters."""
    words = " ".join("𝔞" * 49 + chr(0x1D51E + i) for i in range(10))
    block = "😀" * 150 + " " + words + " " + "😀" * 150 + "\n"
    data = (block + ("z " * 500)) * 5
    answer = attachment_child._search_answer("text", data.encode(), parse_words(words))
    assert answer["ok"] and len(answer["passages"]) >= 1  # type: ignore[arg-type]
    assert len(json.dumps(answer)) < attachment_child.MAX_ANSWER // 10
    got = await search("text", data.encode(), words)
    assert got.passages


@pytest.mark.parametrize(
    "script",
    [
        "print('not json')",
        'print(\'{"ok": true, "total": 1, "pages": null, "passages": "x"}\')',
        'print(\'{"ok": true, "total": 1, "pages": null, "passages": [[1]]}\')',
        'print(\'{"ok": true, "total": 1, "pages": null, "passages": [["1", "a"]]}\')',
    ],
)
async def test_a_bad_end_is_damaged(monkeypatch: pytest.MonkeyPatch, script: str) -> None:
    monkeypatch.setattr(
        attachment_child, "_argv", lambda: [__import__("sys").executable, "-c", script]
    )
    with pytest.raises(attachment_extract.Damaged):
        await search("pdf", b"data", "word")


async def test_the_deadline_is_kept() -> None:
    with pytest.raises(TimeoutError):
        await attachment_child.search_in_child("pdf", long_pdf(), ("word",), 0.001)


@pytest.mark.parametrize(
    "header",
    [b"search pdf\n", b"search pdf notjson\n", b"search pdf []\n", b'search gif ["a"]\n'],
)
def test_a_bad_header_is_damaged(header: bytes) -> None:
    import subprocess

    done = subprocess.run(  # noqa: S603 - our own interpreter and our own module
        [sys.executable, "-I", "-B", "-m", "tg_reader.attachment_child"],
        input=header + b"data",
        capture_output=True,
        env=attachment_child._environment(),
        timeout=60,
    )
    assert json.loads(done.stdout) == {"ok": False, "why": "damaged"}


# --- the reader's own words are not the file's (review finding 1) ------------------------------


def deposit_files() -> list[tuple[attachments.Kind, bytes]]:
    sheet = worksheet(
        row(1, text_cell("A1", "Deposit is due on Monday.")),
        row(2, cell("A2", "", f="")),
    )
    return [
        ("pdf", build_pdf(["Deposit is due on Monday."] + ["Nothing here."] * 33)),
        ("xlsx", xlsx([("Costs", "", sheet), ("Old", "hidden", worksheet())])),
        (
            "pptx",
            pptx(
                {1: slide(shape("Deposit")), 2: slide(shape("x"), show="0")},
                note_parts={1: notes("Monday")},
            ),
        ),
    ]


@pytest.mark.parametrize(
    ("index", "query"),
    [
        (0, "page"),
        (0, "deposit 30"),
        (1, "sheet"),
        (1, "row"),
        (1, "hidden"),
        (1, "deposit A"),
        (2, "slide"),
        (2, "slide 1"),
        (2, "hidden"),
        (2, "notes"),
    ],
)
async def test_the_readers_marker_lines_are_not_searched(index: int, query: str) -> None:
    kind, data = deposit_files()[index]
    assert (await search(kind, data, query)).passages == ()


@pytest.mark.parametrize(
    ("index", "query"),
    [(0, "deposit monday"), (1, "costs deposit"), (1, "old"), (2, "deposit monday")],
)
async def test_the_files_own_text_and_sheet_names_are_searched(index: int, query: str) -> None:
    kind, data = deposit_files()[index]
    got = await search(kind, data, query)
    assert got.passages
    for passage in got.passages:
        assert (await shown_from(kind, data, passage.position)).startswith(passage.text)


async def test_marker_text_written_in_the_file_counts() -> None:
    got = await search("pdf", build_pdf(["Read [page 30] first."]), "page 30")
    assert got.passages


async def test_a_shared_formula_note_is_the_readers() -> None:
    cells = worksheet(
        row(1, cell("A1", "", f="SUM(B1)")),
        row(2, '<c r="A2"><f t="shared" si="0"/></c>', text_cell("B2", "x")),
    )
    data = xlsx([("S", "", cells)])
    assert "shared formula" in (await attachment_child.run_in_child("xlsx", data, 1, 60)).text
    assert (await search("xlsx", data, "shared")).passages == ()


async def test_a_bar_in_a_cell_is_found() -> None:
    data = xlsx([("S", "", worksheet(row(1, text_cell("A1", "a|b deposit"))))])
    assert (await search("xlsx", data, "a|b")).passages


def test_the_pdf_text_is_as_before_with_odd_page_text(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = ["one\x0c\r\ntwo\u2028\x01", "", "three\x0b", "\x00 [page 9] \u202e\n\n"]

    class Page:
        def __init__(self, text: str) -> None:
            self.text = text

        def extract_text(self) -> str:
            return self.text

    class Reader:
        is_encrypted = False

        def __init__(self, _: object) -> None:
            self.pages = [Page(text) for text in pages]

    monkeypatch.setattr(attachment_extract, "PdfReader", Reader)
    got = attachment_extract.read_pdf(b"")
    old = attachments.normalize_text(
        "\n".join(
            f"[page {n}]" + (f"\n{t.strip(chr(13) + chr(10))}" if t.strip("\r\n") else "")
            for n, t in enumerate(pages, 1)
        )
    )
    assert got.text == old
    assert [got.text[a:b] for a, b in got.marks] == [f"[page {n}]" for n in range(1, 5)]


# --- the parent checks the child's answer (finding 8) ------------------------------------------


@pytest.mark.parametrize(
    "fields",
    [
        {"total": -1, "passages": []},
        {"total": True, "passages": []},
        {"total": 200 * 1024 * 1024, "passages": []},
        {"total": 10, "pages": -1, "passages": []},
        {"total": 10, "passages": [[-5, "a"]]},
        {"total": 10, "passages": [[0, "a"]]},
        {"total": 10, "passages": [[True, "a"]]},
        {"total": 10, "passages": [[11, "a"]]},
        {"total": 10, "passages": [[10, "ab"]]},
        {"total": 10, "passages": [[1, ""]]},
        {"total": 1000, "passages": [[1, "a" * 351]]},
        {"total": 10, "passages": [[1, "a"]] * 4},
        {"total": 3_000_000, "passages": [[2_000_001, "a"]]},
    ],
)
async def test_an_answer_out_of_bounds_is_damaged(
    monkeypatch: pytest.MonkeyPatch, fields: dict[str, object]
) -> None:
    line = json.dumps({"ok": True, "pages": None, **fields})
    script = f"import sys; sys.stdin.buffer.read(); print({line!r})"
    monkeypatch.setattr(attachment_child, "_argv", lambda: [sys.executable, "-c", script])
    with pytest.raises(attachment_extract.Damaged):
        await search("pdf", b"data", "word")


async def test_passage_text_from_the_child_is_cleaned(monkeypatch: pytest.MonkeyPatch) -> None:
    line = json.dumps(
        {"ok": True, "total": 10, "pages": None, "passages": [[1, "a\u202eb\x1bc\ud800"]]}
    )
    script = f"import sys; sys.stdin.buffer.read(); print({line!r})"
    monkeypatch.setattr(attachment_child, "_argv", lambda: [sys.executable, "-c", script])
    got = await search("pdf", b"data", "word")
    assert got.passages == (text_match.Passage(1, "abc"),)
