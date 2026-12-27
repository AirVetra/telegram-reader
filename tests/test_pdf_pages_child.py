"""Spec 066, stage 1: the pages of a PDF drawn in the reader process. Real subprocesses on made-up
files; no network, no account.

@spec: 066-text-on-scans-and-pictures
"""

import asyncio
import base64
import json
import subprocess
import sys

import pytest
from attachment_files import build_pdf, fake_pdf, rc4_locked_pdf
from pdf_page_files import (
    action_pdf,
    dark,
    empty_password_pdf,
    empty_pdf,
    grainy_pdf,
    huge_image_pdf,
    marked_pdf,
    noisy_pdf,
    one_page,
    packed_spaces,
    pages_pdf,
    picture_of,
    squares,
    squares_in,
    stamped_pdf,
)
from picture_files import jpeg, png

from tg_reader import attachment_child, attachment_extract, pictures

LIMIT = pictures.MAX_ALL_BYTES
GRAIN = 24


async def draw(data: bytes, *pages: int, budget: int = LIMIT, seconds: float = 30):
    return await attachment_child.draw_in_child(data, pages or (1,), budget, seconds)


def results(drawn) -> list[tuple[int, str]]:
    return [(p.number, p.result) for p in drawn.pages]


def size(drawn, index: int = 0) -> tuple[int, int]:
    picture = drawn.pages[index].picture
    return picture.width, picture.height


# --- the asked pages ---------------------------------------------------------------------------


async def test_the_asked_pages_come_as_jpeg_of_1600_on_the_longer_side() -> None:
    drawn = await draw(marked_pdf(5), 2, 4)
    assert drawn.total == 5 and results(drawn) == [(2, "shown"), (4, "shown")]
    assert [squares_in(p.picture.data) for p in drawn.pages] == [2, 4]
    for page in drawn.pages:
        assert page.picture.mime == "image/jpeg" and not page.reduced
        assert max(page.picture.width, page.picture.height) == pictures.MAX_PHOTO_SIDE
    assert size(drawn) == (1131, 1600)


async def test_a_page_after_the_last_page_says_so_and_the_others_are_shown() -> None:
    drawn = await draw(marked_pdf(2), 1, 3)
    assert drawn.total == 2 and results(drawn) == [(1, "shown"), (3, "after_end")]


async def test_a_text_pdf_is_drawn_too() -> None:
    drawn = await draw(build_pdf(["Payment is due.", None]), 1, 2)
    assert results(drawn) == [(1, "shown"), (2, "shown")]


async def test_three_noisy_pages_stay_within_one_limit_and_say_they_are_smaller() -> None:
    drawn = await draw(grainy_pdf(3, GRAIN), 1, 2, 3)
    assert results(drawn) == [(1, "shown"), (2, "shown"), (3, "shown")]
    assert [p.reduced for p in drawn.pages] == ["shared"] * 3
    assert all(max(p.picture.width, p.picture.height) < 1600 for p in drawn.pages)
    assert sum(len(p.picture.data) for p in drawn.pages) <= LIMIT


async def test_one_page_too_large_at_full_size_says_so() -> None:
    drawn = await draw(noisy_pdf(1), 1)
    assert results(drawn) == [(1, "shown")]
    assert size(drawn)[1] < 1600 and drawn.pages[0].reduced == "large"


@pytest.mark.parametrize("crop", [b"[900 900 1000 1000]", b"[0 0 0 0]", b"[595 0 595 842]"])
async def test_a_crop_box_with_nothing_of_the_page_gives_the_whole_page(crop: bytes) -> None:
    box = b"/MediaBox [0 0 595 842] /CropBox " + crop
    drawn = await draw(one_page(box=box, content=squares(1)))
    assert results(drawn) == [(1, "shown")] and size(drawn) == (1131, 1600)
    assert squares_in(drawn.pages[0].picture.data) == 1


