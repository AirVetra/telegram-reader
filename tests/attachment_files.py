"""Synthetic attachment files for the spec 023 tests (bytes built in memory, no disk).

Text files, hand-written PDFs, DOCX files made with `zipfile`, an OLE password file and the
"bomb" DOCX (under 1 MB packed, over 100 MB opened, built by streaming into memory).
"""
# ruff: noqa: S105, S106  (fake passwords for synthetic files)

import codecs
import functools
import zipfile
from io import BytesIO

from pypdf import PdfReader, PdfWriter

from tg_reader.attachments import MAX_EXPANDED_BYTES

# The example text of functional 2.1, message 71: "Buy milk", a line break, "Call Boris".
NOTE_TEXT = "Buy milk\nCall Boris"


def utf8_text(text: str) -> bytes:
    return text.encode("utf-8")


def utf8_bom_text(text: str) -> bytes:
    """UTF-8 with a byte order mark (what some Windows editors write)."""
    return codecs.BOM_UTF8 + text.encode("utf-8")


def utf16_text(text: str) -> bytes:
    """UTF-16 little endian with its byte order mark."""
    return codecs.BOM_UTF16_LE + text.encode("utf-16-le")


def utf16_be_text(text: str) -> bytes:
    """UTF-16 big endian with its byte order mark."""
    return codecs.BOM_UTF16_BE + text.encode("utf-16-be")


def latin1_text(text: str) -> bytes:
    """Latin-1: not a supported encoding, so a reader must report the file as unreadable."""
    return text.encode("latin-1")


def padded(size: int, fill: bytes = b"a") -> bytes:
    """`size` bytes of one letter, for the size limits."""
    return fill * size


# --- PDF -----------------------------------------------------------------------------------

CONTRACT_PAGES = ["Payment is due in 30 days.", "Signed by both sides."]
LINK_ADDRESS = "https://link.test/secret-address"
EMBEDDED_SECRET = "EMBEDDED-FILE-SECRET"
AUTHOR = "Boris Test"


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build_pdf(
    pages: list[str | None],
    *,
    link: bool = False,
    embedded: bool = False,
    picture_on_all: bool = False,
    author: str | None = None,
) -> bytes:
    """A minimal PDF written by hand. A page is its text, or `None` for a picture-only page
    (a scan). `None` with `picture_on_all` False and "" gives a blank page. `link` adds a
    clickable link and `embedded` an embedded file; `author` sets the document property."""
    objects: dict[int, bytes] = {}
    page_ids = [5 + 3 * i for i in range(len(pages))]
    extra_catalog = b""
    if embedded:
        objects[3] = b"<< /Type /Filespec /F (attached.txt) /EF << /F 4 0 R >> >>"
        objects[4] = b"<< /Type /EmbeddedFile /Length %d >>\nstream\n%s\nendstream" % (
            len(EMBEDDED_SECRET),
            EMBEDDED_SECRET.encode(),
        )
        extra_catalog = b" /Names << /EmbeddedFiles << /Names [(attached.txt) 3 0 R] >> >>"
    kids = " ".join(f"{i} 0 R" for i in page_ids)
    objects[1] = b"<< /Type /Catalog /Pages 2 0 R%s >>" % extra_catalog
    objects[2] = f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode()
    for index, text in enumerate(pages):
        page_id = page_ids[index]
        scan = text is None
        stream = b""
        if text:
            # The empty line after the text makes pypdf end the page text with a line break,
            # as many real files do.
            stream += b"BT /F1 12 Tf 72 700 Td (%s) Tj 0 -14 Td () Tj ET\n" % _escape(text).encode(
                "latin-1"
            )
        if scan or picture_on_all:
            stream += b"q 100 0 0 100 72 500 cm /Im1 Do Q\n"
        annots = b""
        if link and index == 0:
            annots = (
                b" /Annots [<< /Type /Annot /Subtype /Link /Rect [72 690 200 710] "
                b"/A << /S /URI /URI (%s) >> >>]" % LINK_ADDRESS.encode()
            )
        objects[page_id] = (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents %d 0 R "
            b"/Resources << /Font << /F1 << /Type /Font /Subtype /Font /BaseFont /Helvetica >> >> "
            b"/XObject << /Im1 %d 0 R >> >>%s >>" % (page_id + 1, page_id + 2, annots)
        )
        objects[page_id + 1] = b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream)
        objects[page_id + 2] = (
            b"<< /Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray "
            b"/BitsPerComponent 8 /Length 1 >>\nstream\n\x80\nendstream"
        )
    trailer_extra = b""
    if author is not None:
        info_id = max(objects) + 1
        objects[info_id] = b"<< /Author (%s) >>" % author.encode()
        trailer_extra = b" /Info %d 0 R" % info_id
    out = BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets: dict[int, int] = {}
    for number in sorted(objects):
        offsets[number] = out.tell()
        out.write(b"%d 0 obj\n%s\nendobj\n" % (number, objects[number]))
    size = max(objects) + 1
    xref_at = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % size)
    for number in range(1, size):
        if number in offsets:
            out.write(b"%010d 00000 n \n" % offsets[number])
        else:
            out.write(b"0000000000 65535 f \n")
    out.write(b"trailer\n<< /Size %d /Root 1 0 R%s >>\n" % (size, trailer_extra))
    out.write(b"startxref\n%d\n%%%%EOF\n" % xref_at)
    return out.getvalue()


