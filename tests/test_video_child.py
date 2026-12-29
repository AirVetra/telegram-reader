"""Spec 078: the stills of a video, made in the reader process. Real subprocesses on small
made-up videos; no network, no account.

@spec: 078-video
"""

import base64
import io
import sys
from fractions import Fraction

import picture_files
import pytest
import video_files as files
from conftest import unix_only
from PIL import Image

from tg_reader import attachment_child, attachment_extract, pictures, video

LIMIT = pictures.MAX_ALL_BYTES


async def stills(
    data: bytes,
    times: tuple[int, ...] | None = None,
    *,
    budget: int = LIMIT,
    seconds: float = 60,
) -> video.Clip:
    return await attachment_child.stills_in_child(data, times, budget, seconds)


def shown(clip: video.Clip) -> list[video.Still]:
    return [s for s in clip.stills if s.picture is not None]


def seconds_of(clip: video.Clip) -> list[int]:
    return [files.second_of(s.picture.data) for s in shown(clip)]  # type: ignore[union-attr]


async def why(data: bytes, times: tuple[int, ...] | None = None) -> str:
    with pytest.raises(video.NotRead) as raised:
        await stills(data, times)
    return raised.value.why


# --- which stills ------------------------------------------------------------------------------


async def test_without_times_four_stills_spread_over_the_video() -> None:
    clip = await stills(files.video(8))
    assert clip.length == pytest.approx(8, abs=0.2)
    assert [s.at for s in clip.stills] == pytest.approx([1, 3, 5, 7], abs=0.15)
    assert seconds_of(clip) == [1, 3, 5, 7]


async def test_the_asked_times() -> None:
    clip = await stills(files.video(8), (0, 2, 4, 5, 6, 7))
    assert seconds_of(clip) == [0, 2, 4, 5, 6, 7]
    assert [s.at for s in clip.stills] == pytest.approx([0, 2, 4, 5, 6, 7], abs=0.15)


# Frames at 0, 10, 20 and 20.1 s: the frame on the screen is the last one at or before a time.
UNEVEN = (0.0, 10.0, 20.0, 20.1)


async def test_a_variable_frame_rate_gives_the_frame_on_the_screen() -> None:
    clip = await stills(files.uneven(UNEVEN), (5, 15, 19))
    assert [s.result for s in clip.stills] == ["shown", "shown", "same"]
    assert [s.at for s in clip.stills] == pytest.approx([0, 10, 10])
    assert seconds_of(clip) == [0, 1]


async def test_without_times_a_variable_frame_rate_gives_what_the_screen_showed() -> None:
    clip = await stills(files.uneven(UNEVEN))  # about 2.5, 7.6, 12.6 and 17.7 s
    assert [s.result for s in clip.stills] == ["shown", "same", "shown", "same"]
    assert [s.at for s in clip.stills] == pytest.approx([0, 0, 10, 10])


async def test_a_time_between_two_frames_of_a_constant_rate() -> None:
    clip = await stills(files.video(4, fps=1), (2,))
    assert [s.at for s in clip.stills] == [2]


async def test_a_time_far_after_the_end_does_not_lose_the_answer() -> None:
    clip = await stills(files.video(8), (5, 700_000))
    assert [(s.wanted, s.result) for s in clip.stills] == [(5, "shown"), (700_000, "after_end")]


def bright_corners(clip: video.Clip) -> list[str]:
    picture = shown(clip)[0].picture
    assert picture is not None
    image = Image.open(io.BytesIO(picture.data)).convert("L")
    right, bottom = image.width - 8, image.height - 8
    places = {"tl": (8, 8), "tr": (right, 8), "bl": (8, bottom), "br": (right, bottom)}
    return [name for name, at in places.items() if image.getpixel(at) > 200]  # type: ignore[operator]


