"""Spec 047: what is looked at before a file from outside is given to FFmpeg. No packages."""

import pytest
from hostile_files import (
    box,
    chunked,
    cmov_movie,
    full,
    id3,
    movie,
    movie_with_a_handler_in_minf,
    movie_with_many_runs,
    movie_with_many_tag_values,
    movie_with_overlapped_tables,
    movie_with_tables_in_a_tag,
    tables,
    title_frame,
    two_tracks,
    u32,
    video_movie,
    wav_with_a_hidden_tag_chunk,
)

from tg_reader import voice, voice_check

ADTS = b"\xff\xf1" + bytes(60)
FLAC = b"fLaC" + b"\x80\x00\x00\x22" + bytes(34) + b"sound"


def refused(data: bytes) -> None:
    with pytest.raises(voice.Unreadable):
        voice_check.prepare(data)


# --- ID3 ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "demuxer"),
    [(ADTS, "aac"), (FLAC, "flac"), (b"\xff\xfbframes", "mp3"), (bytes(20) + b"\xff\xfb", "mp3")],
    ids=["aac", "flac", "mp3", "mp3-after-padding"],
)
def test_tags_in_front_are_cut_off_and_the_bytes_after_them_count(
    body: bytes, demuxer: str
) -> None:
    tags = id3(title_frame()) + id3(title_frame(), version=3)
    assert voice_check.prepare(tags + body) == (body, demuxer)


def test_a_tag_with_a_footer_is_cut_off_with_it() -> None:
    tag = b"ID3\x04\x00\x10\x00\x00\x00\x05" + bytes(5) + b"3DI" + bytes(7)
    assert voice_check.prepare(tag + ADTS) == (ADTS, "aac")


@pytest.mark.parametrize(
    "data",
    [
        b"ID3\x04\x00\x00\x00\x00\x7f\x7f" + ADTS,  # longer than the file
        b"ID3\x04\x00\x00\x00\x00\x00\x80" + ADTS,  # not a length
        b"ID3\x04",
        id3(title_frame()) * (voice_check.MAX_TAGS + 1) + ADTS,
    ],
    ids=["too-long", "bad-length", "cut-header", "too-many"],
)
def test_a_tag_that_lies_is_refused(data: bytes) -> None:
    refused(data)


@pytest.mark.parametrize("start", [b"\xff\xfb", b"\xff\xf1"], ids=["mp3", "aac"])
def test_a_tag_in_the_middle_of_a_stream_is_cut_out(start: bytes) -> None:
    sound = start + bytes(40)
    got, _ = voice_check.prepare(sound + id3(title_frame()) * 3 + sound + id3(title_frame()))
    assert got == sound + sound


# Bytes that look like the start of a tag, by chance or by intent. None is followed, after the
# length it states, by a frame, a tag or the end of the file.
NOT_A_TAG = {
    "version": b"ID3\x91\x20\x55\x35\x12\x44\x08",
    "revision": b"ID3\x04\x07\x00\x00\x00\x00\x05",
    "too-long": b"ID3\x04\x00\x00\x00\x00\x7f\x7f",
    "into-the-sound": b"ID3\x04\x00\x00\x00\x00\x00\x05",
}


@pytest.mark.parametrize("header", list(NOT_A_TAG.values()), ids=list(NOT_A_TAG))
@pytest.mark.parametrize("start", [b"\xff\xfb", b"\xff\xf1"], ids=["mp3", "aac"])
def test_a_chance_tag_in_a_stream_cuts_nothing(start: bytes, header: bytes) -> None:
    data = start + bytes(40) + header + bytes(40) + start + bytes(40)
    got, _ = voice_check.prepare(data)
    assert got == data.replace(b"ID3", bytes(3))


@pytest.mark.parametrize(
    "after", [b"", b"\xff\xfb" + bytes(9), b"TAG" + bytes(125)], ids=["end", "frame", "old-tag"]
)
def test_a_tag_that_ends_where_it_says_is_cut_out(after: bytes) -> None:
    sound = b"\xff\xfb" + bytes(40)
    assert voice_check.prepare(sound + id3(title_frame()) + after)[0] == sound + after


@pytest.mark.parametrize(
    "data",
    [
        b"OggS" + bytes(40) + id3(title_frame()) + bytes(40),
        FLAC + id3(title_frame()),
        movie(*tables(10)) + box(b"mdat", id3(title_frame())),
        b"#!AMR\n" + id3(title_frame()),
    ],
    ids=["ogg", "flac", "mp4", "amr"],
)
def test_where_ffmpeg_reads_no_tags_the_bytes_stay(data: bytes) -> None:
    """These readers look for ID3 only at the very start; a wipe would damage the sound."""
    assert voice_check.prepare(data)[0] == data


# --- MP4 ---------------------------------------------------------------------------------------


def test_an_honest_movie_passes_unchanged() -> None:
    data = movie(*tables(100))
    assert voice_check.prepare(data) == (data, "mp4")


def test_uncompressed_sound_may_have_many_samples() -> None:
    """One sample per tick and one size: FFmpeg reads it by chunks."""
    data = movie(*tables(3_000_000, delta=1, size=2), pad=6_000_100)
    assert voice_check.prepare(data)[1] == "mp4"


