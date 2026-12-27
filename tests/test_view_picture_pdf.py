"""Spec 066, stage 1: `view_picture` with the pages of a PDF, and the pages with no text in
`attachment_text`, through the real server over a fake Telegram. Synthetic only.

@spec: 066-text-on-scans-and-pictures
"""

import dataclasses
import sys
from pathlib import Path

import pytest
from attachment_files import build_pdf, fake_pdf, rc4_locked_pdf, scan_pdf
from attachment_scene import ANNA_SCENE, add_scene, local
from call_log_world import scene
from fakes import FakeFile, FakeTelegram
from mcp import Client
from mcp.types import TextContent
from pdf_page_files import marked_pdf, noisy_pdf, squares_in
from picture_scene import PHOTO, PROTECTED, TIMER, add_pictures
from test_excluded_topic_by_number import FORUM, HIDDEN
from test_excluded_topic_by_number import world as forum
from test_view_picture import fetches, plain_server, raw, view

from tg_reader import attachments, errors, formatting
from tg_reader.errors import FloodWait, TgError
from tg_reader.telegram.models import AttachmentFacts, MessageInfo

ANNA = ANNA_SCENE.chat_id
PDF, SCAN, MIXED, DOCX = 300, 301, 302, 72


def add_pdf(
    fake: FakeTelegram,
    number: int,
    data: bytes,
    *,
    name: str = "doc.pdf",
    size: int | None = None,
    protected: bool = False,
    timer: bool = False,
) -> None:
    message = MessageInfo(
        number,
        local(11, number % 60),
        "Anna Test",
        None,
        "",
        media_label=f"[file: {name}]",
        link=f"https://t.me/c/4200/{number}",
        sender_source=ANNA_SCENE,
    )
    fake.messages[ANNA].insert(0, message)
    fake.facts[(ANNA, number)] = AttachmentFacts(
        message, True, name, size if size is not None else len(data), protected, timer
    )
    fake.files[(ANNA, number)] = FakeFile(data)


def world() -> FakeTelegram:
    fake = scene()
    add_scene(fake)
    add_pictures(fake)
    add_pdf(fake, PDF, marked_pdf(14))
    add_pdf(fake, SCAN, scan_pdf())
    add_pdf(fake, MIXED, build_pdf(["One.", None, None, "Four.", ""]))
    return fake


async def read(fake: FakeTelegram, tmp_path: Path, *numbers: int) -> str:
    server, _ = plain_server(fake, tmp_path, opened="mode: review\n")
    async with Client(server) as client:
        result = await client.call_tool("attachment_text", {"chat": ANNA, "messages": [*numbers]})
    return "\n".join(b.text for b in result.content if isinstance(b, TextContent))


# --- the answer --------------------------------------------------------------------------------


async def test_without_pages_the_first_page_is_shown_and_others_are_offered(
    tmp_path: Path,
) -> None:
    is_error, text, images, _ = await view(world(), tmp_path, PDF)
    assert not is_error and len(images) == 1 and squares_in(raw(images[0])) == 1
    lines = text.split("\n")
    assert lines[0] == formatting.header() and errors.PICTURE_TEXT_WARNING in lines
    assert "  Page 1 of 14, shown as a picture: JPEG, 1131×1600" in lines
    assert "  Page 1 of 14. Ask with pages to see others." in lines
    assert lines[-1] == f"https://t.me/c/4200/{PDF}"


async def test_a_pdf_of_one_page_has_no_offer(tmp_path: Path) -> None:
    fake = world()
    add_pdf(fake, 310, marked_pdf(1))
    _, text, images, _ = await view(fake, tmp_path, 310)
    assert len(images) == 1 and "Ask with pages" not in text


