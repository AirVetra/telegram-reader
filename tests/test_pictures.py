"""Spec 050, technical spec 2.3: the strict JPEG and PNG parser, and the size choice. Synthetic
pictures only.

@spec: 050-view-picture
"""

import contextlib
import shutil
import struct
import subprocess
import time
import zlib
from pathlib import Path

import pytest
from picture_files import (
    MARKS,
    PNG_START,
    chunk,
    jpeg,
    jpeg_metadata,
    png,
    png_metadata,
    segment,
)

from tg_reader import pictures
from tg_reader.telegram.models import PictureSize


def _sips(tmp_path: Path, name: str, data: bytes) -> str:
    path = tmp_path / name
    path.write_bytes(data)
    done = subprocess.run(  # noqa: S603 - fixed arguments
        ["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout


@pytest.mark.parametrize("build", [jpeg, png])
def test_type_and_size_come_from_the_header(build) -> None:
    cleaned = pictures.clean(build(40, 24))
    assert cleaned.mime == ("image/jpeg" if build is jpeg else "image/png")
    assert (cleaned.width, cleaned.height) == (40, 24)


@pytest.mark.parametrize(
    "data",
    [jpeg(40, 24, extra=jpeg_metadata()), png(40, 24, extra=png_metadata())],
    ids=["jpeg", "png"],
)
def test_metadata_is_never_passed_on(data: bytes) -> None:
    assert all(mark in data for mark in (MARKS[1], MARKS[2]))
    out = pictures.clean(data).data
    assert not any(mark in out for mark in MARKS)
    for name in (b"Exif", b"JFIF", b"ICC_PROFILE", b"xap", b"tEXt", b"eXIf", b"iCCP", b"tIME"):
        assert name not in out


@pytest.mark.parametrize("build", [jpeg, png])
def test_bytes_after_the_end_are_dropped(build) -> None:
    out = pictures.clean(build(trailing=MARKS[0])).data
    assert MARKS[0] not in out
    assert out == pictures.clean(build()).data


def test_a_comment_between_the_scans_is_dropped_and_scans_are_kept() -> None:
    plain = jpeg(16, 8)
    scan = plain[plain.index(b"\xff\xda") : -2]
    two = plain[:-2] + segment(0xFE, MARKS[2]) + scan + b"\xff\xd9"
    assert pictures.clean(two).data == plain[:-2] + scan + b"\xff\xd9"


def test_the_colour_marker_of_adobe_is_kept_only_in_its_fixed_form() -> None:
    adobe = segment(0xEE, b"Adobe\0\x64\0\0\0\0\x01")
    assert adobe in pictures.clean(jpeg(extra=adobe)).data
    longer = segment(0xEE, b"Adobe\0\x64\0\0\0\0\x01" + MARKS[2])
    assert MARKS[2] not in pictures.clean(jpeg(extra=longer)).data


def test_restart_markers_and_stuffed_bytes_stay_in_the_scan() -> None:
    data = jpeg()[:-2] + b"\xff\x00\xff\xd0\x00" + b"\xff\xd9"
    assert pictures.clean(data).data == data


_GOOD_PNG = png()
_BAD = {
    "empty": b"",
    "not an image": b"GIF89a" + b"\0" * 20,
    "jpeg cut in a segment": jpeg()[:20],
    "jpeg without end": jpeg()[:-2],
    "jpeg without a scan": b"\xff\xd8\xff\xd9",
    "jpeg unknown marker": jpeg(extra=segment(0xF7, b"x")),
    "jpeg arithmetic coding": jpeg(extra=segment(0xC9, b"\x08\0\x08\0\x08\x01\x01\x11\0")),
    "jpeg padded table": jpeg(extra=segment(0xDB, b"\0" + b"\x01" * 64 + MARKS[2])),
    "jpeg padded frame": jpeg().replace(b"\xff\xc0\x00\x0b", b"\xff\xc0\x00\x0d", 1),
    "jpeg short segment length": b"\xff\xd8\xff\xfe\x00\x01",
    "jpeg zero width": jpeg(0, 8),
    "jpeg too many segments": jpeg(extra=segment(0xFE, b"") * 2000),
    "png bad crc": _GOOD_PNG.replace(b"IDAT", b"IDAT\x01", 1),
    "png cut": _GOOD_PNG[:-6],
    "png no header": PNG_START + chunk(b"IEND", b""),
    "png unknown critical chunk": png(extra=chunk(b"ABCD", b"x")),
    "png bad chunk name": png(extra=chunk(b"a1cd", b"x")),
    "png zero height": png(8, 0),
    "png no data": PNG_START + _GOOD_PNG[8:33] + chunk(b"IEND", b""),
    "png long length": PNG_START + b"\xff\xff\xff\xff" + b"IHDR" + b"\0" * 20,
}


@pytest.mark.parametrize("data", _BAD.values(), ids=_BAD.keys())
def test_a_file_whose_structure_is_not_as_expected_is_refused(data: bytes) -> None:
    with pytest.raises(pictures.BadStructure):
        pictures.clean(data)


def test_random_damage_never_raises_anything_else() -> None:
    for good in (jpeg(extra=jpeg_metadata()), png(extra=png_metadata())):
        for at in range(len(good)):
            for data in (good[:at], good[:at] + b"\xff" + good[at + 1 :]):
                with contextlib.suppress(pictures.BadStructure):
                    pictures.clean(data)


@pytest.mark.skipif(shutil.which("sips") is None, reason="macOS only")
@pytest.mark.parametrize(
    "name, data",
    [
        ("a.jpg", jpeg(40, 24, extra=jpeg_metadata())),
        ("a.png", png(40, 24, extra=png_metadata())),
    ],
)
def test_the_cleaned_picture_opens_on_macos(tmp_path: Path, name: str, data: bytes) -> None:
    said = _sips(tmp_path, name, pictures.clean(data).data)
    assert "pixelWidth: 40" in said and "pixelHeight: 24" in said


# --- the size choice -------------------------------------------------------------------------


def _size(key: str, width: int, height: int, size: int) -> PictureSize:
    return PictureSize(key, width, height, size)


SIZES = (
    _size("m", 320, 240, 20_000),
    _size("x", 800, 600, 80_000),
    _size("y", 1280, 960, 200_000),
    _size("w", 2560, 1920, 700_000),
)


def test_the_largest_size_up_to_1600_that_fits_comes_first() -> None:
    assert [s.key for s in pictures.usable_sizes(SIZES, 600_000)] == ["y", "x", "m"]
    assert [s.key for s in pictures.usable_sizes(SIZES, 100_000)] == ["x", "m"]
    assert pictures.usable_sizes(SIZES, 10) == []


def test_1600_is_still_used_and_1601_is_not() -> None:
    sizes = (_size("a", 1600, 900, 5), _size("b", 900, 1601, 5))
    assert [s.key for s in pictures.usable_sizes(sizes, 10)] == ["a"]


def test_the_budget_of_a_picture_is_an_equal_share_of_what_is_left() -> None:
    assert pictures.share(600_000, 3) == 200_000
    assert pictures.share(500_000, 2) == 250_000
    assert pictures.share(600_000, 1) == 600_000


def test_the_whole_answer_stays_under_the_size_that_the_apps_take() -> None:
    assert pictures.MAX_ALL_BYTES * 4 / 3 + 40_000 < 1_000_000


# --- files that nothing can open, and free text in the palette parts -----------------------------


def _png(colour: int, depth: int, *parts: bytes, width: int = 8, height: int = 8) -> bytes:
    """A PNG of one colour type with the given chunks between the header and the end."""
    head = struct.pack(">IIBBBBB", width, height, depth, colour, 0, 0, 0)
    return PNG_START + chunk(b"IHDR", head) + b"".join(parts) + chunk(b"IEND", b"")


def _data(colour: int, depth: int, width: int = 8, height: int = 8) -> bytes:
    bits = width * {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[colour] * depth
    return (b"\0" + b"\0" * ((bits + 7) // 8)) * height


def _idat(raw: bytes) -> bytes:
    return chunk(b"IDAT", zlib.compress(raw))


PALETTE = chunk(b"PLTE", bytes(range(12)))  # four colours
TEXT = b"SECRET-GPS-48.8584N!" * 3


@pytest.mark.parametrize(
    "colour, depth", [(0, 1), (0, 16), (2, 8), (2, 16), (3, 2), (4, 8), (6, 16)]
)
def test_every_colour_type_with_the_right_data_passes(colour: int, depth: int) -> None:
    parts = [PALETTE] if colour == 3 else []
    data = _png(colour, depth, *parts, _idat(_data(colour, depth)))
    assert pictures.clean(data).data == data


@pytest.mark.parametrize("width, height", [(1, 1), (5, 3), (8, 8), (33, 17)])
def test_an_interlaced_png_has_the_data_of_its_seven_passes(width: int, height: int) -> None:
    raw = b""
    for x, y, dx, dy in ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4)) + (
        (0, 2, 2, 4),
        (1, 0, 2, 2),
        (0, 1, 1, 2),
    ):
        columns, rows = len(range(x, width, dx)), len(range(y, height, dy))
        if columns and rows:
            raw += (b"\0" + b"\x07" * columns) * rows
    head = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 1)
    data = PNG_START + chunk(b"IHDR", head) + _idat(raw) + chunk(b"IEND", b"")
    assert pictures.clean(data).data == data


def test_data_split_over_several_chunks_passes() -> None:
    packed = zlib.compress(_data(2, 8))
    parts = [chunk(b"IDAT", packed[:5]), chunk(b"IDAT", b""), chunk(b"IDAT", packed[5:])]
    data = _png(2, 8, *parts)
    assert pictures.clean(data).data == data


_RGB = _data(2, 8)
_UNOPENABLE = {
    "indexed without a palette": _png(3, 8, _idat(_data(3, 8))),
    "indexed with the palette after the data": _png(3, 2, _idat(_data(3, 2)), PALETTE),
    "a palette longer than the depth allows": _png(3, 1, PALETTE, _idat(_data(3, 1))),
    "empty data": _png(2, 8, chunk(b"IDAT", b"")),
    "garbage data": _png(2, 8, chunk(b"IDAT", b"garbage")),
    "data cut": _png(2, 8, chunk(b"IDAT", zlib.compress(_RGB)[:-6])),
    "too few rows": _png(2, 8, _idat(_RGB[:-25])),
    "too many rows": _png(2, 8, _idat(_RGB + _RGB[:25])),
    "bytes after the data in the chunk": _png(2, 8, chunk(b"IDAT", zlib.compress(_RGB) + TEXT)),
    "bytes after the data in a chunk of their own": _png(2, 8, _idat(_RGB), chunk(b"IDAT", TEXT)),
    "jpeg without quantization table": jpeg().replace(segment(0xDB, b"\0" + b"\x01" * 64), b""),
    "jpeg without huffman tables": b"".join(jpeg().split(b"\xff\xc4")[:1])
    + jpeg()[jpeg().index(b"\xff\xda") :],
}


@pytest.mark.parametrize("data", _UNOPENABLE.values(), ids=_UNOPENABLE.keys())
def test_a_file_that_nothing_can_open_is_refused(data: bytes) -> None:
    with pytest.raises(pictures.BadStructure):
        pictures.clean(data)


def test_a_bomb_is_refused_fast() -> None:
    bomb = chunk(b"IDAT", zlib.compress(b"\0" * 200_000_000, 9))
    started = time.monotonic()
    with pytest.raises(pictures.BadStructure):
        pictures.clean(_png(2, 8, bomb))
    assert time.monotonic() - started < 1.0


def test_the_data_of_a_picture_too_large_to_show_is_not_opened() -> None:
    """It is never passed on (the service takes Telegram's smaller copy), so a huge stated size
    costs nothing."""
    data = _png(6, 16, chunk(b"IDAT", b"garbage"), width=100_000, height=100_000)
    assert pictures.clean(data).width == 100_000


@pytest.mark.parametrize(
    "colour, parts",
    [
        (0, [chunk(b"tRNS", TEXT)]),
        (2, [chunk(b"tRNS", TEXT)]),
        (3, [PALETTE, chunk(b"tRNS", b"\0" * 5)]),
        (3, [chunk(b"tRNS", b"\0"), PALETTE]),
        (4, [chunk(b"tRNS", b"\0\0")]),
        (6, [chunk(b"tRNS", b"\0\0")]),
        (0, [PALETTE]),
        (4, [PALETTE]),
    ],
    ids=["grey", "rgb", "indexed", "before palette", "grey alpha", "rgba", "plte 0", "plte 4"],
)
def test_palette_parts_of_a_wrong_size_or_type_are_refused(colour: int, parts: list[bytes]) -> None:
    with pytest.raises(pictures.BadStructure):
        pictures.clean(_png(colour, 8, *parts, _idat(_data(colour, 8))))


@pytest.mark.parametrize(
    "colour, part",
    [(0, b"\0\x01"), (2, b"\0\x01\0\x02\0\x03"), (3, b"\0\x80\xff\x10")],
    ids=["grey", "rgb", "indexed"],
)
def test_transparency_of_the_right_size_is_kept(colour: int, part: bytes) -> None:
    before = [PALETTE] if colour == 3 else []
    data = _png(colour, 8, *before, chunk(b"tRNS", part), _idat(_data(colour, 8)))
    assert pictures.clean(data).data == data


@pytest.mark.parametrize("colour", [2, 6])
def test_the_suggested_palette_of_a_colour_picture_is_dropped(colour: int) -> None:
    data = _png(colour, 8, chunk(b"PLTE", TEXT), _idat(_data(colour, 8)))
    cleaned = pictures.clean(data).data
    assert TEXT not in cleaned and b"PLTE" not in cleaned


def test_a_wrong_checksum_alone_refuses_the_file() -> None:
    good = png()
    end_of_header = 8 + 8 + 13
    damaged = good[: end_of_header + 3] + bytes([good[end_of_header + 3] ^ 1])
    damaged += good[end_of_header + 4 :]
    with pytest.raises(pictures.BadStructure, match="checksum"):
        pictures.clean(damaged)