def contract_pdf() -> bytes:
    """ "contract.pdf": page 1 "Payment is due in 30 days.", page 2 "Signed by both sides."."""
    return build_pdf(list(CONTRACT_PAGES))


def blank_page_pdf() -> bytes:
    return build_pdf([CONTRACT_PAGES[0], "", CONTRACT_PAGES[1]])


def all_blank_pdf() -> bytes:
    return build_pdf(["", ""])


def scan_pdf() -> bytes:
    """Pages that hold a picture only."""
    return build_pdf([None, None])


def link_embedded_picture_pdf() -> bytes:
    return build_pdf(["Hello"], link=True, embedded=True, picture_on_all=True)


def author_pdf() -> bytes:
    """Author "Boris Test" in the properties, "Hello" on the page."""
    return build_pdf(["Hello"], author=AUTHOR)


def _encrypted(**kwargs: str) -> bytes:
    writer = PdfWriter(clone_from=PdfReader(BytesIO(contract_pdf())))
    writer.encrypt(**kwargs)
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def rc4_locked_pdf() -> bytes:
    """RC4, a user password: cannot be opened with an empty password."""
    return _encrypted(user_password="secret", owner_password="owner", algorithm="RC4-128")


def aes_locked_pdf() -> bytes:
    """AES-256, a user password."""
    return _encrypted(user_password="secret", owner_password="owner", algorithm="AES-256")


def owner_only_pdf() -> bytes:
    """Only an owner password: opens with the empty user password."""
    return _encrypted(user_password="", owner_password="owner", algorithm="RC4-128")


def fake_pdf() -> bytes:
    """ "fake.pdf": a plain note."""
    return utf8_text("This is only a note.")


# --- DOCX ----------------------------------------------------------------------------------

_NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def para(text: str) -> str:
    return f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"


def table(*rows: list[str]) -> str:
    body = "".join(
        "<w:tr>" + "".join(f"<w:tc>{para(cell)}</w:tc>" for cell in row) + "</w:tr>" for row in rows
    )
    return f"<w:tbl>{body}</w:tbl>"


def docx(body: str, *, doctype: str = "", parts: dict[str, str] | None = None) -> bytes:
    """A DOCX with `body` inside `w:body`; `parts` adds other members (headers and the like)."""
    xml = (
        f'<?xml version="1.0" encoding="UTF-8"?>{doctype}'
        f"<w:document {_NS}><w:body>{body}</w:body></w:document>"
    )
    out = BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", xml)
        for name, content in (parts or {}).items():
            archive.writestr(name, content)
    return out.getvalue()


def report_docx() -> bytes:
    """ "Quarter results are good." and a table row "North" | "12", plus parts to skip."""
    textbox = (
        "<w:p><w:r><w:pict><w:txbxContent>" + para("TEXTBOX-WORDS") + "</w:txbxContent>"
        "</w:pict></w:r></w:p>"
    )
    nested = (
        "<w:tbl><w:tr><w:tc>" + para("Outer") + table(["NESTED-WORDS"]) + "</w:tc></w:tr></w:tbl>"
    )
    body = para("Quarter results are good.") + table(["North", "12"]) + textbox + nested
    return docx(
        body,
        parts={
            "word/header1.xml": f"<w:hdr {_NS}>{para('HEADER-WORDS')}</w:hdr>",
            "word/footer1.xml": f"<w:ftr {_NS}>{para('FOOTER-WORDS')}</w:ftr>",
            "word/footnotes.xml": f"<w:footnotes {_NS}>{para('FOOTNOTE-WORDS')}</w:footnotes>",
            "docProps/core.xml": f"<cp>{AUTHOR}</cp>",
        },
    )