async def test_the_asked_pages_each_after_its_line(tmp_path: Path) -> None:
    server, _ = plain_server(world(), tmp_path, opened="mode: review\n")
    async with Client(server) as client:
        result = await client.call_tool(
            "view_picture", {"chat": ANNA, "messages": [PDF], "pages": [3, 2, 3]}
        )
    assert [b.type for b in result.content] == ["text", "image", "text", "image"]
    texts = [b.text for b in result.content if b.type == "text"]
    assert texts[0].endswith("  Page 2 of 14, shown as a picture: JPEG, 1131×1600")
    assert texts[1] == (
        f"  Page 3 of 14, shown as a picture: JPEG, 1131×1600\nhttps://t.me/c/4200/{PDF}"
    )
    images = [b for b in result.content if b.type == "image"]
    assert [squares_in(raw(i)) for i in images] == [2, 3]


async def test_a_page_after_the_last_page(tmp_path: Path) -> None:
    _, text, images, _ = await view(world(), tmp_path, PDF, pages=[14, 20])
    assert len(images) == 1
    assert "  There is no page 20. This PDF has 14 pages." in text.split("\n")
    assert "Page 14 of 14, shown as a picture" in text


async def test_a_photo_and_a_pdf_share_one_limit(tmp_path: Path) -> None:
    _, text, images, _ = await view(world(), tmp_path, PDF, PHOTO)
    assert len(images) == 2 and "Picture: JPEG, 1280×960" in text


# --- the inputs, before any connection ---------------------------------------------------------


@pytest.mark.parametrize("pages", [[], [1, 2, 3, 4], [0], [1.5], [-1], [1, 1, 1, 1]])
async def test_bad_page_numbers_are_refused_before_any_connection(
    tmp_path: Path, pages: list[float]
) -> None:
    fake = world()
    is_error, text, _, _ = await view(fake, tmp_path, PDF, pages=pages)
    assert is_error and text == errors.GIVE_PAGE_NUMBERS and fake.calls == []


async def test_pages_need_one_message(tmp_path: Path) -> None:
    fake = world()
    is_error, text, _, _ = await view(fake, tmp_path, PDF, SCAN, pages=[1])
    assert is_error and text == errors.PAGES_ONE_MESSAGE and fake.calls == []


# --- one line instead of a page, and no download for a refused message --------------------------


@pytest.mark.parametrize("number", [PHOTO, DOCX])
async def test_pages_of_something_that_is_no_pdf(tmp_path: Path, number: int) -> None:
    fake = world()
    _, text, images, _ = await view(fake, tmp_path, number, pages=[1])
    assert f"  {errors.PAGES_ONLY_PDF}" in text.split("\n") and not images and not fetches(fake)


@pytest.mark.parametrize(
    ("extra", "said"),
    [
        ({"protected": True}, errors.PROTECTED_MESSAGE),
        ({"timer": True}, errors.HAS_TIMER),
        ({"size": attachments.MAX_FILE_BYTES + 1}, errors.TOO_BIG),
    ],
)
@pytest.mark.parametrize("pages", [None, [2]])
async def test_a_refused_pdf_is_not_downloaded(
    tmp_path: Path, extra: dict, said: str, pages: list[int] | None
) -> None:
    fake = world()
    add_pdf(fake, 320, marked_pdf(2), **extra)
    arguments = {} if pages is None else {"pages": pages}
    _, text, images, _ = await view(fake, tmp_path, 320, **arguments)
    assert f"  {said}" in text.split("\n") and not images and not fetches(fake)


@pytest.mark.parametrize("number", [TIMER, PROTECTED])
async def test_a_refused_photo_keeps_its_line_with_pages(tmp_path: Path, number: int) -> None:
    fake = world()
    _, text, _, _ = await view(fake, tmp_path, number, pages=[1])
    assert errors.PAGES_ONLY_PDF not in text and not fetches(fake)


async def test_a_protected_chat_is_not_downloaded(tmp_path: Path) -> None:
    fake = world()
    fake.dialogs = [
        dataclasses.replace(d, protected=True) if d.chat_id == ANNA else d for d in fake.dialogs
    ]
    _, text, _, _ = await view(fake, tmp_path, PDF, pages=[1])
    assert errors.PROTECTED_MESSAGE in text and not fetches(fake)


