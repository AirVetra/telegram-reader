"""Spec 050, `view_picture` through the real server over a fake Telegram. Synthetic only.

@spec: 050-view-picture
"""

import asyncio
import base64
import dataclasses
import functools
from pathlib import Path
from typing import Any

import picture_scene as scene_of
import pytest
from attachment_scene import ANNA_SCENE, add_privacy_scene, add_scene, local
from call_log_world import line, read_log, scene
from call_log_world import logged_server as plain_server
from default_access_world import lists
from fakes import FakeFile, FakeTelegram
from mcp import Client
from mcp.types import ImageContent, TextContent
from picture_files import MARKS, jpeg, png, segment
from picture_scene import add_photo, add_picture, add_pictures, photo_facts
from test_attachment_text_privacy import write_calls
from test_excluded_topic_by_number import FORUM, HIDDEN, OPEN
from test_excluded_topic_by_number import world as forum
from whole_review_world import Telegram, exclude, marked, supergroup, text_message, upgraded_group

from tg_reader import errors, formatting, pictures, service
from tg_reader.errors import FloodWait, LongWait, TgError
from tg_reader.telegram.models import MessageInfo, PictureFacts, PictureSize
from tg_reader.waits import FloodWaiter

ANNA = ANNA_SCENE.chat_id
P = scene_of


def world() -> FakeTelegram:
    fake = scene()
    add_scene(fake)
    add_pictures(fake)
    return fake


async def view(
    fake: FakeTelegram,
    tmp_path: Path,
    *numbers: int,
    chat: int | str = ANNA,
    excluded: str | None = None,
    opened: str = "mode: review\n",
    **arguments: Any,
) -> tuple[bool, str, list[ImageContent], list[str]]:
    server, folder = plain_server(fake, tmp_path, excluded=excluded, opened=opened)
    arguments = {"chat": chat, "messages": list(numbers), **arguments}
    async with Client(server) as client:
        result = await client.call_tool("view_picture", arguments)
    text = "\n".join(b.text for b in result.content if isinstance(b, TextContent))
    images = [b for b in result.content if isinstance(b, ImageContent)]
    return bool(result.is_error), text, images, read_log(folder)


def raw(image: ImageContent) -> bytes:
    return base64.b64decode(image.data)


def fetches(fake: FakeTelegram) -> list[tuple[Any, ...]]:
    return [c for c in fake.calls if c[0] in ("fetch_file", "fetch_picture")]


async def test_a_photo_comes_as_image_content_with_its_text(tmp_path: Path) -> None:
    is_error, text, images, _ = await view(world(), tmp_path, P.PHOTO)
    assert not is_error
    assert [i.mime_type for i in images] == ["image/jpeg"]
    assert raw(images[0]) == jpeg(1280, 960)
    lines = text.split("\n")
    assert lines[0] == formatting.header()
    assert errors.PICTURE_TEXT_WARNING in text
    assert "  [photo] the receipt" in lines
    assert "  Picture: JPEG, 1280×960" in lines
    assert lines[-1] == f"https://t.me/c/4200/{P.PHOTO}"


async def test_three_pictures_newest_first_each_after_its_own_block(tmp_path: Path) -> None:
    server, _ = plain_server(world(), tmp_path, opened="mode: review\n")
    numbers = [P.PHOTO, P.PNG_FILE, P.BIG_JPEG]
    async with Client(server) as client:
        result = await client.call_tool("view_picture", {"chat": ANNA, "messages": numbers})
    kinds = [b.type for b in result.content]
    assert kinds == ["text", "image", "text", "image", "text", "image"]
    texts = [b.text for b in result.content if b.type == "text"]
    assert f"#{P.BIG_JPEG}" in texts[0] and f"#{P.PHOTO}" in texts[2]
    assert texts[1].endswith(f"https://t.me/c/4200/{P.PNG_FILE}")


@pytest.mark.parametrize("numbers", [[], [1, 2, 3, 4], [0], [1.5]])
async def test_bad_message_numbers_are_refused_before_any_connection(
    tmp_path: Path, numbers: list[float]
) -> None:
    fake = world()
    is_error, text, images, _ = await view(fake, tmp_path, *numbers)  # type: ignore[arg-type]
    assert is_error and text == errors.GIVE_MESSAGE_NUMBERS and not images
    assert fake.calls == []


async def test_a_number_given_twice_is_one_picture(tmp_path: Path) -> None:
    _, _, images, _ = await view(world(), tmp_path, P.PHOTO, P.PHOTO)
    assert len(images) == 1


