"""The readers of `attachment_extract` on synthetic files (spec 023, technical spec 2.4)."""

import time
from functools import cache
from io import BytesIO

import attachment_files as files
import pytest
from pypdf import PdfReader
from pypdf.errors import DependencyError

from tg_reader import attachment_extract as ex
from tg_reader.attachments import MAX_EXPANDED_BYTES

PAGES_TEXT = "[page 1]\nPayment is due in 30 days.\n[page 2]\nSigned by both sides."


@cache
def _bomb() -> bytes:
    return files.bomb_docx()


def test_bomb_is_small_packed_and_big_opened() -> None:
    packed = _bomb()
    assert len(packed) < 1024 * 1024
    with pytest.raises(ex.TooBigOpened):
        ex.read_docx(packed)


def test_notes_txt_is_19_characters() -> None:
    result = ex.extract("text", files.utf8_text(files.NOTE_TEXT))
    assert result.text == "Buy milk\nCall Boris"
    assert len(result.text) == 19


def test_pdf_page_lines() -> None:
    result = ex.extract("pdf", files.contract_pdf())
    assert result.text == PAGES_TEXT
    assert result.pages == 2


def test_page_text_trimmed_counts_66() -> None:
    result = ex.read_pdf(files.contract_pdf())
    assert len(result.text) == 66


def test_page_text_has_no_edge_line_breaks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("pypdf.PageObject.extract_text", lambda self, *a, **k: "\n\nWords here\r\n")
    assert ex.read_pdf(files.contract_pdf()).text == "[page 1]\nWords here\n[page 2]\nWords here"


def test_blank_page_shows_its_page_line_alone() -> None:
    text = ex.read_pdf(files.blank_page_pdf()).text
    assert text == "[page 1]\nPayment is due in 30 days.\n[page 2]\n[page 3]\nSigned by both sides."


@pytest.mark.parametrize("data", [files.all_blank_pdf(), files.scan_pdf()])
def test_pdf_without_text_is_no_text(data: bytes) -> None:
    with pytest.raises(ex.NoText):
        ex.read_pdf(data)


def test_pdf_link_embedded_file_and_picture_are_not_read() -> None:
    result = ex.read_pdf(files.link_embedded_picture_pdf())
    assert result.text == "[page 1]\nHello"
    assert files.LINK_ADDRESS not in result.text
    assert files.EMBEDDED_SECRET not in result.text


def test_pdf_author_is_not_shown() -> None:
    data = files.author_pdf()
    assert PdfReader(BytesIO(data)).metadata is not None  # the author is really in the file
    assert files.AUTHOR not in ex.read_pdf(data).text
    assert ex.read_pdf(data).text == "[page 1]\nHello"


