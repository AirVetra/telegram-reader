"""Spec 078: `view_picture` of a video, through the real server over a fake Telegram.
Synthetic only.

@spec: 078-video
"""

import dataclasses
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
import video_files as files
from attachment_scene import ANNA_SCENE, add_scene, local
from call_log_world import scene
from fakes import FakeFile, FakeTelegram
from picture_scene import PHOTO, add_pictures
from test_attachment_text_privacy import write_calls
from test_excluded_topic_by_number import FORUM
from test_excluded_topic_by_number import world as forum
from test_view_picture import fetches, view

from tg_reader import (
    attachment_child,
    attachments,
    errors,
    formatting,
    pictures,
    video,
    video_stills,
    voice,
)
from tg_reader.telegram.models import AttachmentFacts, MessageInfo

ANNA = ANNA_SCENE.chat_id
VIDEO, ROUND = 400, 401
EIGHT = files.video(8)


def add_video(
    fake: FakeTelegram,
    number: int,
    data: bytes,
    *,
    chat: int = ANNA,
    size: int | None = None,
    duration: float | None = 8,
    protected: bool = False,
    timer: bool = False,
    speech: str = "video",
    topic: int | None = None,
    silent: bool = False,
) -> None:
    message = MessageInfo(
        number,
        local(11, number % 60),
        "Anna Test",
        None,
        "a walk",
        media_label=f"[video: {voice.clock_words(duration or 0)}]",
        link=f"https://t.me/c/4200/{number}",
        sender_source=ANNA_SCENE,
        topic_id=topic,
    )
    fake.messages.setdefault(chat, []).insert(0, message)
    fake.facts[(chat, number)] = AttachmentFacts(
        message,
        True,
        "v.mp4",
        None,
        protected,
        timer,
        speech,  # type: ignore[arg-type]
        duration,
        len(data) if size is None else size,
        video=True,
        silent=silent,
    )
    fake.files[(chat, number)] = FakeFile(data)


def world() -> FakeTelegram:
    fake = scene()
    add_scene(fake)
    add_pictures(fake)
    add_video(fake, VIDEO, EIGHT)
    add_video(fake, ROUND, EIGHT, speech="round")
    return fake


@pytest.mark.parametrize("number", [VIDEO, ROUND])
async def test_four_stills_with_their_times(tmp_path: Path, number: int) -> None:
    is_error, text, images, log = await view(world(), tmp_path, number)
    assert not is_error and len(images) == 4
    lines = text.split("\n")
    assert errors.PICTURE_TEXT_WARNING in lines
    for second in (1, 3, 5, 7):
        assert f"  Still at 0:0{second} of 0:08, a picture of the video: JPEG, 64×48" in lines
    assert lines[-1] == f"https://t.me/c/4200/{number}"
    assert "a walk" in text and log


async def test_the_asked_times_and_a_time_after_the_end(tmp_path: Path) -> None:
    _, text, images, _ = await view(world(), tmp_path, VIDEO, times=[6, 2, 90])
    assert len(images) == 2
    lines = text.split("\n")
    assert "  Still at 0:02 of 0:08, a picture of the video: JPEG, 64×48" in lines
    assert "  There is no picture at 1:30. The video is 0:08 long." in lines
    assert lines.index(
        "  Still at 0:02 of 0:08, a picture of the video: JPEG, 64×48"
    ) < lines.index("  Still at 0:06 of 0:08, a picture of the video: JPEG, 64×48")


async def test_the_label_is_the_asked_time(tmp_path: Path) -> None:
    fake = world()
    rate = Fraction(30000, 1001)  # 29.97 frames a second
    add_video(fake, 418, files.timed(list(range(150)), rate))
    _, text, _, _ = await view(fake, tmp_path, 418, times=[0, 1, 2, 3, 4])
    for second in range(5):
        line = f"  Still at 0:0{second} of 0:05, a picture of the video: JPEG, 64×48"
        assert line in text.split("\n"), text


