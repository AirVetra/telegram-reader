"""Spec 050, the Telethon side: what a message holds as a picture, and the download of one size
with the request the reader already uses (`upload.getFile`). Nothing connects.

@spec: 050-view-picture
"""

from typing import Any
from unittest.mock import MagicMock

import pytest
from telethon.tl import types
from test_reader_attachments import T0, _doc_media, _document, _msg, _readable, _reader, _Stream

from tg_reader.errors import TgError
from tg_reader.telegram.models import PictureSize

CHUNK = 512 * 1024


def photo(*sizes: Any) -> types.Photo:
    return types.Photo(
        id=11, access_hash=22, file_reference=b"ref", date=T0, sizes=list(sizes), dc_id=4
    )


SIZES = (
    types.PhotoStrippedSize("i", b"x"),
    types.PhotoSize("m", 320, 240, 1_000),
    types.PhotoSizeProgressive("y", 1280, 960, [5_000, 90_000, 40_000]),
    types.PhotoCachedSize("s", 90, 60, b"abcd"),
    types.PhotoPathSize("j", b"x"),
)


async def picture_of(msg: Any) -> Any:
    reader, _, _ = _reader([msg])
    facts = await reader.attachment_facts(_readable(), message=msg.id)
    assert facts is not None
    return facts.picture


def document(mime: str, name: str = "p.jpg", *attrs: Any, thumbs: Any = None) -> types.Document:
    found = _document(*attrs, name=name)
    found.mime_type = mime
    found.thumbs = thumbs
    return found


async def test_a_photo_gives_the_sizes_telegram_offers() -> None:
    picture = await picture_of(_msg(media=types.MessageMediaPhoto(photo=photo(*SIZES))))
    assert picture.kind == "photo"
    assert set(picture.sizes) == {
        PictureSize("m", 320, 240, 1_000),
        PictureSize("y", 1280, 960, 90_000),
        PictureSize("s", 90, 60, 4),
    }


@pytest.mark.parametrize(
    "mime, name, kind",
    [
        ("image/jpeg", "a.jpg", "file"),
        ("image/png", "a.png", "file"),
        ("application/octet-stream", "A.JPEG", "file"),
        ("image/webp", "a.webp", "other"),
        ("image/gif", "a.gif", "other"),
        ("image/heic", "a.heic", "other"),
    ],
)
async def test_an_image_sent_as_a_file(mime: str, name: str, kind: str) -> None:
    picture = await picture_of(_msg(media=_doc_media(document(mime, name))))
    assert picture.kind == kind


async def test_a_picture_file_gives_the_copies_telegram_made() -> None:
    thumbs = [types.PhotoSize("m", 320, 240, 1_000)]
    picture = await picture_of(_msg(media=_doc_media(document("image/jpeg", thumbs=thumbs))))
    assert picture.sizes == (PictureSize("m", 320, 240, 1_000),)


@pytest.mark.parametrize(
    "attrs",
    [
        (types.DocumentAttributeSticker("x", types.InputStickerSetEmpty()),),
        (types.DocumentAttributeVideo(duration=1, w=1, h=1),),
        (types.DocumentAttributeAnimated(),),
    ],
    ids=["sticker", "video", "gif"],
)
async def test_stickers_video_and_animations_are_another_type(attrs: tuple[Any, ...]) -> None:
    media = _doc_media(document("image/webp", "a.webp", *attrs))
    assert (await picture_of(_msg(media=media))).kind == "other"


async def test_a_link_preview_is_named_as_such() -> None:
    page = types.WebPage(
        id=1, url="https://e.test", display_url="e.test", hash=0, photo=photo(*SIZES)
    )
    picture = await picture_of(_msg(media=types.MessageMediaWebPage(webpage=page)))
    assert picture.kind == "preview"


@pytest.mark.parametrize(
    "media",
    [
        None,
        types.MessageMediaWebPage(webpage=types.WebPageEmpty(id=1)),
        _doc_media(document("application/pdf", "a.pdf")),
    ],
    ids=["text", "empty preview", "pdf"],
)
async def test_a_message_without_a_picture(media: Any) -> None:
    assert await picture_of(_msg(media=media)) is None


async def test_a_view_once_photo_is_marked_as_a_timer() -> None:
    media = types.MessageMediaPhoto(photo=photo(*SIZES), ttl_seconds=2**31 - 1)
    reader, _, _ = _reader([_msg(media=media)])
    facts = await reader.attachment_facts(_readable(), message=70)
    assert facts is not None and facts.timer


async def _fetch(media: Any, stream: _Stream, size: str, cap: int) -> tuple[Any, MagicMock]:
    reader, _, client = _reader([_msg(media=media)])
    client.iter_download = MagicMock(return_value=stream)
    assert await reader.attachment_facts(_readable(), message=70) is not None
    data = await reader.fetch_picture(_readable(), message=70, size=size, max_bytes=cap)
    return data, client


async def test_one_size_of_a_photo_is_downloaded_from_its_data_centre() -> None:
    stream = _Stream([b"abc", b"def"])
    media = types.MessageMediaPhoto(photo=photo(*SIZES))
    data, client = await _fetch(media, stream, "y", 100)
    assert data == b"abcdef" and stream.closed == 1
    (location,), kwargs = client.iter_download.call_args
    assert location == types.InputPhotoFileLocation(
        id=11, access_hash=22, file_reference=b"ref", thumb_size="y"
    )
    assert kwargs == {"dc_id": 4, "limit": 2, "request_size": CHUNK}


async def test_one_copy_of_a_file_is_downloaded() -> None:
    thumbs = [types.PhotoSize("m", 320, 240, 3)]
    media = _doc_media(document("image/jpeg", thumbs=thumbs))
    _, client = await _fetch(media, _Stream([b"abc"]), "m", 100)
    (location,), kwargs = client.iter_download.call_args
    assert location == types.InputDocumentFileLocation(
        id=1, access_hash=2, file_reference=b"ref", thumb_size="m"
    )
    assert kwargs["dc_id"] == 2


async def test_a_size_larger_than_the_cap_is_not_kept() -> None:
    stream = _Stream([b"a" * 10] * 3)
    media = types.MessageMediaPhoto(photo=photo(*SIZES))
    data, _ = await _fetch(media, stream, "y", 15)
    assert data is None and stream.closed == 1 and stream.yielded == 2


async def test_fetch_picture_needs_the_facts_first() -> None:
    reader, _, _ = _reader([])
    with pytest.raises(TgError):
        await reader.fetch_picture(_readable(), message=70, size="y", max_bytes=1)
