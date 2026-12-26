"""Reader units for spec 017: `messages_up_to` and `messages_after` (technical spec 2.2, 4.1).

The Telethon client is a stub whose `iter_messages` emulates Telegram's history
(`tests/history_stub.py`). No network, synthetic messages only.
"""

import datetime
import logging
from typing import Any
from unittest.mock import MagicMock

import pytest
from fakes import FakeTelegram
from history_stub import iter_messages_stub
from telethon import errors
from telethon.tl import types
from telethon.tl.custom import Message as CustomMessage

from tg_reader.access import Access, Readable, parse
from tg_reader.errors import FloodWait, SessionEnded, TgError
from tg_reader.telegram.models import AfterChunk, ChatInfo, ChatKind, MessageInfo
from tg_reader.telegram.reader import TelethonReader

T0 = datetime.datetime(2026, 11, 20, 12, 0, tzinfo=datetime.UTC)
GROUP = ChatInfo(-3, ChatKind.GROUP, "Client Project X", None, False)
OTHER = types.PeerChannel(77)  # a discussion group, for example


def _readable(chat: ChatInfo = GROUP) -> Readable:
    return Access(parse("")).check(chat)


def _msg(mid: int, *, peer: object = None, reply_to: object = None) -> CustomMessage:
    msg = CustomMessage(
        id=mid,
        peer_id=peer if peer is not None else types.PeerChat(3),
        date=T0 + datetime.timedelta(minutes=mid),
        message=f"text {mid}",
        reply_to=reply_to,
    )
    msg._sender = types.User(id=7, first_name="Anna", last_name="Test", access_hash=1)
    return msg


def _history(*ids: int) -> list[CustomMessage]:
    return [_msg(i) for i in sorted(ids, reverse=True)]


def _reader(messages: list[Any], *, clamp: bool = False) -> tuple[TelethonReader, list[Any]]:
    calls: list[dict[str, Any]] = []
    client = MagicMock()
    client.iter_messages = MagicMock(side_effect=iter_messages_stub(messages, calls, clamp=clamp))
    reader = TelethonReader(client)
    reader._peers[GROUP.chat_id] = types.InputPeerChat(3)  # type: ignore[attr-defined]
    return reader, calls


def _ids(found: tuple[MessageInfo, ...]) -> list[int]:
    return [m.id for m in found]


async def test_up_to_sends_offset_and_limit_only_and_returns_the_message_first() -> None:
    reader, calls = _reader(_history(*range(1, 21)))
    found = await reader.messages_up_to(_readable(), message=10, limit=4)
    assert _ids(found) == [10, 9, 8, 7]
    assert calls == [{"offset_id": 11, "limit": 4}]


async def test_after_sends_min_id_reverse_and_limit_and_returns_oldest_first() -> None:
    reader, calls = _reader(_history(*range(1, 21)))
    chunk = await reader.messages_after(_readable(), after=10, limit=4)
    assert chunk == AfterChunk(chunk.messages, False)
    assert _ids(chunk.messages) == [11, 12, 13, 14]
    assert calls == [{"min_id": 10, "reverse": True, "limit": 4, "reply_to": None}]


async def test_after_with_a_thread_passes_it_as_reply_to() -> None:
    reader, calls = _reader(_history(1, 2))
    await reader.messages_after(_readable(), after=1, limit=5, thread=1)
    assert calls == [{"min_id": 1, "reverse": True, "limit": 5, "reply_to": 1}]


async def test_after_end_is_true_when_fewer_than_limit_remain() -> None:
    reader, _ = _reader(_history(*range(1, 21)))
    chunk = await reader.messages_after(_readable(), after=17, limit=5)
    assert _ids(chunk.messages) == [18, 19, 20]
    assert chunk.end is True


async def test_after_drops_older_messages_and_counts_after_the_drop() -> None:
    # Near the newest message the server fills the page with older ones.
    reader, _ = _reader(_history(*range(1, 21)), clamp=True)
    chunk = await reader.messages_after(_readable(), after=18, limit=5)
    assert _ids(chunk.messages) == [19, 20]
    assert chunk.end is True


async def test_messages_of_another_chat_are_dropped(caplog: pytest.LogCaptureFixture) -> None:
    messages = [_msg(12), _msg(11, peer=OTHER), _msg(10)]
    reader, _ = _reader(messages)
    with caplog.at_level(logging.DEBUG):
        older = await reader.messages_up_to(_readable(), message=12, limit=3)
        newer = await reader.messages_after(_readable(), after=9, limit=3)
    assert _ids(older) == [12, 10]
    assert _ids(newer.messages) == [10, 12]
    assert newer.end is True  # two kept of three asked: counted after the drop
    lines = [r.getMessage() for r in caplog.records]
    assert lines == ["dropped a message of another chat"] * 2
    assert all(r.levelno == logging.WARNING for r in caplog.records)
    assert not any(ch.isdigit() for line in lines for ch in line)


async def test_out_of_bound_drop_logs_nothing(caplog: pytest.LogCaptureFixture) -> None:
    reader, _ = _reader(_history(*range(1, 6)), clamp=True)
    with caplog.at_level(logging.DEBUG):
        await reader.messages_after(_readable(), after=4, limit=5)
    assert caplog.records == []