@pytest.mark.parametrize(
    "matrix, corner",
    [
        pytest.param((1, 0, 0, 1), "tl", id="as-stored"),
        pytest.param((-1, 0, 0, 1), "tr", id="mirrored"),
        pytest.param((1, 0, 0, -1), "bl", id="upside-down-mirrored"),
        pytest.param((-1, 0, 0, -1), "br", id="half-turn"),
        pytest.param((0, 1, -1, 0), "tr", id="quarter-clockwise"),
        pytest.param((0, 1, 1, 0), "tl", id="transposed"),
        pytest.param((0, -1, -1, 0), "br", id="anti-transposed"),
    ],
)
async def test_the_matrix_of_the_track_is_applied(
    matrix: tuple[int, int, int, int], corner: str
) -> None:
    data = files.video(1, width=96, height=64, picture="corner")
    assert bright_corners(await stills(files.with_matrix(data, *matrix), (0,))) == [corner]


@pytest.mark.parametrize(
    "aspect, size",
    [
        pytest.param(Fraction(2, 1), (192, 64), id="wide"),
        pytest.param(Fraction(1, 2), (48, 64), id="narrow"),
        pytest.param(Fraction(1000, 1), (96, 64), id="not-believed"),
    ],
)
async def test_pixels_that_are_not_square(aspect: Fraction, size: tuple[int, int]) -> None:
    data = files.video(1, width=96, height=64, aspect=aspect)
    picture = shown(await stills(data, (0,)))[0].picture
    assert picture is not None and (picture.width, picture.height) == size


async def test_the_pixel_shape_of_the_container_comes_first() -> None:
    data = files.video(1, width=96, height=64, aspect=Fraction(2, 1))
    picture = shown(await stills(files.stating_pixel_shape(data, 3, 1), (0,)))[0].picture
    assert picture is not None and (picture.width, picture.height) == (288, 64)


async def test_a_time_after_the_end_has_no_picture_and_the_others_come() -> None:
    clip = await stills(files.video(8), (1, 20))
    assert [s.result for s in clip.stills] == ["shown", "after_end"]


async def test_the_end_itself_gives_the_last_frame() -> None:
    clip = await stills(files.video(8), (8,))
    assert seconds_of(clip) == [7]


async def test_one_frame_is_one_still() -> None:
    clip = await stills(files.video(frames=1))
    assert [s.result for s in clip.stills if s.picture] == ["shown"]
    assert len(shown(clip)) == 1


async def test_a_picture_is_not_shown_twice() -> None:
    clip = await stills(files.video(frames=1, fps=1), (0, 1))
    assert [s.result for s in clip.stills] == ["shown", "same"]


@pytest.mark.parametrize("stated", [0, 36_000])
async def test_a_false_length_in_the_file(stated: int) -> None:
    clip = await stills(files.stating_length(files.video(4), stated))
    assert shown(clip) and seconds_of(clip)[-1] <= 3
    assert all(s.at is None or s.at < 4 for s in clip.stills)


async def test_the_picture_of_an_upright_video_is_upright() -> None:
    data = files.turned(files.video(2, width=96, height=64, picture="left"))
    clip = await stills(data, (0,))
    picture = shown(clip)[0].picture
    assert picture is not None and (picture.width, picture.height) == (64, 96)
    image = Image.open(io.BytesIO(picture.data)).convert("L")
    assert image.getpixel((32, 10)) > 200 and image.getpixel((32, 85)) < 50


@pytest.mark.parametrize("codec", ["libx265", "libx264"])
async def test_h264_and_hevc_are_opened(codec: str) -> None:
    assert seconds_of(await stills(files.video(2, codec=codec), (1,))) == [1]


async def test_a_long_side_over_1280_is_made_smaller() -> None:
    clip = await stills(files.video(1, width=1920, height=1088, fps=2), (0,))
    picture = shown(clip)[0].picture
    assert picture is not None and max(picture.width, picture.height) == 1280