async def test_an_excluded_chat_is_refused_before_any_request_for_a_message(
    tmp_path: Path,
) -> None:
    fake = world()
    is_error, text, images, _ = await view(fake, tmp_path, P.PHOTO, excluded=f"{ANNA}\n")
    assert is_error and text == errors.CHAT_EXCLUDED and not images
    assert not [c for c in fake.calls if c[0] == "attachment_facts"] and not fetches(fake)


async def test_a_chat_that_is_not_open_is_refused_before_any_request_for_a_message(
    tmp_path: Path,
) -> None:
    fake = world()
    server, _ = plain_server(fake, tmp_path, opened="mode: review\n")
    async with Client(server) as client:
        await client.call_tool("view_picture", {"chat": ANNA, "messages": [76]})
        # A chat that appears after the first look is not open until the owner opens it.
        fake.dialogs.append(
            dataclasses.replace(ANNA_SCENE, chat_id=4999, name="New Test", username=None)
        )
        fake.calls.clear()
        result = await client.call_tool("view_picture", {"chat": 4999, "messages": [P.PHOTO]})
    assert result.is_error
    assert [b.text for b in result.content] == [errors.CHAT_NOT_OPEN]
    assert not [c for c in fake.calls if c[0] == "attachment_facts"] and not fetches(fake)


async def test_an_excluded_topic_refuses_the_whole_call_before_any_download(
    tmp_path: Path,
) -> None:
    fake = forum(3)
    server, _ = plain_server(fake, tmp_path, excluded=f"topic: {FORUM.chat_id} 3 Medical\n")
    async with Client(server) as client:
        arguments = {"chat": FORUM.chat_id, "messages": [OPEN, HIDDEN]}
        result = await client.call_tool("view_picture", arguments)
    assert result.is_error
    assert [b.text for b in result.content] == [errors.TOPIC_EXCLUDED]
    assert not fetches(fake)


@pytest.mark.parametrize(
    "number, said",
    [
        (P.TIMER, errors.HAS_TIMER),
        (P.PROTECTED, errors.PROTECTED_MESSAGE),
        (P.WEBP, errors.PICTURE_TYPE_NOT_SUPPORTED),
        (P.PREVIEW, errors.PICTURE_IN_PREVIEW),
        (76, errors.NO_PICTURE),
    ],
)
async def test_one_line_and_no_download(tmp_path: Path, number: int, said: str) -> None:
    fake = world()
    is_error, text, images, _ = await view(fake, tmp_path, number)
    assert not is_error and not images
    assert f"  {said}" in text.split("\n")
    assert not fetches(fake)


async def test_a_protected_chat_is_not_downloaded(tmp_path: Path) -> None:
    fake = world()
    fake.dialogs = [
        dataclasses.replace(c, protected=True) if c.chat_id == ANNA else c for c in fake.dialogs
    ]
    _, text, images, _ = await view(fake, tmp_path, P.PHOTO)
    assert errors.PROTECTED_MESSAGE in text and not images and not fetches(fake)


async def test_a_number_that_does_not_exist_has_no_header(tmp_path: Path) -> None:
    _, text, images, _ = await view(world(), tmp_path, 500)
    assert text == errors.no_message_in_chat(500) and not images


async def test_the_largest_photo_size_up_to_1600_is_taken(tmp_path: Path) -> None:
    fake = world()
    copies = {"x": jpeg(800, 600), "y": jpeg(1600, 1200), "w": jpeg(2560, 1920)}
    sides = {"x": (800, 600), "y": (1600, 1200), "w": (2560, 1920)}
    add_picture(fake, 210, photo_facts(copies, sides), copies=copies)
    _, text, images, _ = await view(fake, tmp_path, 210)
    assert "Picture: JPEG, 1600×1200" in text
    assert [c[1][2] for c in fetches(fake)] == ["y"]


async def test_a_photo_too_large_for_its_share_uses_a_smaller_size(tmp_path: Path) -> None:
    fake = world()
    padded = jpeg(1280, 960, extra=b"")
    big = padded + b"\0" * pictures.MAX_ALL_BYTES
    copies = {"x": jpeg(800, 600), "y": big}
    add_picture(fake, 211, photo_facts(copies, {"x": (800, 600), "y": (1280, 960)}), copies=copies)
    _, text, _, _ = await view(fake, tmp_path, 211)
    assert "Picture: JPEG, 800×600" in text


