"""Reader units for spec 023: `attachment_facts`, `fetch_file` and `ChatInfo.protected`
(technical spec 2.2, 4.1). Telethon objects are built offline; the client is a stub.
No network, synthetic messages only.
"""

import datetime
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from fakes import FakeTelegram
from history_stub import iter_messages_stub
from telethon import errors, utils
from telethon.tl import types
from telethon.tl.custom import Message as CustomMessage

from tg_reader.access import Access, Readable, parse
from tg_reader.errors import FloodWait, SessionEnded, TgError
from tg_reader.telegram.models import ChatInfo, ChatKind
from tg_reader.telegram.reader import TelethonReader

T0 = datetime.datetime(2026, 12, 18, 9, 12, tzinfo=datetime.UTC)
GROUP = ChatInfo(-3, ChatKind.GROUP, "Trip Group Test", None, False)
CHUNK = 512 * 1024


def _readable() -> Readable:
    return Access(parse("")).check(GROUP)


def _document(*attrs: Any, name: str | None = "notes.txt", size: int = 1024) -> types.Document:
    attributes = list(attrs)
    if name is not None:
        attributes.insert(0, types.DocumentAttributeFilename(name))
    return types.Document(
        id=1,
        access_hash=2,
        file_reference=b"ref",
        date=T0,
        mime_type="application/octet-stream",
        size=size,
        dc_id=2,
        attributes=attributes,
    )


def _photo() -> types.Photo:
    return types.Photo(id=1, access_hash=2, file_reference=b"ref", date=T0, sizes=[], dc_id=2)


def _msg(mid: int = 70, *, media: Any = None, **kwargs: Any) -> CustomMessage:
    msg = CustomMessage(
        id=mid, peer_id=types.PeerChat(3), date=T0, message="caption", media=media, **kwargs
    )
    msg._sender = types.User(id=7, first_name="Anna", last_name="Test", access_hash=1)
    return msg


def _doc_media(document: types.Document, ttl: int | None = None) -> types.MessageMediaDocument:
    return types.MessageMediaDocument(document=document, ttl_seconds=ttl)


def _reader(messages: list[Any]) -> tuple[TelethonReader, list[dict[str, Any]], MagicMock]:
    calls: list[dict[str, Any]] = []
    client = MagicMock()
    client.iter_messages = MagicMock(side_effect=iter_messages_stub(messages, calls))
    reader = TelethonReader(client)
    reader._peers[GROUP.chat_id] = types.InputPeerChat(3)  # type: ignore[attr-defined]
    return reader, calls, client


async def _facts(msg: CustomMessage) -> Any:
    reader, _, _ = _reader([msg])
    return await reader.attachment_facts(_readable(), message=msg.id)


async def test_facts_of_a_document() -> None:
    facts = await _facts(_msg(media=_doc_media(_document(name="notes.txt", size=84_000))))
    assert facts is not None
    assert (facts.has_file, facts.file_name, facts.size) == (True, "notes.txt", 84_000)
    assert (facts.protected, facts.timer) == (False, False)
    assert facts.message.id == 70
    # changed on purpose by spec 025: the label carries the size (was "[file: notes.txt]")
    assert facts.message.media_label == "[file: notes.txt, 83 KB]"


@pytest.mark.parametrize(
    ("attr", "label"),
    [
        (types.DocumentAttributeVideo(duration=84, w=1, h=1), "[video: 1:24, 1 KB]"),
        (types.DocumentAttributeAudio(duration=205), "[audio: 3:25, 1 KB]"),
    ],
)
async def test_video_and_audio_keep_has_file_with_the_spec_025_labels(
    attr: Any, label: str
) -> None:
    """Spec 025 (technical spec 3.3): the label now carries a length and a size; a video and an
    audio file are still files, because `has_file` comes from the media kind, not the label."""
    facts = await _facts(_msg(media=_doc_media(_document(attr, name=None))))
    assert facts is not None
    assert facts.message.media_label == label
    assert (facts.has_file, facts.size) == (True, 1024)