async def test_the_picture_limit_holds_for_detail_rich_frames() -> None:
    data = files.video(3, width=1920, height=1080, fps=3, picture="noise")
    clip = await stills(data, (0, 0, 1, 1, 2, 2))
    six = await stills(files.video(6, width=1280, height=1280, fps=2, picture="noise"),
                       (0, 1, 2, 3, 4, 5))  # fmt: skip
    assert len(shown(six)) == 6
    for result in (clip, six):
        assert sum(len(s.picture.data) for s in shown(result)) <= LIMIT  # type: ignore[union-attr]
    assert any(s.smaller for s in six.stills)


async def test_a_budget_too_small_for_a_still_says_so() -> None:
    clip = await stills(files.video(2, picture="noise", width=640, height=480), (0,), budget=100)
    assert [s.result for s in clip.stills] == ["shared"]


# --- broken and hostile files ------------------------------------------------------------------


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(files.video(8)[: len(files.video(8)) // 2], id="cut-index"),
        pytest.param(b"\0\0\0\x18ftypisom" + bytes(range(256)) * 100, id="noise"),
        pytest.param(b"#EXTM3U\n#EXTINF:1,\nfile:///etc/hosts\n", id="playlist"),
        pytest.param(b"", id="empty"),
    ],
)
async def test_a_broken_file(data: bytes) -> None:
    assert await why(data) == "damaged"


@pytest.mark.parametrize("codec", ["mpeg4", "libvpx-vp9"])
async def test_a_codec_that_is_not_allowed(codec: str) -> None:
    assert await why(files.video(1, codec=codec)) == "codec"


async def test_a_file_with_no_video_picture() -> None:
    assert await why(files.sound_only()) == "no_video"


async def test_a_false_picture_size_in_the_file_does_not_matter() -> None:
    clip = await stills(files.stating_size(files.video(1), 16_000, 16_000), (0,))
    picture = shown(clip)[0].picture
    # The width of a pixel then follows from the stated size, as FFmpeg works it out (4:3).
    assert picture is not None and (picture.width, picture.height) == (85, 48)


async def test_a_picture_that_is_huge_inside() -> None:
    data = files.video(width=8192, height=8192, frames=1, fps=1)
    assert await why(files.stating_size(data, 64, 48)) in ("huge", "damaged")


async def test_many_streams_are_refused() -> None:
    assert await why(files.video(1, streams=20)) in ("damaged", "too_big")


@unix_only
async def test_a_child_that_takes_too_much_memory_is_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hog = "import sys,time\nsys.stdin.buffer.read()\nheld=b'x'*(300*1024*1024)\ntime.sleep(30)"
    monkeypatch.setattr(attachment_child, "_argv", lambda: [sys.executable, "-c", hog])
    monkeypatch.setattr(attachment_child, "DRAW_MEMORY", 100 * 1024 * 1024)
    with pytest.raises(attachment_extract.TooBigOpened):
        await stills(b"x", seconds=20)


async def test_a_child_that_runs_too_long_is_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    slow = "import sys,time\nsys.stdin.buffer.read()\ntime.sleep(60)"
    monkeypatch.setattr(attachment_child, "_argv", lambda: [sys.executable, "-c", slow])
    with pytest.raises(TimeoutError):
        await stills(b"x", seconds=1)


async def test_a_child_that_stops_after_one_still_keeps_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jpeg = base64.b64encode(picture_files.jpeg(64, 48)).decode()
    script = (
        "import sys,json,time\nsys.stdin.buffer.read()\n"
        "print(json.dumps({'ok': True, 'length': 8, 'count': 2}))\n"
        f"print(json.dumps({{'wanted': 1, 'result': 'shown', 'at': 1, 'jpeg': '{jpeg}', "
        "'smaller': False}), flush=True)\ntime.sleep(60)"
    )
    monkeypatch.setattr(attachment_child, "_argv", lambda: [sys.executable, "-c", script])
    clip = await stills(b"x", (1, 2), seconds=10)
    assert [s.result for s in clip.stills] == ["shown", "time"]