async def test_a_size_larger_than_stated_falls_back_to_the_next(tmp_path: Path) -> None:
    fake = world()
    copies = {"x": jpeg(800, 600), "y": jpeg(1280, 960) + b"\0" * pictures.MAX_ALL_BYTES}
    sizes = (PictureSize("x", 800, 600, 100), PictureSize("y", 1280, 960, 100))
    add_picture(fake, 212, PictureFacts("photo", sizes), copies=copies)
    _, text, _, _ = await view(fake, tmp_path, 212)
    assert "Picture: JPEG, 800×600" in text
    assert [c[1][2] for c in fetches(fake)] == ["y", "x"]


async def test_no_size_that_fits_says_too_large(tmp_path: Path) -> None:
    fake = world()
    sizes = (PictureSize("w", 2560, 1920, 100),)
    add_picture(fake, 213, PictureFacts("photo", sizes))
    _, text, images, _ = await view(fake, tmp_path, 213)
    assert errors.PICTURE_TOO_LARGE in text and not images and not fetches(fake)


async def test_a_png_file_loses_its_metadata(tmp_path: Path) -> None:
    _, text, images, _ = await view(world(), tmp_path, P.PNG_FILE)
    assert images[0].mime_type == "image/png" and "Picture: PNG, 40×24" in text
    assert not any(mark in raw(images[0]) for mark in MARKS)


async def test_type_and_size_come_from_the_header_not_from_the_sender(tmp_path: Path) -> None:
    fake = world()
    add_picture(fake, 214, PictureFacts("file"), label="[file: a.jpg]", content=png(30, 20))
    _, text, images, _ = await view(fake, tmp_path, 214)
    assert images[0].mime_type == "image/png" and "Picture: PNG, 30×20" in text


async def test_a_file_that_is_too_large_uses_the_copy_of_telegram(tmp_path: Path) -> None:
    fake = world()
    _, text, images, _ = await view(fake, tmp_path, P.BIG_JPEG)
    assert raw(images[0]) == jpeg(320, 240)
    assert "Picture: JPEG, 320×240" in text and errors.PICTURE_SMALLER_COPY in text


async def test_a_file_over_the_download_cap_is_not_downloaded(tmp_path: Path) -> None:
    fake = world()
    add_picture(
        fake, 215, PictureFacts("file"), content=jpeg(), size=pictures.MAX_FILE_DOWNLOAD + 1
    )
    _, text, images, _ = await view(fake, tmp_path, 215)
    assert errors.PICTURE_TOO_LARGE in text and not images and not fetches(fake)


async def test_a_file_that_is_not_built_as_expected_is_refused(tmp_path: Path) -> None:
    _, text, images, _ = await view(world(), tmp_path, P.BROKEN)
    assert errors.PICTURE_BAD_STRUCTURE in text and not images