async def test_facts_of_a_document_with_no_name() -> None:
    facts = await _facts(_msg(media=_doc_media(_document(name=None))))
    assert facts is not None
    assert (facts.has_file, facts.file_name) == (True, None)


async def test_facts_timer() -> None:
    facts = await _facts(_msg(media=_doc_media(_document(), ttl=60)))
    assert facts is not None
    assert (facts.has_file, facts.timer) == (True, True)


async def test_facts_timer_on_a_photo() -> None:
    media = types.MessageMediaPhoto(photo=_photo(), ttl_seconds=10)
    facts = await _facts(_msg(media=media))
    assert facts is not None
    assert (facts.has_file, facts.timer) == (False, True)


async def test_facts_noforwards() -> None:
    facts = await _facts(_msg(media=_doc_media(_document()), noforwards=True))
    assert facts is not None
    assert facts.protected is True


async def test_facts_noforwards_false_is_not_protected() -> None:
    facts = await _facts(_msg(media=_doc_media(_document()), noforwards=False))
    assert facts is not None
    assert facts.protected is False


_VIDEO = types.DocumentAttributeVideo(duration=3, w=10, h=10)
_ROUND = types.DocumentAttributeVideo(duration=3, w=10, h=10, round_message=True)
_AUDIO = types.DocumentAttributeAudio(duration=3)
_VOICE = types.DocumentAttributeAudio(duration=3, voice=True)


@pytest.mark.parametrize(
    ("attrs", "has_file"),
    [
        (
            (types.DocumentAttributeSticker(alt="x", stickerset=types.InputStickerSetEmpty()),),
            False,
        ),
        ((types.DocumentAttributeAnimated(), _VIDEO), False),  # a GIF
        ((_VOICE,), False),
        ((_ROUND,), False),
        ((_VIDEO,), True),  # a video file
        ((_AUDIO,), True),  # an audio file
        ((), True),
    ],
    ids=["sticker", "gif", "voice", "round-video", "video-file", "audio-file", "plain-file"],
)
async def test_facts_has_file_by_kind_of_media(attrs: tuple[Any, ...], has_file: bool) -> None:
    facts = await _facts(_msg(media=_doc_media(_document(*attrs))))
    assert facts is not None
    assert facts.has_file is has_file
    if not has_file:
        assert (facts.file_name, facts.size) == (None, None)


async def test_facts_photo_has_no_file() -> None:
    facts = await _facts(_msg(media=types.MessageMediaPhoto(photo=_photo())))
    assert facts is not None
    assert (facts.has_file, facts.file_name, facts.size) == (False, None, None)


async def test_facts_service_message_exists_and_has_no_file() -> None:
    # changed on purpose by spec 025: a pin is now a listed event with no media label, so an
    # unlisted action keeps "[service message]" (was `types.MessageActionPinMessage()`).
    facts = await _facts(_msg(action=types.MessageActionSetMessagesTTL(period=86400)))
    assert facts is not None
    assert facts.has_file is False
    assert facts.message.media_label == "[service message]"


async def test_facts_poll_has_no_file() -> None:
    poll = types.Poll(
        id=1,
        question=types.TextWithEntities("Which day?", []),
        answers=[],
        hash=0,
    )
    facts = await _facts(_msg(media=types.MessageMediaPoll(poll=poll, results=types.PollResults())))
    assert facts is not None
    assert facts.has_file is False


async def test_facts_plain_text_message_has_no_file() -> None:
    facts = await _facts(_msg())
    assert facts is not None
    assert facts.has_file is False


async def test_facts_ask_for_exactly_one_message_from_n_plus_one() -> None:
    reader, calls, _ = _reader([_msg(m) for m in (72, 71, 70, 69)])
    facts = await reader.attachment_facts(_readable(), message=70)
    assert facts is not None and facts.message.id == 70
    assert calls == [{"offset_id": 71, "limit": 1}]


async def test_facts_none_when_the_number_does_not_exist() -> None:
    reader, _, _ = _reader([_msg(m) for m in (72, 71, 69)])
    assert await reader.attachment_facts(_readable(), message=70) is None