@pytest.mark.parametrize(
    "data",
    [
        cmov_movie(1024),
        movie(*tables(25_000_000)),  # more samples than the file has bytes
        movie(*tables(15_000_000), pad=16_000_000),  # fits the file, too many to index
        movie(*tables(1_000_000), tracks=4, pad=4_000_100),  # each passes, the sum does not
        movie(*tables(3_000_000_000, delta=1)),
        movie(*tables(10, per_chunk=4_000_000_000)),
        movie(full(b"stsz", u32(0, 1_000_000))),  # a table that is not there
        movie(full(b"stts", u32(1_000_000))),
        movie(full(b"stts", u32(1, 4_000_000_000, 1024))),
        movie(full(b"ctts", u32(1, 4_000_000_000, 0))),
        movie(full(b"stco", u32(1_000_000))),
        movie(full(b"co64", u32(1_000_000))),
        movie(full(b"stss", u32(1_000_000))),
        movie(full(b"stps", u32(1_000_000))),
        movie(full(b"stsc", u32(1_000_000))),
        movie(full(b"stz2", u32(16, 1_000_000))),
        movie(full(b"elst", u32(1_000_000))),
        movie(full(b"sbgp", u32(0, 1_000_000))),
        movie(full(b"sgpd", u32(0, 1_000_000))),
        movie(extra=box(b"moof", box(b"traf", full(b"trun", u32(4_000_000_000))))),
        movie(extra=box(b"moof", box(b"traf", full(b"trun", u32(1_000_000), 0x200)))),
        movie(extra=full(b"keys", u32(1_000_000))),
        movie(extra=box(b"meta", bytes(4) + full(b"iinf", u32(1_000_000)))),
        movie(extra=box(b"free", box(b"moov", full(b"stco", u32(1_000_000))))),
        movie(extra=box(b"xxxx", box(b"yyyy", full(b"stco", u32(1_000_000))))),
        movie(extra=u32(1) + b"stco" + u32(0, 24, 0, 1_000_000)),  # a 64-bit size
        movie(extra=u32(0) + b"stco" + u32(0, 1_000_000)),  # "to the end"
        movie(extra=u32(0xFFFF_FFFF) + b"stco" + u32(0, 1_000_000)),  # past the end
        movie(extra=u32(12) + b"stco" + u32(0, 1_000_000)),  # the count is outside the box
        box(b"ftyp", b"isom\0\0\0\0") + u32(4) + b"mdat",
        # FFmpeg reads tables that stand in the list of tags too; only the values are text.
        movie(extra=box(b"udta", box(b"meta", bytes(4) + box(b"ilst", full(b"stco", u32(10**6)))))),
        movie(extra=box(b"udta", box(b"ilst", box(b"\xa9nam", full(b"stco", u32(10**6)))))),
        movie(extra=full(b"pssh", bytes(16) + u32(10**6))),
    ],
    ids=[
        "cmov",
        "stsz-lies",
        "stsz-fits-the-file",
        "stsz-sum-of-tracks",
        "stsz-by-chunks-lies",
        "stsc-samples",
        "stsz-no-table",
        "stts-no-table",
        "stts-samples",
        "ctts-samples",
        "stco",
        "co64",
        "stss",
        "stps",
        "stsc",
        "stz2",
        "elst",
        "sbgp",
        "sgpd",
        "trun-no-table",
        "trun-table",
        "keys",
        "iinf",
        "inside-free",
        "inside-unknown",
        "size-64",
        "size-0",
        "size-past-the-end",
        "size-too-small",
        "top-box-size-4",
        "inside-tag-list",
        "inside-a-tag",
        "pssh",
    ],
)
def test_a_movie_that_lies_is_refused(data: bytes) -> None:
    refused(data)


@pytest.mark.parametrize(
    "data",
    [
        movie_with_overlapped_tables(10_000_000),
        video_movie(3_000_000),
        movie_with_tables_in_a_tag(10),
        movie(*tables(10), extra=box(b"iacb", bytes(16))),
        two_tracks(chunked(1, 13_000, 13_000), chunked(1, 3_000_000, 300)),
    ],
    ids=[
        "overlapped-names",
        "video-by-chunks",
        "tables-in-a-tag",
        "iamf",
        "second-track-lies",
    ],
)
def test_the_second_review_movies_are_refused(data: bytes) -> None:
    refused(data)


@pytest.mark.parametrize(
    "data",
    [movie_with_many_runs(200_000), movie_with_many_tag_values(200_000)],
    ids=["many-runs", "many-tag-values"],
)
def test_many_small_entries_that_tell_no_lie_pass(data: bytes) -> None:
    """Their cost to the checker is measured in `test_voice_hostile.py`."""
    assert voice_check.prepare(data)[1] == "mp4"


def test_each_track_is_counted_with_its_own_chunks() -> None:
    data = two_tracks(chunked(1, 13_000, 13_000), chunked(300, 1, 300))
    assert voice_check.prepare(data)[1] == "mp4"