def padded(data: bytes, total: int) -> bytes:
    """`data` (a JPEG) grown to about `total` bytes (never more) with whole quantisation
    tables, which cleaning keeps."""
    table = b"\0" + b"\x01" * 64
    spare, parts = total - len(data), []
    while spare >= 4 + len(table):
        count = min((spare - 4) // len(table), 900)
        parts.append(segment(0xDB, table * count))
        spare -= 4 + count * len(table)
    return data[:2] + b"".join(parts) + data[2:]


def add_large_photo(fake: FakeTelegram, number: int, total: int) -> None:
    """A photo with a small size "x" (800×600) and a size "y" (1280×960) of `total` bytes."""
    copies = {"x": jpeg(800, 600), "y": padded(jpeg(1280, 960), total)}
    facts = photo_facts(copies, {"x": (800, 600), "y": (1280, 960)})
    add_picture(fake, number, facts, copies=copies)


def large(total: int) -> int:
    """The length of the 1280×960 JPEG that `padded` makes for `total`."""
    return len(padded(jpeg(1280, 960), total))


async def test_the_pictures_of_one_answer_share_the_size_limit(tmp_path: Path) -> None:
    fake = world()
    sizes = {222: 190_000, 221: 200_000, 220: 400_000}  # newest first
    for number, total in sizes.items():
        add_large_photo(fake, number, total)
    _, text, images, _ = await view(fake, tmp_path, 220, 221, 222)
    assert sum(len(raw(i)) for i in images) <= pictures.MAX_ALL_BYTES
    assert [len(raw(i)) for i in images] == [
        large(190_000),
        large(200_000),
        len(jpeg(800, 600)),
    ]
    blocks = text.split("https://t.me/")
    assert errors.PICTURE_SHARED_COPY not in blocks[0] + blocks[1]
    assert f"  {errors.PICTURE_SHARED_COPY}" in blocks[2].split("\n")
    assert errors.PICTURE_SMALLER_COPY not in text


async def test_a_photo_alone_takes_the_whole_limit_without_a_line(tmp_path: Path) -> None:
    fake = world()
    add_large_photo(fake, 220, 400_000)
    _, text, images, _ = await view(fake, tmp_path, 220)
    assert len(raw(images[0])) == large(400_000)
    assert errors.PICTURE_SHARED_COPY not in text and errors.PICTURE_SMALLER_COPY not in text


async def test_a_file_over_its_share_only_says_the_limit_is_shared(tmp_path: Path) -> None:
    fake = world()
    for number in (220, 221):
        content = padded(jpeg(1280, 960), 400_000)
        add_picture(
            fake,
            number,
            PictureFacts("file", (PictureSize("m", 320, 240, len(jpeg(320, 240))),)),
            content=content,
            copies={"m": jpeg(320, 240)},
        )
    _, text, images, _ = await view(fake, tmp_path, 220, 221)
    assert [len(raw(i)) for i in images] == [len(jpeg(320, 240)), large(400_000)]
    assert text.count(errors.PICTURE_SHARED_COPY) == 1
    assert errors.PICTURE_SMALLER_COPY not in text


@pytest.mark.parametrize("stated", [None, 100], ids=["stated over", "larger than stated"])
async def test_nothing_fits_the_share_but_fits_alone(tmp_path: Path, stated: int | None) -> None:
    fake = world()
    big = padded(jpeg(1280, 960), 400_000)
    sizes = (PictureSize("y", 1280, 960, stated or len(big)),)
    for number in (220, 221):
        add_picture(fake, number, PictureFacts("photo", sizes), copies={"y": big})
    _, text, images, _ = await view(fake, tmp_path, 220, 221)
    # The older one is read second and may take all that is left.
    assert f"  {errors.PICTURE_SHARED_NONE}" in text.split("\n")
    assert errors.PICTURE_TOO_LARGE not in text
    assert len(images) == 1
    _, alone, images, _ = await view(fake, tmp_path, 221)
    assert len(images) == 1 and errors.PICTURE_SHARED_NONE not in alone


async def test_too_large_is_said_in_a_shared_answer_when_it_is_true_alone(
    tmp_path: Path,
) -> None:
    fake = world()
    sizes = (PictureSize("y", 1280, 960, pictures.MAX_ALL_BYTES + 1),)
    add_picture(fake, 220, PictureFacts("photo", sizes))
    _, text, _, _ = await view(fake, tmp_path, 220, P.PHOTO)
    assert f"  {errors.PICTURE_TOO_LARGE}" in text.split("\n")
    assert errors.PICTURE_SHARED_NONE not in text


async def test_the_copy_of_telegram_is_checked_like_a_file(tmp_path: Path) -> None:
    fake = world()
    add_picture(
        fake,
        223,
        PictureFacts("file", (PictureSize("m", 320, 240, 100),)),
        content=jpeg(4000, 3000),
        copies={"m": jpeg(2000, 100)},  # the header says more than the stated 320×240
    )
    _, text, images, _ = await view(fake, tmp_path, 223)
    assert not images and errors.PICTURE_TOO_LARGE in text
    assert [c[0] for c in fetches(fake)] == ["fetch_file", "fetch_picture"]


async def test_a_wait_asked_by_telegram_is_not_counted_in_the_time_limit(tmp_path: Path) -> None:
    fake = world()
    now = [0.0]

    async def sleep(seconds: float) -> None:
        now[0] += seconds

    def clock() -> float:
        return now[0]

    waiter = FloodWaiter(sleep, lambda *_: None)
    fetch = fake.fetch_picture
    waits = [FloodWait(20)]

    async def flooded(*args: Any, **kwargs: Any) -> bytes | None:
        if waits:
            raise waits.pop()
        await asyncio.sleep(0.01)  # a real suspension: a spent time limit ends the download
        return await fetch(*args, **kwargs)

    fake.fetch_picture = flooded  # type: ignore[method-assign]
    path = lists(tmp_path, opened="mode: review\n")
    result = await service.view_picture(
        ANNA, [P.PHOTO], lambda _c: fake, waiter, path, clock=clock, budget=10
    )
    assert now[0] >= 20
    assert [item.picture is not None for item in result.items] == [True]


@pytest.mark.parametrize("excluded", [True, False], ids=["excluded", "not excluded"])
async def test_the_new_number_of_an_excluded_group_is_refused(excluded: bool) -> None:
    """Spec 054: what excluded the old group excludes the supergroup Telegram made of it."""
    exclude("-10 Family doctor group\n" if excluded else "-11\n")
    new = supergroup(20)
    telegram = Telegram([upgraded_group(10, 20), new], {marked(20): [text_message(1, new, "hi")]})

    answer = await telegram.call("view_picture", chat=marked(20), messages=[1])

    if excluded:
        assert answer == errors.CHAT_EXCLUDED
        assert telegram.requests == [] and not telegram.client.iter_messages.called
    else:
        assert errors.NO_PICTURE in answer


@pytest.mark.parametrize(
    "failure, said",
    [
        (FakeFile(fail=TgError("Timeout")), errors.FILE_NOT_DELIVERED),
        (FakeFile(jpeg(), delay=0.5), errors.NOT_READ_TIME),
    ],
    ids=["not delivered", "time"],
)
async def test_finished_pictures_stay_and_others_say_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: FakeFile, said: str
) -> None:
    monkeypatch.setattr(
        service, "view_picture", functools.partial(service.view_picture, budget=0.2)
    )
    fake = world()
    add_photo(fake, 219)  # older than the failing one below, read after it
    add_photo(fake, 230)
    add_photo(fake, 231)
    fake.pictures[(ANNA, 230, "y")] = failure
    server, _ = plain_server(fake, tmp_path, opened="mode: review\n", steady_clock=True)
    async with Client(server) as client:
        result = await client.call_tool("view_picture", {"chat": ANNA, "messages": [231, 230]})
    assert [b.type for b in result.content][:2] == ["text", "image"]
    assert said in "".join(b.text for b in result.content if b.type == "text")