async def test_an_older_frame_names_its_own_time(tmp_path: Path) -> None:
    fake = world()
    add_video(fake, 418, files.uneven((0.0, 10.0, 20.0, 20.1)))
    _, text, images, _ = await view(fake, tmp_path, 418, times=[5, 15, 19])
    lines = text.split("\n")
    kind = "a picture of the video: JPEG, 64×48"
    assert f"  Still at 0:05 of 0:20 (on the screen since 0:00), {kind}" in lines, text
    assert f"  Still at 0:15 of 0:20 (on the screen since 0:10), {kind}" in lines
    assert "  Still at 0:19: the same picture as at 0:15, so it is not shown again." in lines
    assert len(images) == 2


@pytest.mark.parametrize(
    "arguments, said",
    [
        ({"times": []}, errors.GIVE_TIMES),
        ({"times": [1, 2, 3, 4, 5, 6, 7]}, errors.GIVE_TIMES),
        ({"times": [-1]}, errors.GIVE_TIMES),
        ({"times": [1.5]}, errors.GIVE_TIMES),
        ({"times": [5, video.MAX_LENGTH + 1]}, errors.GIVE_TIMES),
        ({"times": [5, 2**53 + 1]}, errors.GIVE_TIMES),
        ({"times": [5, 10**30]}, errors.GIVE_TIMES),
        ({"times": [1], "pages": [1]}, errors.TIMES_OR_PAGES),
    ],
)
async def test_bad_times_are_refused_before_any_connection(
    tmp_path: Path, arguments: dict[str, object], said: str
) -> None:
    fake = world()
    is_error, text, images, _ = await view(fake, tmp_path, VIDEO, **arguments)
    assert is_error and text == said and not images and fake.calls == []


async def test_times_with_two_messages_are_refused_before_any_connection(tmp_path: Path) -> None:
    fake = world()
    is_error, text, _, _ = await view(fake, tmp_path, VIDEO, ROUND, times=[1])
    assert is_error and text == errors.TIMES_ONE_MESSAGE and fake.calls == []


async def test_times_for_a_message_that_is_not_a_video(tmp_path: Path) -> None:
    fake = world()
    is_error, text, images, _ = await view(fake, tmp_path, PHOTO, times=[1])
    assert is_error and text == errors.TIMES_ONLY_VIDEO and not images and not fetches(fake)


async def test_a_video_among_other_messages_is_asked_alone(tmp_path: Path) -> None:
    fake = world()
    is_error, text, images, _ = await view(fake, tmp_path, VIDEO, PHOTO)
    assert not is_error and len(images) == 1
    assert f"  {errors.VIDEO_ALONE}" in text.split("\n")
    assert [c[1][1] for c in fetches(fake)] == [PHOTO]


@pytest.mark.parametrize(
    "facts, said",
    [
        ({"protected": True}, errors.PROTECTED_MESSAGE),
        ({"timer": True}, errors.HAS_TIMER),
        ({"size": attachments.MAX_FILE_BYTES + 1}, errors.VIDEO_TOO_LARGE),
    ],
)
async def test_one_line_and_no_download(
    tmp_path: Path, facts: dict[str, object], said: str
) -> None:
    fake = world()
    add_video(fake, 410, EIGHT, **facts)  # type: ignore[arg-type]
    _, text, images, _ = await view(fake, tmp_path, 410)
    assert f"  {said}" in text.split("\n") and not images and not fetches(fake)


async def test_a_protected_chat_is_not_downloaded(tmp_path: Path) -> None:
    fake = world()
    fake.dialogs = [
        dataclasses.replace(c, protected=True) if c.chat_id == ANNA else c for c in fake.dialogs
    ]
    _, text, images, _ = await view(fake, tmp_path, VIDEO)
    assert errors.PROTECTED_MESSAGE in text and not images and not fetches(fake)


async def test_a_video_larger_than_telegram_said(tmp_path: Path) -> None:
    fake = world()
    add_video(fake, 411, bytes(attachments.MAX_FILE_BYTES + 1), size=100)
    _, text, images, _ = await view(fake, tmp_path, 411)
    assert f"  {errors.VIDEO_TOO_LARGE}" in text.split("\n") and not images
    assert fetches(fake) == [("fetch_file", (ANNA, 411, attachments.MAX_FILE_BYTES))]