def test_words_in_the_tags_and_bytes_in_the_sound_are_not_tables() -> None:
    words = b"the keys, a trun, my stco and the elst"
    ilst = box(b"ilst", box(b"\xa9nam", full(b"data", words, 1)))
    extra = box(b"udta", box(b"meta", bytes(4) + ilst))
    sound = bytes(50) + full(b"stco", u32(1_000_000))
    data = movie(*tables(10), extra=extra) + box(b"mdat", sound)
    assert voice_check.prepare(data)[1] == "mp4"


# --- FLAC and WAV ------------------------------------------------------------------------------


def test_a_flac_block_longer_than_the_file_is_refused() -> None:
    refused(b"fLaC" + b"\x00\x00\x00\x22" + bytes(34) + b"\x83\xff\xff\xff" + bytes(20))


def wav(*chunks: tuple[bytes, bytes]) -> bytes:
    body = b"WAVE"
    for kind, data in chunks:
        body += kind + len(data).to_bytes(4, "little") + data + bytes(len(data) % 2)
    return b"RIFF" + len(body).to_bytes(4, "little") + body


def test_a_wav_file_with_more_cues_than_it_holds_is_refused() -> None:
    cue = (10_000_000).to_bytes(4, "little") + bytes(24)
    refused(wav((b"fmt ", bytes(16)), (b"data", bytes(9)), (b"cue ", cue)))


def test_a_wav_file_with_honest_cues_and_an_id3_chunk_passes() -> None:
    cue = (1).to_bytes(4, "little") + bytes(24)
    data = wav((b"fmt ", bytes(16)), (b"cue ", cue), (b"id3 ", id3(title_frame())))
    got, demuxer = voice_check.prepare(data)
    assert demuxer == "wav" and b"ID3" not in got and len(got) == len(data)


def test_in_a_wav_file_every_tag_is_wiped() -> None:
    data = wav_with_a_hidden_tag_chunk(id3(title_frame()), bytes(8))
    assert b"ID3" not in voice_check.prepare(data)[0]


# --- the third check ---------------------------------------------------------------------------


@pytest.mark.parametrize("handler", [b"vide", b"m1a ", b"subp", b"clcp"])
def test_another_media_handler_anywhere_in_the_track_ends_the_exception(handler: bytes) -> None:
    data = movie(*tables(3_000_000, delta=1, size=2), pad=6_000_100)
    refused(movie_with_a_handler_in_minf(data, handler))


@pytest.mark.parametrize("handler", [b"url ", b"alis"])
def test_the_data_handlers_of_quicktime_keep_the_exception(handler: bytes) -> None:
    data = movie(*tables(3_000_000, delta=1, size=2), pad=6_000_100)
    assert voice_check.prepare(movie_with_a_handler_in_minf(data, handler))[1] == "mp4"


def test_the_skipped_parts_of_the_top_level_are_bounded_too() -> None:
    refused(movie(*tables(10)) + box(b"mdat", b"x") * (voice_check.MAX_TABLES + 1))


def test_empty_sound_boxes_are_not_kept() -> None:
    data = movie(*tables(10)) + box(b"mdat") * (voice_check.MAX_TABLES + 1)
    assert voice_check.prepare(data)[1] == "mp4"


def test_what_is_not_sound_is_refused() -> None:
    refused(b"#EXTM3U\nhttp://example.invalid/x")
    refused(b"")


def test_odd_bytes_among_the_tags_do_not_refuse_a_file() -> None:
    extra = box(b"udta", u32(5) + b"odd bytes here")
    assert voice_check.prepare(movie(*tables(10), extra=extra))[1] == "mp4"


# --- spec 051: zeros in front of an MP3 ----------------------------------------------------------

FRAME = b"\xff\xfb" + bytes(40)


@pytest.mark.parametrize("zeros", [1, 2000, voice_check.MAX_LEADING_ZEROS])
def test_zeros_before_the_first_mp3_frame_are_cut_off(zeros: int) -> None:
    assert voice_check.prepare(bytes(zeros) + FRAME) == (FRAME, "mp3")


@pytest.mark.parametrize(
    "data",
    [
        bytes(voice_check.MAX_LEADING_ZEROS + 1) + FRAME,
        bytes(20 * 1024 * 1024),
        bytes(100),
        bytes(100) + b"\xff",
        bytes(100) + b"junk" + FRAME,
        bytes(100) + ADTS,
        bytes(100) + FLAC,
        bytes(100) + b"OggS" + bytes(40),
        bytes(100) + b"RIFF\x00\x00\x00\x00WAVE",
        bytes(100) + id3(title_frame()) + FRAME,
    ],
    ids=["too-many", "only-zeros-large", "only-zeros", "half-a-frame", "junk", "aac", "flac"]
    + ["ogg", "wav", "tag"],
)
def test_nothing_else_is_accepted_after_zeros(data: bytes) -> None:
    refused(data)


def test_a_stream_after_zeros_is_still_cleared_of_tags() -> None:
    data = bytes(100) + FRAME + id3(title_frame()) + FRAME
    assert voice_check.prepare(data) == (FRAME + FRAME, "mp3")