@pytest.mark.parametrize(
    ("media", "turn", "expected"),
    [
        (b"[0 0 842 1191]", b"", (1132, 1600)),
        (b"[1000 1000 1595 1842]", b"", (1131, 1600)),
        (b"[0 0 595 842]", b"/Rotate 90", (1600, 1131)),
    ],
)
async def test_the_whole_page_also_when_its_size_comes_from_the_parent(
    media: bytes, turn: bytes, expected: tuple[int, int]
) -> None:
    box = b"/CropBox [5000 5000 5100 5100] " + turn
    drawn = await draw(one_page(box=box, parent=b"/MediaBox " + media))
    assert results(drawn) == [(1, "shown")] and size(drawn) == expected


async def test_a_page_over_a_small_share_is_drawn_smaller() -> None:
    drawn = await draw(marked_pdf(1), 1, budget=14_000)
    assert results(drawn) == [(1, "shown")]
    assert size(drawn)[1] < 1600 and drawn.pages[0].reduced == "shared"
    assert len(drawn.pages[0].picture.data) <= 14_000


async def test_a_page_that_fits_no_share_says_why() -> None:
    drawn = await draw(marked_pdf(1), 1, budget=100)
    assert results(drawn) == [(1, "shared")]


# --- page size, turn, crop ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "box",
    [
        b"/MediaBox [0 0 1000000000 1000000000]",
        b"/MediaBox [0 0 0.0001 0.0001]",
        b"/MediaBox [0 0 0 0]",
        b"/MediaBox [0 0 1 1000000]",
        b"/MediaBox [0 0 1e400 100]",
        b"/MediaBox [0 0 200 400] /UserUnit 75000",
    ],
)
async def test_an_odd_page_size_never_asks_for_a_large_picture(box: bytes) -> None:
    drawn = await draw(one_page(box=box))
    assert drawn.pages[0].result in ("shown", "not_drawn")
    if drawn.pages[0].picture is not None:
        assert max(size(drawn)) <= pictures.MAX_PHOTO_SIDE


async def test_the_crop_box_and_the_turn_of_the_page_are_followed() -> None:
    box = b"/MediaBox [0 0 600 800] /CropBox [0 0 100 200] /Rotate 90"
    drawn = await draw(one_page(box=box))
    assert size(drawn) == (1600, 800)


# --- what is drawn and what never runs ---------------------------------------------------------


async def test_a_stamp_and_a_filled_form_field_are_drawn() -> None:
    image = picture_of((await draw(stamped_pdf())).pages[0].picture.data)
    assert dark(image, 70, 720) and dark(image, 170, 720)
    assert not dark(image, 120, 720)


async def test_scripts_and_launch_actions_do_nothing() -> None:
    assert results(await draw(action_pdf())) == [(1, "shown")]


def test_the_drawing_never_asks_for_links_attachments_or_scripts() -> None:
    from pathlib import Path

    source = Path(attachment_child.__file__).with_name("attachment_draw.py").read_text("utf-8")
    words = ("FPDFLink", "FPDFAction", "Attachment", "get_attachment", "FORM_Do", "JavaScript(")
    assert [w for w in words if w in source] == []


# --- a file that cannot be drawn ----------------------------------------------------------------


async def test_a_password_is_not_guessed() -> None:
    with pytest.raises(attachment_extract.PasswordProtected):
        await draw(rc4_locked_pdf())


async def test_the_empty_password_opens_as_for_the_text() -> None:
    assert results(await draw(empty_password_pdf(marked_pdf(1)))) == [(1, "shown")]


# PDFium does not open a PDF with no page.
@pytest.mark.parametrize("data", [fake_pdf(), b"", b"%PDF-1.7\n", empty_pdf()])
async def test_a_damaged_file(data: bytes) -> None:
    with pytest.raises(attachment_extract.Damaged):
        await draw(data)