async def test_a_long_wait_refuses_the_call_like_attachment_text(tmp_path: Path) -> None:
    fake = world()
    fake.pictures[(ANNA, P.PHOTO, "y")] = FakeFile(fail=LongWait(600, "10 minutes"))
    is_error, _, images, _ = await view(fake, tmp_path, P.PHOTO)
    assert is_error and not images


async def test_the_call_log_holds_no_picture_and_no_text(tmp_path: Path) -> None:
    fake = world()
    _, _, images, log = await view(fake, tmp_path, P.PHOTO, P.PNG_FILE, 76)
    assert log == [line("view_picture", str(ANNA), 2, "ok")]
    assert images[0].data[:40] not in "".join(log) and "receipt" not in "".join(log)


async def test_a_lone_surrogate_does_not_end_the_server(tmp_path: Path) -> None:
    fake = world()
    add_photo(fake, 240, caption="bad \ud800 caption")
    _, text, images, _ = await view(fake, tmp_path, 240)
    assert "bad \ufffd caption" in text and images


async def test_nothing_is_marked_and_only_reading_calls_are_made(tmp_path: Path) -> None:
    fake = world()
    await view(fake, tmp_path, P.PHOTO)
    assert {c[0] for c in fake.calls} <= {
        "connect",
        "disconnect",
        "is_authorized",
        "dialog_filters",
        "list_dialogs",
        "attachment_facts",
        "fetch_picture",
        "get_me",
    }


async def test_a_protected_message_of_the_privacy_scene_is_refused(tmp_path: Path) -> None:
    fake = scene()
    add_scene(fake)
    add_privacy_scene(fake)
    _, text, images, _ = await view(fake, tmp_path, 13, 15)
    assert errors.PROTECTED_MESSAGE in text and errors.HAS_TIMER in text and not images
    assert not fetches(fake)


def test_a_text_answer_that_would_be_too_long_leaves_the_oldest_blocks_out() -> None:
    cleaned = pictures.clean(jpeg())
    items = tuple(
        service.PictureItem(
            MessageInfo(n, local(12, 0), "Anna Test", None, "", link=f"l{n}"),
            notice="x" * 30_000,
        )
        for n in (3, 2)
    ) + (service.PictureItem(MessageInfo(1, local(12, 0), "Anna Test", None, ""), cleaned),)
    answer = formatting.picture_answer(service.PictureResult(items, ()))
    assert answer.shown == 0 and all(picture is None for _, picture in answer.parts)
    text = answer.parts[0][0]
    assert len(text) < formatting.MAX_ANSWER
    assert errors.not_shown_full([2, 1]) in text


def test_the_new_code_writes_nothing_to_disk() -> None:
    source = (Path(pictures.__file__)).read_text(encoding="utf-8")
    assert write_calls(source) == []
