"""`first_in_period` of the Telethon reader and the tool text of `read_period` (spec 026,
technical spec 2.3, functional 2.7). Offline Telethon messages and a stub `iter_messages`;
synthetic names only.
"""

import datetime
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from call_log_world import logged_server
from fakes import FakeTelegram
from telethon.tl import types
from telethon.tl.custom import Message as CustomMessage

from tg_reader.access import Access, Readable, parse
from tg_reader.telegram.models import ChatInfo, ChatKind
from tg_reader.telegram.reader import TelethonReader

T0 = datetime.datetime(2026, 12, 17, 9, 0, 0, tzinfo=datetime.UTC)
GROUP = ChatInfo(-3, ChatKind.GROUP, "Client Project X", None, False)


def _readable() -> Readable:
    return Access(parse("")).check(GROUP)


def _msg(mid: int, seconds: int, peer: Any = None) -> CustomMessage:
    return CustomMessage(
        id=mid,
        peer_id=peer or types.PeerChat(3),
        date=T0 + datetime.timedelta(seconds=seconds),
        message="x",
    )


def _reader(history: list[CustomMessage]) -> tuple[TelethonReader, list[dict[str, Any]]]:
    """A client whose `iter_messages` gives, oldest first, the messages dated at or after
    `offset_date` (Telegram's own choice about the boundary second is not modelled)."""
    calls: list[dict[str, Any]] = []

    def iter_messages(peer: object, **kwargs: Any) -> AsyncIterator[Any]:
        calls.append(kwargs)
        assert kwargs["reverse"] is True
        found = [m for m in history if m.date >= kwargs["offset_date"]]

        async def gen() -> AsyncIterator[Any]:
            for item in found:
                yield item

        return gen()

    client = MagicMock()
    client.iter_messages = MagicMock(side_effect=iter_messages)
    reader = TelethonReader(client)
    reader._peers[GROUP.chat_id] = types.InputPeerChat(3)  # type: ignore[attr-defined]
    return reader, calls


async def test_first_in_period_is_the_first_message_from_the_start_on() -> None:
    reader, calls = _reader([_msg(1, -120), _msg(2, -1), _msg(3, 0), _msg(4, 30)])
    assert await reader.first_in_period(_readable(), start=T0) == 3
    # The request starts one minute early; the local test drops what is before the start.
    assert calls == [{"reverse": True, "offset_date": T0 - datetime.timedelta(seconds=60)}]


async def test_first_in_period_is_none_when_nothing_follows() -> None:
    reader, _ = _reader([_msg(1, -120), _msg(2, -1)])
    assert await reader.first_in_period(_readable(), start=T0) is None


async def test_first_in_period_skips_a_message_of_another_chat() -> None:
    other = _msg(9, 5, peer=types.PeerChannel(77))
    reader, _ = _reader([other, _msg(10, 6)])
    assert await reader.first_in_period(_readable(), start=T0) == 10


async def test_read_period_text_carries_the_sentences_of_functional_2_7(tmp_path: Path) -> None:
    server, _ = logged_server(FakeTelegram(), tmp_path)
    tool = next(t for t in await server.list_tools() if t.name == "read_period")
    for phrase in ("activity only", "your impression", "links", "do not know they are analysed"):
        assert phrase in (tool.description or "")