def simple_report_docx() -> bytes:
    """Only the functional 2.1 content of message 72: one paragraph and one table row."""
    return docx(para("Quarter results are good.") + table(["North", "12"]))


def dtd_docx() -> bytes:
    return docx(para("Hello"), doctype='<!DOCTYPE w:document [<!ENTITY x "boom">]>')


def entity_docx(encoding: str) -> bytes:
    """A DOCX whose `word/document.xml` has a DTD with an entity, written in `encoding`."""
    name = "UTF-32" if encoding.startswith("utf-32") else "UTF-16"
    xml = (
        f'<?xml version="1.0" encoding="{name}"?>'
        '<!DOCTYPE w:document [<!ENTITY x "boom">]>'
        f"<w:document {_NS}><w:body>{para('&x;')}</w:body></w:document>"
    )
    data = xml.encode(encoding)
    if encoding in ("utf-16-le", "utf-16-be"):  # these two write no byte order mark
        data = (codecs.BOM_UTF16_LE if encoding.endswith("le") else codecs.BOM_UTF16_BE) + data
    out = BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", data)
    return out.getvalue()


def ole_password_file() -> bytes:
    """What Word saves for a DOCX with a password: an OLE container with "EncryptedPackage"."""
    return bytes.fromhex("D0CF11E0A1B11AE1") + b"\x00" * 64 + "EncryptedPackage".encode("utf-16-le")


def ole_other_file() -> bytes:
    return bytes.fromhex("D0CF11E0A1B11AE1") + b"\x00" * 64 + "WordDocument".encode("utf-16-le")