@pytest.mark.skipif(sys.platform == "win32", reason="the job limit ends the child there")
async def test_a_file_that_needs_too_much_memory_ends_with_one_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(attachment_child, "DRAW_MEMORY", 300 * 1024 * 1024)
    drawn = await draw(huge_image_pdf())
    assert results(drawn) == [(1, "too_large")]


async def test_the_time_ran_out_before_any_answer() -> None:
    with pytest.raises(TimeoutError):
        await draw(marked_pdf(1), seconds=0.001)


# --- the parent does not trust the child --------------------------------------------------------


def answers(monkeypatch: pytest.MonkeyPatch, *lines: object, then: str = "") -> None:
    """A child that writes these lines and does `then`."""
    text = "".join(json.dumps(line) + "\n" for line in lines)
    script = (
        "import sys, time, os\nsys.stdin.buffer.read()\n"
        f"sys.stdout.write({text!r}); sys.stdout.flush()\n{then}"
    )
    monkeypatch.setattr(
        attachment_child, "_argv", lambda: [sys.executable, "-I", "-B", "-c", script]
    )


def shown(number: int, data: bytes, **extra: object) -> dict[str, object]:
    encoded = base64.b64encode(data).decode()
    return {"page": number, "result": "shown", "jpeg": encoded, "reduced": None} | extra


HEAD = {"ok": True, "total": 3}


async def test_a_good_answer_is_cleaned_by_the_parser(monkeypatch: pytest.MonkeyPatch) -> None:
    from picture_files import MARKS, jpeg_metadata

    answers(monkeypatch, HEAD, shown(1, jpeg(100, 80, extra=jpeg_metadata())))
    drawn = await draw(b"x", 1)
    assert drawn.pages[0].picture.data == jpeg(100, 80)
    assert not any(mark in drawn.pages[0].picture.data for mark in MARKS)


@pytest.mark.parametrize(
    "lines",
    [
        [{"ok": True, "total": -1}],
        [{"ok": True, "total": "3"}],
        [HEAD, shown(2, jpeg())],
        [HEAD, shown(1, png(8, 8))],
        [HEAD, shown(1, jpeg(1601, 8))],
        [HEAD, shown(1, jpeg()[:20])],
        [HEAD, shown(1, b"", jpeg="***")],
        [HEAD, shown(1, jpeg(), extra=1)],
        [HEAD, shown(1, jpeg(), reduced="yes")],
        [HEAD, shown(1, jpeg(), reduced=True)],
        [HEAD, {"page": 1, "result": "nonsense"}],
        [HEAD, {"page": 1, "result": "after_end"}],
        [[1, 2]],
        [{"ok": False, "why": "nonsense"}],
        [{"ok": False, "why": "no_text"}],
        [HEAD, {"page": 1, "result": "untried"}],
        [HEAD, {"page": 1, "result": "time"}],
    ],
)
async def test_a_wrong_answer_is_a_damaged_file(
    monkeypatch: pytest.MonkeyPatch, lines: list[object]
) -> None:
    answers(monkeypatch, *lines)
    with pytest.raises(attachment_extract.Damaged):
        await draw(b"x", 1)


async def test_a_picture_over_the_budget_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    answers(monkeypatch, HEAD, shown(1, jpeg(800, 800)))
    with pytest.raises(attachment_extract.Damaged):
        await draw(b"x", 1, budget=100)


async def test_a_finished_page_stays_when_the_child_dies(monkeypatch: pytest.MonkeyPatch) -> None:
    answers(monkeypatch, HEAD, shown(1, jpeg()), then="os._exit(3)")
    drawn = await draw(b"x", 1, 2)
    assert results(drawn) == [(1, "shown"), (2, "not_drawn")]


async def test_a_finished_page_stays_when_the_time_runs_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers(monkeypatch, HEAD, shown(1, jpeg()), then="time.sleep(30)")
    drawn = await draw(b"x", 1, 2, seconds=2)
    assert results(drawn) == [(1, "shown"), (2, "time")]