async def test_an_excluded_chat_and_a_closed_chat_make_no_download(tmp_path: Path) -> None:
    fake = world()
    is_error, text, _, _ = await view(fake, tmp_path, PDF, excluded=f"{ANNA}\n", pages=[1])
    assert is_error and text == errors.CHAT_EXCLUDED and not fetches(fake)


async def test_an_excluded_topic_with_pages_makes_no_download(tmp_path: Path) -> None:
    fake = forum(3)
    is_error, text, _, _ = await view(
        fake,
        tmp_path,
        HIDDEN,
        chat=FORUM.chat_id,
        excluded=f"topic: {FORUM.chat_id} 3 Medical\n",
        pages=[1],
    )
    assert is_error and text == errors.TOPIC_EXCLUDED and not fetches(fake)


async def test_a_chat_that_is_not_open_makes_no_download(tmp_path: Path) -> None:
    fake = world()
    server, _ = plain_server(fake, tmp_path, opened="mode: review\n")
    async with Client(server) as client:
        await client.call_tool("view_picture", {"chat": ANNA, "messages": [76]})
        fake.dialogs.append(
            dataclasses.replace(ANNA_SCENE, chat_id=4999, name="New Test", username=None)
        )
        fake.calls.clear()
        result = await client.call_tool(
            "view_picture", {"chat": 4999, "messages": [PDF], "pages": [1]}
        )
    assert result.is_error
    assert [b.text for b in result.content] == [errors.CHAT_NOT_OPEN]
    assert not fetches(fake)


@pytest.mark.parametrize(
    ("data", "said"),
    [
        (rc4_locked_pdf(), errors.PASSWORD),
        (fake_pdf(), errors.COULD_NOT_READ),
    ],
)
async def test_a_file_that_cannot_be_drawn(tmp_path: Path, data: bytes, said: str) -> None:
    fake = world()
    add_pdf(fake, 330, data)
    _, text, images, _ = await view(fake, tmp_path, 330)
    assert f"  {said}" in text.split("\n") and not images


async def test_a_file_larger_than_stated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(attachments, "MAX_FILE_BYTES", 100)
    fake = world()
    add_pdf(fake, 331, marked_pdf(1), size=50)
    _, text, images, _ = await view(fake, tmp_path, 331)
    assert errors.TOO_BIG in text and not images


@pytest.mark.parametrize(
    ("fail", "said"),
    [(TgError("FileNotFound"), errors.FILE_NOT_DELIVERED), (TimeoutError(), errors.NOT_READ_TIME)],
)
async def test_a_file_that_does_not_come(tmp_path: Path, fail: Exception, said: str) -> None:
    fake = world()
    fake.files[(ANNA, PDF)] = FakeFile(b"", fail=fail)
    _, text, images, _ = await view(fake, tmp_path, PDF)
    assert f"  {said}" in text.split("\n") and not images


async def test_a_long_wait_refuses_the_call(tmp_path: Path) -> None:
    fake = world()
    fake.files[(ANNA, PDF)] = FakeFile(b"", fail=FloodWait(10_000))
    is_error, _, _, _ = await view(fake, tmp_path, PDF)
    assert is_error


@pytest.mark.parametrize(
    ("result", "said"),
    [
        ("not_drawn", "Page 2 of 3: this page could not be drawn."),
        ("too_large", "Page 2 of 3: this page is too large to show."),
        ("time", "Page 2 of 3: not read, because the time ran out. Ask for this page again."),
        ("untried", "Page 2 of 3: not tried, because the time ran out. Ask for this page alone."),
        (
            "shared",
            "Page 2 of 3: not shown, because the pictures of this answer share one limit. "
            "Ask for this page alone.",
        ),
    ],
)
async def test_every_line_of_a_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, result: str, said: str
) -> None:
    from tg_reader import attachment_child

    async def drawn(data: bytes, pages, budget: int, remaining: float):
        return attachment_child.Drawn(3, (attachment_child.DrawnPage(2, result),))

    monkeypatch.setattr(attachment_child, "draw_in_child", drawn)
    _, text, images, _ = await view(world(), tmp_path, PDF, pages=[2])
    assert f"  {said}" in text.split("\n") and not images