async def test_an_excluded_chat_and_topic_are_refused_before_any_download(tmp_path: Path) -> None:
    fake = world()
    is_error, text, _, _ = await view(fake, tmp_path, VIDEO, excluded=f"{ANNA}\n")
    assert is_error and text == errors.CHAT_EXCLUDED and not fetches(fake)
    fake = forum(3)
    add_video(fake, 412, EIGHT, chat=FORUM.chat_id, topic=3)
    excluded = f"topic: {FORUM.chat_id} 3 Medical\n"
    is_error, _, images, _ = await view(fake, tmp_path, 412, chat=FORUM.chat_id, excluded=excluded)
    assert is_error and not images and not fetches(fake)


@pytest.mark.parametrize(
    "data, said",
    [
        (EIGHT[: len(EIGHT) // 2], errors.VIDEO_NOT_READ),
        (files.video(1, codec="mpeg4"), errors.VIDEO_FORMAT),
        (files.sound_only(), errors.VIDEO_NO_PICTURE),
        (files.video(width=8192, height=8192, frames=1, fps=1), errors.VIDEO_PICTURE_HUGE),
    ],
    ids=["cut", "codec", "no-picture", "huge"],
)
async def test_a_file_that_cannot_be_read_is_one_line(
    tmp_path: Path, data: bytes, said: str
) -> None:
    fake = world()
    add_video(fake, 413, data)
    is_error, text, images, _ = await view(fake, tmp_path, 413)
    assert not is_error and f"  {said}" in text.split("\n") and not images


async def test_a_false_length_in_telegrams_facts_does_not_matter(tmp_path: Path) -> None:
    fake = world()
    for number, duration in ((414, 0), (415, 99_999), (416, None)):
        add_video(fake, number, EIGHT, duration=duration)
        _, text, images, _ = await view(fake, tmp_path, number)
        assert len(images) == 4 and "of 0:08" in text


async def test_the_pictures_keep_to_the_limit_of_an_answer(tmp_path: Path) -> None:
    fake = world()
    add_video(fake, 417, files.video(6, width=1280, height=720, fps=2, picture="noise"))
    _, _, images, _ = await view(fake, tmp_path, 417, times=[0, 1, 2, 3, 4, 5])
    assert len(images) == 6
    assert sum(len(i.data) * 3 // 4 for i in images) <= pictures.MAX_ALL_BYTES + 12


def test_the_new_code_writes_nothing_to_disk() -> None:
    for module in (video, video_stills):
        assert write_calls(Path(module.__file__).read_text(encoding="utf-8")) == []


async def test_the_stills_are_made_after_the_connection_is_released(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = world()
    before: list[str] = []
    made = attachment_child.stills_in_child

    async def spy(*args: Any) -> video.Clip:
        before.extend(name for name, _ in fake.calls)
        return await made(*args)

    monkeypatch.setattr(attachment_child, "stills_in_child", spy)
    _, _, images, _ = await view(fake, tmp_path, VIDEO)
    assert len(images) == 4 and before.index("fetch_file") < before.index("disconnect")


async def test_a_very_short_video_labels_its_stills_apart(tmp_path: Path) -> None:
    """Under 2 seconds the labels carry tenths."""
    fake = world()
    add_video(fake, 418, files.timed(list(range(24)), Fraction(30)), duration=0.8)
    _, text, images, _ = await view(fake, tmp_path, 418)
    assert len(images) == 4
    kind = "a picture of the video: JPEG, 64×48"
    for label in ("0:00.1", "0:00.3", "0:00.5", "0:00.7"):
        assert f"  Still at {label} of 0:00.8, {kind}" in text.split("\n"), text


@pytest.mark.parametrize(
    ("length", "labels"),
    [
        (0.3, ["0:00.03", "0:00.11", "0:00.18", "0:00.26"]),
        (1.99999, ["0:00.2", "0:00.7", "0:01.2", "0:01.7"]),
    ],
)
async def test_different_stills_have_different_labels(
    tmp_path: Path, length: float, labels: list[str]
) -> None:
    fake = world()
    frames = max(int(length * 30), 9)
    add_video(fake, 418, files.timed(list(range(frames)), Fraction(30)), duration=length)
    _, text, _, _ = await view(fake, tmp_path, 418)
    for label in labels:
        assert f"  Still at {label} of " in text, text


@pytest.mark.parametrize("seconds", [0.99999, 1.99999])
def test_a_tenth_does_not_drop_its_second(seconds: float) -> None:
    clock = formatting._still_clock(1.999999, (seconds,))
    assert clock(seconds) == f"0:0{round(seconds)}.0"