def test_only_extract_text_is_called(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("read something other than the page text")

    monkeypatch.setattr("pypdf.PdfReader.metadata", property(refuse))
    monkeypatch.setattr("pypdf.PdfReader.attachments", property(refuse))
    monkeypatch.setattr("pypdf.PageObject.images", property(refuse))
    monkeypatch.setattr("pypdf.PageObject.annotations", property(refuse), raising=False)
    assert ex.read_pdf(files.link_embedded_picture_pdf()).text == "[page 1]\nHello"


def test_locked_pdf_password_notice() -> None:
    with pytest.raises(ex.PasswordProtected):
        ex.read_pdf(files.rc4_locked_pdf())


def test_aes_locked_pdf_is_password() -> None:
    with pytest.raises(ex.PasswordProtected):
        ex.read_pdf(files.aes_locked_pdf())


def test_missing_crypto_package_is_password(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_crypto(self: object, password: str) -> int:
        raise DependencyError("cryptography is required")

    monkeypatch.setattr("pypdf.PdfReader.decrypt", no_crypto)
    with pytest.raises(ex.PasswordProtected):
        ex.read_pdf(files.aes_locked_pdf())


def test_owner_password_only_is_read() -> None:
    assert ex.read_pdf(files.owner_only_pdf()).text == PAGES_TEXT


def test_not_a_pdf_is_damaged() -> None:
    with pytest.raises(ex.Damaged):
        ex.extract("pdf", files.fake_pdf())


def test_pypdf_limit_is_too_big(monkeypatch: pytest.MonkeyPatch) -> None:
    from pypdf.errors import LimitReachedError

    def over(self: object, *args: object, **kwargs: object) -> str:
        raise LimitReachedError("too much")

    monkeypatch.setattr("pypdf.PageObject.extract_text", over)
    with pytest.raises(ex.TooBigOpened):
        ex.read_pdf(files.contract_pdf())


def test_pdf_text_limit_checked_after_each_page(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ex, "MAX_EXPANDED_BYTES", 30)
    with pytest.raises(ex.TooBigOpened):
        ex.read_pdf(files.contract_pdf())


def test_docx_paragraph_and_table_row() -> None:
    # The empty line is the paragraph that holds only the text box; "Outer" is the outer
    # cell of the table that holds the skipped nested table.
    text = ex.read_docx(files.report_docx()).text
    assert text == "Quarter results are good.\nNorth | 12\n\nOuter"


def test_docx_skips_header_and_nested_table() -> None:
    text = ex.read_docx(files.report_docx()).text
    for word in ("HEADER-WORDS", "FOOTER-WORDS", "FOOTNOTE-WORDS", "TEXTBOX-WORDS", "NESTED-WORDS"):
        assert word not in text
    assert files.AUTHOR not in text


def test_docx_cell_paragraphs_joined_by_space() -> None:
    cell = "<w:tc>" + files.para("one") + files.para("two") + "</w:tc>"
    body = "<w:tbl><w:tr>" + cell + "<w:tc>" + files.para("three") + "</w:tc></w:tr></w:tbl>"
    assert ex.read_docx(files.docx(body)).text == "one two | three"


def test_docx_tab_break_content_control_and_hyperlink() -> None:
    body = (
        "<w:p><w:r><w:t>a</w:t><w:tab/><w:t>b</w:t><w:br/><w:t>c</w:t><w:cr/><w:t>d</w:t></w:r></w:p>"
        "<w:sdt><w:sdtContent>" + files.para("in control") + "</w:sdtContent></w:sdt>"
        '<w:p><w:hyperlink r:id="rId9" xmlns:r="urn:r"><w:r><w:t>link words</w:t></w:r>'
        "</w:hyperlink></w:p>"
    )
    assert ex.read_docx(files.docx(body)).text == "a\tb\nc\nd\nin control\nlink words"


@pytest.mark.parametrize(
    ("body", "text"),
    [
        (
            "<w:p><w:r><w:t>30</w:t><w:noBreakHyphen/><w:t>45 days, tel. 555</w:t>"
            "<w:noBreakHyphen/><w:t>0100</w:t></w:r></w:p>",
            "30-45 days, tel. 555-0100",
        ),
        (
            "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>555</w:t><w:noBreakHyphen/><w:t>0100</w:t>"
            "</w:r></w:p></w:tc></w:tr></w:tbl>",
            "555-0100",
        ),
    ],
)
def test_docx_non_breaking_hyphen_is_a_hyphen(body: str, text: str) -> None:
    assert ex.read_docx(files.docx(body)).text == text


def _control(text: str) -> str:
    return f"<w:sdt><w:sdtContent>{files.para(text)}</w:sdtContent></w:sdt>"


def test_docx_content_control_inside_a_table_cell_is_read() -> None:
    one = f"<w:tbl><w:tr><w:tc>{files.para('Total')}</w:tc><w:tc>{_control('1,250 EUR')}</w:tc>"
    two = f"<w:tr><w:tc>{_control('Tax')}</w:tc><w:tc>{_control('250 EUR')}</w:tc></w:tr></w:tbl>"
    body = one + "</w:tr>" + two
    assert ex.read_docx(files.docx(body)).text == "Total | 1,250 EUR\nTax | 250 EUR"


def test_docx_moved_text_is_read_only_at_its_new_place() -> None:
    """The shape Word writes for a tracked move: range marks, the mark of a moved paragraph in
    its properties, and the wrapper around the runs."""
    by = 'w:id="1" w:author="A" w:date="2026-01-01T00:00:00Z"'
    old = (
        f'<w:moveFromRangeStart {by} w:name="move1"/>'
        f"<w:p><w:pPr><w:rPr><w:moveFrom {by}/></w:rPr></w:pPr><w:moveFrom {by}>"
        "<w:r><w:t>Clause A.</w:t><w:tab/><w:br/><w:cr/><w:noBreakHyphen/></w:r>"
        '</w:moveFrom></w:p><w:moveFromRangeEnd w:id="1"/>'
    )
    new = (
        f'<w:moveToRangeStart {by} w:name="move1"/>'
        f"<w:p><w:pPr><w:rPr><w:moveTo {by}/></w:rPr></w:pPr><w:moveTo {by}>"
        '<w:r><w:t>Clause A.</w:t></w:r></w:moveTo></w:p><w:moveToRangeEnd w:id="1"/>'
    )
    body = files.para("Intro.") + old + files.para("Clause B.") + new + files.para("End.")
    text = ex.read_docx(files.docx(body)).text
    assert text == "Intro.\n\nClause B.\nClause A.\nEnd."


def test_docx_without_text_is_no_text() -> None:
    with pytest.raises(ex.NoText):
        ex.read_docx(files.docx("<w:p/>"))


def test_docx_dtd_is_damaged() -> None:
    with pytest.raises(ex.Damaged):
        ex.read_docx(files.dtd_docx())


def test_docx_password_file_is_password() -> None:
    with pytest.raises(ex.PasswordProtected):
        ex.read_docx(files.ole_password_file())


def test_other_ole_file_is_damaged() -> None:
    with pytest.raises(ex.Damaged):
        ex.read_docx(files.ole_other_file())


@pytest.mark.parametrize("data", [b"not a zip", b""])
def test_docx_not_a_zip_is_damaged(data: bytes) -> None:
    with pytest.raises(ex.Damaged):
        ex.read_docx(data)


def test_docx_without_document_member_is_damaged() -> None:
    import zipfile

    out = BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("other.xml", "<a/>")
    with pytest.raises(ex.Damaged):
        ex.read_docx(out.getvalue())


def test_docx_bomb_refused_within_time_extract() -> None:
    """The extract-level row p (the acceptance one with the child comes in task 2.2)."""
    data = _bomb()
    started = time.monotonic()
    with pytest.raises(ex.TooBigOpened):
        ex.read_docx(data)
    assert time.monotonic() - started < 10
    assert MAX_EXPANDED_BYTES > 0


def test_docx_stream_cap_stops_a_stream_with_a_small_declared_size() -> None:
    capped = ex._CappedXml(BytesIO(b"a" * (MAX_EXPANDED_BYTES + 10)))  # noqa: SLF001
    with pytest.raises(ex.TooBigOpened):
        while capped.read(1 << 20):
            pass


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-16-be", "utf-32"])
def test_docx_dtd_in_a_wide_encoding_is_damaged(encoding: str) -> None:
    """The byte search for a DTD cannot see a UTF-16 or UTF-32 part, so it is refused."""
    with pytest.raises(ex.Damaged):
        ex.read_docx(files.entity_docx(encoding))


def test_docx_utf8_with_non_ascii_text_reads_as_before() -> None:
    assert ex.read_docx(files.docx(files.para("Zoë — 1 €"))).text == "Zoë — 1 €"


# --- spec 035, slice 2: the shared guard of XLSX and PPTX ------------------------------------


def _read_part(package: ex.OfficePackage, name: str) -> int:
    with package.part(name) as stream:
        total = 0
        while chunk := stream.read(1 << 20):
            total += len(chunk)
    return total


def test_two_parts_that_pass_alone_fail_together(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ex, "MAX_EXPANDED_BYTES", 1000)
    data = files.package({"a.xml": b"a" * 600, "b.xml": b"b" * 600})
    assert _read_part(ex.OfficePackage(data), "a.xml") == 600
    assert _read_part(ex.OfficePackage(data), "b.xml") == 600
    package = ex.OfficePackage(data)
    _read_part(package, "a.xml")
    with pytest.raises(ex.TooBigOpened):
        _read_part(package, "b.xml")


def test_a_part_read_twice_counts_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ex, "MAX_EXPANDED_BYTES", 1000)
    package = ex.OfficePackage(files.package({"a.xml": b"a" * 600}))
    _read_part(package, "a.xml")
    with pytest.raises(ex.TooBigOpened):
        _read_part(package, "a.xml")


def test_more_than_10_000_members_is_too_big() -> None:
    assert ex.MAX_MEMBERS == 10_000
    ex.OfficePackage(files.package({f"m{i}": b"" for i in range(10_000)}))
    with pytest.raises(ex.TooBigOpened):
        ex.OfficePackage(files.package({f"m{i}": b"" for i in range(10_001)}))


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_a_dtd_in_a_part_is_damaged_in_utf8_and_utf16(encoding: str) -> None:
    xml = '<!DOCTYPE a [<!ENTITY x "boom">]><a>&x;</a>'.encode(encoding)
    package = ex.OfficePackage(files.package({"a.xml": xml}))
    with pytest.raises(ex.Damaged):
        _read_part(package, "a.xml")


def test_two_parts_with_the_same_name_are_damaged() -> None:
    """Open XML part names are equal whatever their case; a ZIP with two of them is damaged
    (the last one must not win)."""
    import zipfile

    for names in (("a.xml", "a.xml"), ("a.xml", "A.XML")):
        out = BytesIO()
        with zipfile.ZipFile(out, "w") as archive:
            for name in names:
                archive.writestr(name, b"<a/>")
        with pytest.raises(ex.Damaged):
            ex.OfficePackage(out.getvalue())


def test_ole_with_an_encrypted_package_is_password_and_any_other_ole_is_damaged() -> None:
    with pytest.raises(ex.PasswordProtected):
        ex.OfficePackage(files.ole_password_file())
    with pytest.raises(ex.Damaged):
        ex.OfficePackage(files.ole_other_file())