async def test_facts_none_for_a_message_of_another_chat() -> None:
    other = _msg(70)
    other.peer_id = types.PeerChannel(77)
    reader, _, _ = _reader([other])
    assert await reader.attachment_facts(_readable(), message=70) is None


async def test_facts_unknown_chat_is_not_found() -> None:
    reader, _, _ = _reader([])
    reader._peers.clear()  # type: ignore[attr-defined]
    with pytest.raises(TgError, match="ChatNotFound"):
        await reader.attachment_facts(_readable(), message=70)


async def test_facts_session_ended() -> None:
    reader, _, client = _reader([])

    def boom(*args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        raise errors.AuthKeyUnregisteredError(request=None)

    client.iter_messages = MagicMock(side_effect=boom)
    with pytest.raises(SessionEnded):
        await reader.attachment_facts(_readable(), message=70)


# -- ChatInfo.protected ----------------------------------------------------------------------


def _channel(**kwargs: Any) -> types.Channel:
    return types.Channel(
        id=5,
        title="Client Project X",
        photo=types.ChatPhotoEmpty(),
        date=T0,
        access_hash=1,
        **kwargs,
    )


def _dialog(entity: Any) -> Any:
    dialog = MagicMock()
    dialog.entity = entity
    dialog.id = utils.get_peer_id(entity)
    dialog.name = "Name Test"
    dialog.unread_count = 0
    dialog.unread_mentions_count = 0
    dialog.date = None
    dialog.dialog = SimpleNamespace(unread_mark=None, notify_settings=None)
    return dialog


async def _dialog_protected(entity: Any) -> bool:
    client = MagicMock()

    def iter_dialogs(**kwargs: Any) -> AsyncIterator[Any]:
        async def gen() -> AsyncIterator[Any]:
            if kwargs["folder"] == 0:
                yield _dialog(entity)

        return gen()

    client.iter_dialogs = MagicMock(side_effect=iter_dialogs)
    (chat,) = await TelethonReader(client).list_dialogs()
    return chat.protected


async def test_protected_from_a_channel_with_noforwards() -> None:
    assert await _dialog_protected(_channel(megagroup=True, noforwards=True)) is True


async def test_not_protected_from_a_channel_without_the_flag() -> None:
    assert await _dialog_protected(_channel(megagroup=True)) is False


async def test_protected_from_a_chat_with_noforwards() -> None:
    chat = types.Chat(
        id=3,
        title="Trip Group Test",
        photo=types.ChatPhotoEmpty(),
        participants_count=2,
        date=T0,
        version=1,
        noforwards=True,
    )
    assert await _dialog_protected(chat) is True


async def test_not_protected_from_a_person() -> None:
    user = types.User(id=7, first_name="Anna", last_name="Test", access_hash=1)
    assert await _dialog_protected(user) is False


async def test_resolve_public_reads_the_channel_flag() -> None:
    channel = _channel(broadcast=True, username="test_channel", noforwards=True)
    client = MagicMock()

    async def call(request: Any) -> Any:
        return types.contacts.ResolvedPeer(peer=types.PeerChannel(5), chats=[channel], users=[])

    client.side_effect = call
    chat = await TelethonReader(client).resolve_public("test_channel")
    assert chat is not None and chat.protected is True


def test_chat_info_protected_defaults_to_false() -> None:
    assert ChatInfo(1, ChatKind.PERSON, "Anna Test", None, False).protected is False


# -- fetch_file ------------------------------------------------------------------------------


class _Stream:
    """A stand-in for Telethon's download iterator: yields the chunks, notes the close."""

    def __init__(self, chunks: list[bytes], fail: Exception | None = None) -> None:
        self.chunks = chunks
        self.fail = fail
        self.closed = 0
        self.yielded = 0

    def __aiter__(self) -> "_Stream":
        return self

    async def __anext__(self) -> bytes:
        if self.fail is not None:
            raise self.fail
        if self.yielded >= len(self.chunks):
            raise StopAsyncIteration
        self.yielded += 1
        return self.chunks[self.yielded - 1]

    async def close(self) -> None:
        self.closed += 1


async def _loaded(stream: _Stream) -> tuple[TelethonReader, MagicMock]:
    msg = _msg(media=_doc_media(_document()))
    reader, _, client = _reader([msg])
    client.iter_download = MagicMock(return_value=stream)
    assert await reader.attachment_facts(_readable(), message=70) is not None
    return reader, client


async def test_fetch_returns_the_bytes_and_closes() -> None:
    stream = _Stream([b"abc", b"def"])
    reader, _ = await _loaded(stream)
    assert await reader.fetch_file(_readable(), message=70, max_bytes=100) == b"abcdef"
    assert stream.closed == 1


async def test_fetch_passes_an_explicit_chunk_limit() -> None:
    """Row t: `limit` is passed, so a file larger than Telegram stated can be noticed."""
    reader, client = await _loaded(_Stream([b"abc"]))
    await reader.fetch_file(_readable(), message=70, max_bytes=20 * 1024 * 1024)
    kwargs = client.iter_download.call_args.kwargs
    assert kwargs["limit"] == 20 * 1024 * 1024 // CHUNK + 1  # 41 chunks
    assert kwargs["request_size"] == CHUNK


async def test_fetch_limit_rounds_up_for_a_cap_that_is_not_a_whole_chunk() -> None:
    reader, client = await _loaded(_Stream([b"abc"]))
    await reader.fetch_file(_readable(), message=70, max_bytes=CHUNK + 1)
    assert client.iter_download.call_args.kwargs["limit"] == 3


async def test_file_larger_than_stated_refused() -> None:
    """Row t: the stated size is 1 KB, the stream holds more than the cap: `None`."""
    stream = _Stream([b"a" * 10, b"b" * 10, b"c" * 10, b"d" * 10])
    reader, client = await _loaded(stream)
    assert await reader.fetch_file(_readable(), message=70, max_bytes=25) is None
    assert stream.yielded == 3  # stopped at the chunk that passed the cap
    assert stream.closed == 1
    assert client.iter_download.call_args.kwargs["limit"] is not None


async def test_fetch_exactly_at_the_cap_is_kept() -> None:
    reader, _ = await _loaded(_Stream([b"a" * 10, b"b" * 10]))
    assert await reader.fetch_file(_readable(), message=70, max_bytes=20) == b"a" * 10 + b"b" * 10


async def test_fetch_closes_the_iterator_after_an_error() -> None:
    stream = _Stream([], fail=errors.FileReferenceExpiredError(request=None))
    reader, _ = await _loaded(stream)
    with pytest.raises(TgError, match="FileReferenceExpired"):
        await reader.fetch_file(_readable(), message=70, max_bytes=100)
    assert stream.closed == 1


async def test_fetch_maps_unauthorized_to_session_ended() -> None:
    stream = _Stream([], fail=errors.AuthKeyUnregisteredError(request=None))
    reader, _ = await _loaded(stream)
    with pytest.raises(SessionEnded):
        await reader.fetch_file(_readable(), message=70, max_bytes=100)
    assert stream.closed == 1


async def test_fetch_maps_a_flood_wait() -> None:
    stream = _Stream([], fail=errors.FloodWaitError(request=None, capture=20))
    reader, _ = await _loaded(stream)
    with pytest.raises(FloodWait) as info:
        await reader.fetch_file(_readable(), message=70, max_bytes=100)
    assert info.value.seconds == 20


async def test_fetch_unknown_chat_is_not_found() -> None:
    reader, _ = await _loaded(_Stream([]))
    reader._peers.clear()  # type: ignore[attr-defined]
    with pytest.raises(TgError, match="ChatNotFound"):
        await reader.fetch_file(_readable(), message=70, max_bytes=100)


async def test_fake_records_and_delivers_files() -> None:
    from fakes import FakeFile

    fake = FakeTelegram()
    fake.files[(GROUP.chat_id, 70)] = FakeFile(b"abcd")
    assert await fake.fetch_file(_readable(), message=70, max_bytes=4) == b"abcd"
    assert await fake.fetch_file(_readable(), message=70, max_bytes=3) is None
    assert [c[0] for c in fake.calls] == ["fetch_file", "fetch_file"]
