"""Synthetic attachment files for the spec 023 tests (bytes built in memory, no disk).

Text files, hand-written PDFs, DOCX files made with `zipfile`, an OLE password file and the
"bomb" DOCX (under 1 MB packed, over 100 MB opened, built by streaming into memory).
"""
# ruff: noqa: S105, S106  (fake passwords for synthetic files)

import codecs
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


def ole_password_file() -> bytes:
    """What Word saves for a DOCX with a password: an OLE container with "EncryptedPackage"."""
    return bytes.fromhex("D0CF11E0A1B11AE1") + b"\x00" * 64 + "EncryptedPackage".encode("utf-16-le")


def ole_other_file() -> bytes:
    return bytes.fromhex("D0CF11E0A1B11AE1") + b"\x00" * 64 + "WordDocument".encode("utf-16-le")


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