@functools.cache
def bomb_docx() -> bytes:
    """Under 1 MB packed, over `MAX_EXPANDED_BYTES` opened: `word/document.xml` is one text
    run of letters, streamed into the archive in 1 MB pieces."""
    out = BytesIO()
    piece = b"a" * (1024 * 1024)
    with (
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive,
        archive.open("word/document.xml", "w", force_zip64=True) as member,
    ):
        member.write(f"<w:document {_NS}><w:body><w:p><w:r><w:t>".encode())
        for _ in range(MAX_EXPANDED_BYTES // len(piece) + 1):
            member.write(piece)
        member.write(b"</w:t></w:r></w:p></w:body></w:document>")
    return out.getvalue()


# --- XLSX and PPTX (spec 035) -----------------------------------------------------------------


def package(parts: dict[str, bytes | str]) -> bytes:
    """A ZIP of the given parts."""
    out = BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in parts.items():
            archive.writestr(name, content)
    return out.getvalue()


_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"


def _rels(*items: tuple[str, str, str]) -> str:
    """A relationships part from (id, type ending, target)."""
    return (
        f'<Relationships xmlns="{_PKG}">'
        + "".join(
            f'<Relationship Id="{rid}" Type="{_REL}/{kind}" Target="{target}"/>'
            for rid, kind, target in items
        )
        + "</Relationships>"
    )


def cell(ref: str, value: str = "", *, t: str = "", s: int = 0, f: str | None = None) -> str:
    """One `c` element; `value` goes into `v` (into `is` for `t="inlineStr"`)."""
    attrs = f' r="{ref}"' if ref else ""
    attrs += f' t="{t}"' if t else ""
    attrs += f' s="{s}"' if s else ""
    inner = "" if f is None else f"<f>{f}</f>"
    if t == "inlineStr":
        inner += f"<is><t>{value}</t></is>"
    elif value:
        inner += f"<v>{value}</v>"
    return f"<c{attrs}>{inner}</c>"


def text_cell(ref: str, text: str) -> str:
    return cell(ref, text, t="inlineStr")


def row(number: int, *cells: str) -> str:
    return f'<row r="{number}">{"".join(cells)}</row>'


def worksheet(*rows: str, extra: str = "") -> str:
    return f'<worksheet xmlns="{_MAIN}"><sheetData>{"".join(rows)}</sheetData>{extra}</worksheet>'


def xlsx(
    sheets: list[tuple[str, str, str]],
    *,
    shared: list[str] | None = None,
    formats: dict[int, str] | None = None,
    xfs: list[int] | None = None,
    date1904: bool = False,
    extra: dict[str, str | bytes] | None = None,
) -> bytes:
    """A workbook of `sheets`, each (name, state or "", worksheet XML). `shared` is a list of
    `si` bodies; `formats` the custom number formats; `xfs` the `numFmtId` of each style."""
    listed = "".join(
        f'<sheet name="{name}" sheetId="{i}" r:id="rId{i}"'
        + (f' state="{state}"' if state else "")
        + "/>"
        for i, (name, state, _) in enumerate(sheets, start=1)
    )
    pr = '<workbookPr date1904="1"/>' if date1904 else ""
    rels = [(f"rId{i}", "worksheet", f"worksheets/sheet{i}.xml") for i in range(1, len(sheets) + 1)]
    parts: dict[str, str | bytes] = {
        "xl/workbook.xml": f'<workbook xmlns="{_MAIN}" xmlns:r="{_REL}">{pr}'
        f"<sheets>{listed}</sheets></workbook>",
    }
    for i, (_, _, xml) in enumerate(sheets, start=1):
        parts[f"xl/worksheets/sheet{i}.xml"] = xml
    if shared is not None:
        rels.append(("rIdS", "sharedStrings", "sharedStrings.xml"))
        items = "".join(f"<si>{body}</si>" for body in shared)
        parts["xl/sharedStrings.xml"] = f'<sst xmlns="{_MAIN}">{items}</sst>'
    if xfs is not None:
        rels.append(("rIdT", "styles", "/xl/styles.xml"))
        codes = "".join(
            f'<numFmt numFmtId="{i}" formatCode="{code.replace(chr(34), "&quot;")}"/>'
            for i, code in (formats or {}).items()
        )
        styles = "".join(f'<xf numFmtId="{i}"/>' for i in xfs)
        parts["xl/styles.xml"] = (
            f'<styleSheet xmlns="{_MAIN}"><numFmts>{codes}</numFmts>'
            f'<cellStyleXfs><xf numFmtId="14"/></cellStyleXfs><cellXfs>{styles}</cellXfs>'
            "</styleSheet>"
        )
    parts["xl/_rels/workbook.xml.rels"] = _rels(*rels)
    parts.update(extra or {})
    return package(parts)


def budget_xlsx() -> bytes:
    """The file of message 101 (functional 1): sheet "Q1" and the hidden sheet "Q2"."""
    q1 = worksheet(
        row(1, cell("A1", "0", t="s"), cell("B1", "1", t="s")),
        row(2, cell("A2", "2", t="s"), cell("B2", "1200")),
        row(3, cell("A3", "3", t="s"), cell("B3", "1200", f="SUM(B2:B2)")),
        row(4, cell("C4", "46374", s=1)),
        row(5, cell("A5", "4", t="s"), cell("B5")),
        extra='<mergeCells count="1"><mergeCell ref="A5:B5"/></mergeCells>',
    )
    return xlsx(
        [("Q1", "", q1), ("Q2", "hidden", worksheet(row(1, text_cell("A1", "HIDDEN-WORDS"))))],
        shared=[f"<t>{w}</t>" for w in ("Item", "Cost", "Rent", "Total", "Notes")],
        xfs=[0, 14],
    )


def shape(*paragraphs: str, ph: str = "") -> str:
    """A `p:sp` with the paragraphs; `ph` is the placeholder type."""
    props = f'<p:nvPr><p:ph type="{ph}"/></p:nvPr>' if ph else "<p:nvPr/>"
    body = "".join(f"<a:p><a:r><a:t>{p}</a:t></a:r></a:p>" for p in paragraphs)
    return f"<p:sp><p:nvSpPr>{props}</p:nvSpPr><p:txBody>{body}</p:txBody></p:sp>"


def slide_table(*rows: list[str]) -> str:
    body = "".join(
        "<a:tr>"
        + "".join(
            f"<a:tc><a:txBody><a:p><a:r><a:t>{c}</a:t></a:r></a:p></a:txBody></a:tc>" for c in r
        )
        + "</a:tr>"
        for r in rows
    )
    return f"<p:graphicFrame><a:graphic><a:tbl>{body}</a:tbl></a:graphic></p:graphicFrame>"


def group(*shapes: str) -> str:
    return f"<p:grpSp>{''.join(shapes)}</p:grpSp>"


def slide(*shapes: str, show: str = "", root: str = "sld") -> str:
    attr = f' show="{show}"' if show else ""
    return (
        f'<p:{root} xmlns:p="{_P}" xmlns:a="{_A}" xmlns:mc="{_MC}"{attr}>'
        f"<p:cSld><p:spTree>{''.join(shapes)}</p:spTree></p:cSld></p:{root}>"
    )


def notes(*paragraphs: str) -> str:
    return slide(shape("7", ph="sldNum"), shape(*paragraphs, ph="body"), root="notes")


def pptx(
    slides: dict[int, str],
    *,
    order: list[int] | None = None,
    note_parts: dict[int, str] | None = None,
    extra: dict[str, str | bytes] | None = None,
) -> bytes:
    """A presentation: `slides` by file number, shown in `order` (default: by number);
    `note_parts` gives the notes of a slide file number."""
    ids = order or sorted(slides)
    listed = "".join(f'<p:sldId id="{256 + i}" r:id="rId{n}"/>' for i, n in enumerate(ids))
    parts: dict[str, str | bytes] = {
        "ppt/presentation.xml": f'<p:presentation xmlns:p="{_P}" xmlns:r="{_REL}">'
        f"<p:sldIdLst>{listed}</p:sldIdLst></p:presentation>",
        "ppt/_rels/presentation.xml.rels": _rels(
            *((f"rId{n}", "slide", f"slides/slide{n}.xml") for n in slides)
        ),
    }
    for n, xml in slides.items():
        parts[f"ppt/slides/slide{n}.xml"] = xml
    for n, xml in (note_parts or {}).items():
        parts[f"ppt/notesSlides/notesSlide{n}.xml"] = xml
        parts[f"ppt/slides/_rels/slide{n}.xml.rels"] = _rels(
            ("rId1", "notesSlide", f"../notesSlides/notesSlide{n}.xml")
        )
    parts.update(extra or {})
    return package(parts)


def deck_pptx() -> bytes:
    """The file of message 102 (functional 1): three slides, the second hidden."""
    return pptx(
        {
            1: slide(shape("First step", "Second step"), shape("Plan", ph="title")),
            2: slide(shape("HIDDEN-WORDS"), show="0"),
            3: slide(shape("End", ph="ctrTitle"), slide_table(["A", "B"])),
        },
        note_parts={3: notes("Remember the demo")},
    )


@functools.cache
def bomb_xlsx() -> bytes:
    """Under 1 MB packed; the shared strings and the sheet hold over 100 MB together."""
    return _bomb_office(
        xlsx([("S", "", "")], shared=[]),
        {
            "xl/sharedStrings.xml": (f'<sst xmlns="{_MAIN}"><si><t>', "</t></si></sst>"),
            "xl/worksheets/sheet1.xml": (
                f'<worksheet xmlns="{_MAIN}"><sheetData><row><c t="str"><v>',
                "</v></c></row></sheetData></worksheet>",
            ),
        },
    )


@functools.cache
def bomb_pptx() -> bytes:
    """Under 1 MB packed; two slides hold over 100 MB together."""
    head = f'<p:sld xmlns:p="{_P}" xmlns:a="{_A}"><p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>'
    tail = "</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>"
    return _bomb_office(
        pptx({1: "", 2: ""}),
        {"ppt/slides/slide1.xml": (head, tail), "ppt/slides/slide2.xml": (head, tail)},
    )


def _bomb_office(base: bytes, big: dict[str, tuple[str, str]]) -> bytes:
    """`base` with the parts of `big` replaced, each holding its share of just over the limit."""
    piece = b"a" * (1024 * 1024)
    out = BytesIO()
    with (
        zipfile.ZipFile(BytesIO(base)) as source,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive,
    ):
        for name in source.namelist():
            if name not in big:
                archive.writestr(name, source.read(name))
        for name, (head, tail) in big.items():
            with archive.open(name, "w") as member:
                member.write(head.encode())
                for _ in range(MAX_EXPANDED_BYTES // len(piece) // len(big) + 1):
                    member.write(piece)
                member.write(tail.encode())
    return out.getvalue()