async def test_a_computer_without_the_drawing_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tg_reader import attachment_child

    async def drawn(*args: object):
        raise attachment_child.Unsupported

    monkeypatch.setattr(attachment_child, "draw_in_child", drawn)
    _, text, _, _ = await view(world(), tmp_path, PDF)
    assert errors.PDF_PAGES_UNSUPPORTED in text


# --- attachment_text names the pages with no text ------------------------------------------------


async def test_a_scan_points_to_view_picture(tmp_path: Path) -> None:
    text = await read(world(), tmp_path, SCAN)
    assert f"  {errors.NO_TEXT_PDF}" in text.split("\n")
    assert "view_picture with pages shows its pages." in errors.NO_TEXT_PDF


async def test_a_mixed_pdf_names_the_pages_with_no_text(tmp_path: Path) -> None:
    lines = (await read(world(), tmp_path, MIXED)).split("\n")
    said = "  Pages with no text: 2–3, 5. view_picture with pages shows them."
    assert said in lines and lines.index(said) == len(lines) - 2


async def test_a_pdf_with_text_on_every_page_says_nothing(tmp_path: Path) -> None:
    fake = world()
    add_pdf(fake, 340, build_pdf(["One.", "Two."]))
    assert "no text" not in await read(fake, tmp_path, 340)


def test_one_page_and_many_pages_without_text() -> None:
    assert errors.pages_without_text(((3, 3),), 0) == (
        "Page with no text: 3. view_picture with pages shows it."
    )
    assert errors.pages_without_text(((1, 2), (4, 4)), 7) == (
        "Pages with no text: 1–2, 4 and 7 more. view_picture with pages shows them."
    )


async def test_a_docx_with_no_text_keeps_its_line(tmp_path: Path) -> None:
    from attachment_files import docx

    fake = world()
    add_pdf(fake, 341, docx(""), name="empty.docx")
    assert errors.NO_TEXT in await read(fake, tmp_path, 341)


# --- nothing is written to disk -----------------------------------------------------------------


def test_the_drawing_code_writes_nothing_to_disk() -> None:
    import re

    from tg_reader import attachment_child

    folder = Path(attachment_child.__file__).parent
    for name in ("attachment_draw.py", "attachment_child.py"):
        source = (folder / name).read_text(encoding="utf-8")
        assert not re.search(r"\bopen\(|write_bytes|write_text|tempfile|mkstemp|shutil", source)


async def test_a_wrong_reason_of_the_child_leaves_the_photo_of_the_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tg_reader import attachment_child

    script = 'import sys\nsys.stdin.buffer.read()\nprint(\'{"ok":false,"why":"no_text"}\')'
    monkeypatch.setattr(
        attachment_child, "_argv", lambda: [sys.executable, "-I", "-B", "-c", script]
    )
    is_error, text, images, _ = await view(world(), tmp_path, PDF, PHOTO)
    assert not is_error and len(images) == 1
    assert f"  {errors.COULD_NOT_READ}" in text.split("\n")


async def test_a_page_too_large_at_full_size_has_its_line(tmp_path: Path) -> None:
    fake = world()
    add_pdf(fake, 350, noisy_pdf(1))
    _, text, images, _ = await view(fake, tmp_path, 350)
    assert len(images) == 1
    assert "  A smaller copy, because the page is too large at full size." in text.split("\n")
    assert errors.PAGE_SHARED_COPY not in text