async def test_a_child_that_ends_at_once_is_a_damaged_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers(monkeypatch)
    with pytest.raises(attachment_extract.Damaged):
        await draw(b"x", 1)


# --- the pages after a failed page are drawn too -------------------------------------------------


async def test_a_page_that_needs_too_much_memory_does_not_stop_the_next_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if sys.platform == "win32":
        pytest.skip("the job limit ends the child there")
    monkeypatch.setattr(attachment_child, "DRAW_MEMORY", 300 * 1024 * 1024)
    bomb = (packed_spaces(30_000), b"/Filter /FlateDecode")
    drawn = await draw(pages_pdf(bomb, (squares(2), b""), (squares(3), b"")), 1, 2, 3)
    assert results(drawn) == [(1, "too_large"), (2, "shown"), (3, "shown")]
    assert [squares_in(p.picture.data) for p in drawn.pages[1:]] == [2, 3]


def dies_on(monkeypatch: pytest.MonkeyPatch, *bad: int) -> None:
    """A child that dies when it comes to a page of `bad` and shows the others."""
    picture = base64.b64encode(jpeg()).decode()
    script = f"""
import json, os, sys
head = sys.stdin.buffer.readline().split()
sys.stdin.buffer.read()
print(json.dumps({{"ok": True, "total": 3}}), flush=True)
for number in json.loads(head[2]):
    if number in {bad!r}:
        os._exit(3)
    print(json.dumps({{"page": number, "result": "shown" if number <= 3 else "after_end",
          **({{"jpeg": {picture!r}, "reduced": None}} if number <= 3 else {{}})}}), flush=True)
"""
    monkeypatch.setattr(
        attachment_child, "_argv", lambda: [sys.executable, "-I", "-B", "-c", script]
    )


async def test_a_crash_on_the_first_page_does_not_stop_the_next_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dies_on(monkeypatch, 1)
    drawn = await draw(b"x", 1, 2, 3)
    assert results(drawn) == [(1, "not_drawn"), (2, "shown"), (3, "shown")]


async def test_every_page_is_tried_once_when_each_one_crashes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dies_on(monkeypatch, 1, 2, 3)
    drawn = await draw(b"x", 1, 2, 7)
    assert results(drawn) == [(1, "not_drawn"), (2, "not_drawn"), (7, "after_end")]


async def test_after_a_time_out_the_next_pages_were_not_tried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers(monkeypatch, HEAD, then="time.sleep(30)")
    drawn = await draw(b"x", 1, 2, 3, seconds=2)
    assert results(drawn) == [(1, "time"), (2, "untried"), (3, "untried")]


# --- a cancelled call ----------------------------------------------------------------------------


async def test_a_cancelled_call_leaves_no_child_and_no_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers(monkeypatch, HEAD, then="time.sleep(30)")
    started: list[asyncio.subprocess.Process] = []
    real = asyncio.create_subprocess_exec
    running = asyncio.Event()

    async def spy(*args: object, **kwargs: object) -> asyncio.subprocess.Process:
        proc = await real(*args, **kwargs)  # type: ignore[arg-type]
        started.append(proc)
        running.set()
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)
    before = asyncio.all_tasks()
    call = asyncio.create_task(draw(b"x" * 10_000_000, 1, 2))
    await running.wait()
    await asyncio.sleep(0.3)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    assert len(started) == 1 and started[0].returncode is not None
    assert asyncio.all_tasks() - before == set()


# --- only the child knows the two packages -------------------------------------------------------


def test_the_server_process_does_not_import_the_drawing_packages() -> None:
    script = (
        "import sys, tg_reader.server, tg_reader.attachment_child\n"
        "print([m for m in sys.modules if m.split('.')[0] in ('PIL', 'pypdfium2', "
        "'pypdfium2_raw') or m == 'tg_reader.attachment_draw'])"
    )
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=60
    )
    assert done.stdout.strip() == "[]", done.stderr