def dying_child(dies_at: int, answers: str) -> str:
    """A scripted child: it gives `answers` for each asked time and dies at `dies_at`."""
    jpeg = base64.b64encode(picture_files.jpeg(64, 48)).decode()
    return (
        "import sys,json\n"
        "times = json.loads(sys.stdin.buffer.readline().split()[2])\n"
        "sys.stdin.buffer.read()\n"
        "print(json.dumps({'ok': True, 'length': 8, 'count': len(times)}), flush=True)\n"
        "for second in times:\n"
        f"    if second in {dies_at}: sys.exit(1)\n"
        f"    line = {answers}\n"
        f"    if line['result'] == 'shown': line.update(jpeg='{jpeg}', smaller=False)\n"
        "    print(json.dumps(line), flush=True)\n"
    )


SHOWN = "{'wanted': second, 'result': 'shown', 'at': second}"


async def run_child(
    monkeypatch: pytest.MonkeyPatch, script: str, times: tuple[int, ...]
) -> video.Clip:
    monkeypatch.setattr(attachment_child, "_argv", lambda: [sys.executable, "-c", script])
    return await stills(b"x", times)


async def test_after_a_crash_a_new_child_makes_the_other_stills(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clip = await run_child(monkeypatch, dying_child((2,), SHOWN), (1, 2, 3))
    assert [s.result for s in clip.stills] == ["shown", "not_drawn", "shown"]


async def test_times_past_the_end_are_after_the_end_also_after_crashes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clip = await run_child(monkeypatch, dying_child((2, 3, 20), SHOWN), (1, 2, 3, 20))
    assert [s.result for s in clip.stills] == ["shown", "not_drawn", "not_drawn", "after_end"]


async def test_a_new_child_does_not_show_a_picture_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = "{'wanted': second, 'result': 'shown', 'at': 1}"
    clip = await run_child(monkeypatch, dying_child((2,), first), (1, 2, 3))
    assert [(s.result, s.at) for s in clip.stills] == [
        ("shown", 1),
        ("not_drawn", None),
        ("same", 1),
    ]


@pytest.mark.parametrize("why, result", [("too_big", "too_large"), ("damaged", "not_drawn")])
async def test_a_new_child_that_cannot_open_the_file_keeps_the_stills_made(
    monkeypatch: pytest.MonkeyPatch, why: str, result: str
) -> None:
    script = dying_child((2,), SHOWN).replace(
        "sys.stdin.buffer.read()\n",
        "sys.stdin.buffer.read()\n"
        f"if times[0] != 1: print(json.dumps({{'ok': False, 'why': '{why}'}})); sys.exit()\n",
    )
    clip = await run_child(monkeypatch, script, (1, 2, 3))
    assert [s.result for s in clip.stills] == ["shown", "not_drawn", result]


async def test_an_answer_for_another_time_is_damaged(monkeypatch: pytest.MonkeyPatch) -> None:
    other = "{'wanted': second + 1, 'result': 'shown', 'at': second}"
    with pytest.raises(video.NotRead):
        await run_child(monkeypatch, dying_child((99,), other), (1,))


@pytest.mark.parametrize(
    "line",
    [
        "not json",
        '{"ok": true, "length": -1, "count": 1}',
        '{"ok": true, "length": 1, "count": 99}',
        '{"ok": true, "length": NaN, "count": 1}',
        '{"ok": false, "why": "other"}',
    ],
)
async def test_a_first_line_of_the_wrong_form_is_damaged(
    monkeypatch: pytest.MonkeyPatch, line: str
) -> None:
    script = f"import sys\nsys.stdin.buffer.read()\nprint({line!r})"
    monkeypatch.setattr(attachment_child, "_argv", lambda: [sys.executable, "-c", script])
    assert await why(b"x") == "damaged"