@pytest.mark.parametrize(
    ("top", "expected"),
    [(40, 40), (None, None), (True, None), ("40", None), (40.0, None)],
)
async def test_reply_top_filled_only_from_an_int(top: object, expected: int | None) -> None:
    header = types.MessageReplyHeader(reply_to_msg_id=41, reply_to_top_id=40)
    header.reply_to_top_id = top  # type: ignore[assignment]
    reader, _ = _reader([_msg(42, reply_to=header)])
    (found,) = await reader.messages_up_to(_readable(), message=42, limit=1)
    assert found.reply_top == expected
    assert found.reply_to == 41


async def test_reply_top_is_none_without_a_reply_header() -> None:
    reader, _ = _reader(_history(5))
    (found,) = await reader.messages_up_to(_readable(), message=5, limit=1)
    assert found.reply_top is None


def _failing_reader(raised: Exception) -> TelethonReader:
    client = MagicMock()
    client.iter_messages = MagicMock(side_effect=raised)
    reader = TelethonReader(client)
    reader._peers[GROUP.chat_id] = types.InputPeerChat(3)  # type: ignore[attr-defined]
    return reader


async def _call(reader: TelethonReader, method: str) -> object:
    if method == "up_to":
        return await reader.messages_up_to(_readable(), message=5, limit=3)
    return await reader.messages_after(_readable(), after=5, limit=3)


@pytest.mark.parametrize("method", ["up_to", "after"])
async def test_unauthorized_becomes_session_ended(method: str) -> None:
    with pytest.raises(SessionEnded):
        await _call(_failing_reader(errors.AuthKeyUnregisteredError(request=None)), method)


@pytest.mark.parametrize("method", ["up_to", "after"])
@pytest.mark.parametrize(
    "kept", [errors.SessionPasswordNeededError, errors.ActiveUserRequiredError]
)
async def test_another_401_does_not_end_the_sign_in(
    method: str, kept: type[errors.UnauthorizedError]
) -> None:
    """A `SessionEnded` removes the stored sign-in, so only a sign-in that ended may raise it."""
    with pytest.raises(TgError) as info:
        await _call(_failing_reader(kept(request=None)), method)
    assert not isinstance(info.value, SessionEnded)


@pytest.mark.parametrize("method", ["up_to", "after"])
@pytest.mark.parametrize(
    ("raised", "name"),
    [
        (errors.MsgIdInvalidError(request=None), "MsgIdInvalid"),
        (errors.PeerIdInvalidError(request=None), "PeerIdInvalid"),
    ],
)
async def test_errors_are_translated(method: str, raised: Exception, name: str) -> None:
    with pytest.raises(TgError) as info:
        await _call(_failing_reader(raised), method)
    assert type(info.value) is TgError
    assert info.value.error_name == name
    assert info.value.__cause__ is raised


@pytest.mark.parametrize("method", ["up_to", "after"])
async def test_flood_wait_is_translated(method: str) -> None:
    with pytest.raises(FloodWait) as info:
        await _call(_failing_reader(errors.FloodWaitError(request=None, capture=12)), method)
    assert info.value.seconds == 12


@pytest.mark.parametrize("method", ["up_to", "after"])
async def test_a_chat_without_a_known_peer_is_not_found(method: str) -> None:
    reader = TelethonReader(MagicMock())
    with pytest.raises(TgError) as info:
        await _call(reader, method)
    assert info.value.error_name == "ChatNotFound"


# --- the fake ------------------------------------------------------------------


def _info(mid: int, *, reply_to: int | None = None, reply_top: int | None = None) -> MessageInfo:
    return MessageInfo(
        mid, T0, "Anna Test", None, f"text {mid}", reply_to=reply_to, reply_top=reply_top
    )


async def test_fake_up_to_and_after_honour_bounds_and_record_the_chat() -> None:
    fake = FakeTelegram()
    fake.messages[-3] = [_info(i) for i in (9, 8, 6, 5, 4)]  # 7 deleted
    assert _ids(await fake.messages_up_to(_readable(), message=7, limit=2)) == [6, 5]
    chunk = await fake.messages_after(_readable(), after=5, limit=2)
    assert _ids(chunk.messages) == [6, 8] and chunk.end is False
    chunk = await fake.messages_after(_readable(), after=8, limit=2)
    assert _ids(chunk.messages) == [9] and chunk.end is True
    assert fake.calls == [
        ("messages_up_to", (-3, 7, 2)),
        ("messages_after", (-3, 5, 2, None)),
        ("messages_after", (-3, 8, 2, None)),
    ]
    assert fake.write_requests == []


async def test_fake_thread_returns_messages_whose_top_or_parent_is_the_thread() -> None:
    fake = FakeTelegram()
    fake.messages[-3] = [
        _info(61, reply_to=60, reply_top=50),
        _info(60, reply_to=50, reply_top=50),
        _info(55),
        _info(52, reply_to=50),
        _info(51, reply_to=49),
    ]
    chunk = await fake.messages_after(_readable(), after=50, limit=10, thread=50)
    assert _ids(chunk.messages) == [52, 60, 61]


async def test_fake_honours_errors_and_sequences() -> None:
    fake = FakeTelegram()
    fake.errors["messages_up_to"] = TgError("MsgIdInvalid")
    with pytest.raises(TgError):
        await fake.messages_up_to(_readable(), message=1, limit=1)
    await fake.messages_up_to(_readable(), message=1, limit=1)
    fake.sequences["messages_after"] = [None, None, FloodWait(5)]
    await fake.messages_after(_readable(), after=0, limit=1)
    await fake.messages_after(_readable(), after=0, limit=1)
    with pytest.raises(FloodWait):
        await fake.messages_after(_readable(), after=0, limit=1)
