"""Spec 041, reader contract: the read mark and the read above it.

@spec: 041-what-i-missed
"""

import datetime
from typing import Any

import pytest
import test_reader_history_requests
from telethon.tl import types
from test_reader_history_requests import GROUP, StubClient, raw_history

from tg_reader.access import Access, Readable, parse
from tg_reader.telegram.reader import TelethonReader, _unread_state

WHEN = datetime.datetime(2026, 12, 18, 9, 0, tzinfo=datetime.UTC)


def _readable() -> Readable:
    return Access(parse("")).check(GROUP)


async def _read(**kwargs: Any) -> tuple[StubClient, list[int], bool]:
    client = StubClient()
    reader = TelethonReader(client)
    reader._peers[GROUP.chat_id] = types.InputPeerChat(3)
    page = await reader.read_messages(_readable(), before=None, **kwargs)
    return client, [m.id for m in page.messages], page.more


async def test_after_sends_one_history_request_and_keeps_only_newer_messages() -> None:
    assert [m.id for m in raw_history()] == [3, 2, 1]
    client, numbers, more = await _read(limit=5, since=None, after=1)
    assert [type(r).__name__ for r in client.requests] == ["GetHistoryRequest"]
    assert (numbers, more) == ([3, 2], False)


async def test_more_is_true_when_a_newer_message_is_over_the_limit() -> None:
    _, numbers, more = await _read(limit=1, since=None, after=1)
    assert (numbers, more) == ([3], True)


async def test_more_is_true_when_a_message_above_the_mark_is_before_the_period() -> None:
    start = WHEN + datetime.timedelta(minutes=2)
    _, numbers, more = await _read(limit=5, since=start, after=1)
    assert (numbers, more) == ([3], True)


async def test_the_period_without_after_does_not_set_more() -> None:
    start = WHEN + datetime.timedelta(minutes=2)
    _, numbers, more = await _read(limit=5, since=start)
    assert (numbers, more) == ([3], False)


def test_the_read_mark_comes_from_the_raw_dialog() -> None:
    raw = types.Dialog(
        peer=types.PeerChat(3),
        top_message=20,
        read_inbox_max_id=17,
        read_outbox_max_id=12,
        unread_count=3,
        unread_mentions_count=0,
        unread_reactions_count=0,
        unread_poll_votes_count=0,
        notify_settings=types.PeerNotifySettings(),
    )

    class Wrapped:
        dialog = raw
        message = None
        unread_count = 3
        unread_mentions_count = 0

    assert _unread_state(Wrapped(), WHEN).inbox_read_max == 17


async def test_own_messages_after_the_mark_are_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    messages = raw_history()
    messages[0].out = True  # number 3 is the owner's own
    monkeypatch.setattr(test_reader_history_requests, "raw_history", lambda: messages)
    _, numbers, more = await _read(limit=5, since=None, after=1)
    assert (numbers, more) == ([3, 2], False)
