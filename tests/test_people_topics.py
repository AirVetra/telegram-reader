"""Excluded forum topics in the three people actions (spec 026 functional 2.6, spec 018).

Scene: the forum group "Team Forum" with the topics General (1) and Payroll (3); Payroll is on
the exclusion list. Synthetic names only; fake Telegram, temporary lists, no network.
"""

import dataclasses
import datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from call_log_world import read_log
from default_access_world import CREDS, call
from fakes import FakeTelegram, FakeTopic
from history_stub import iter_messages_stub
from people_world import ANNA, logged_server
from telethon.tl import types
from telethon.tl.custom import Message as CustomMessage

from tg_reader import secrets_store
from tg_reader.access import Access, Readable, parse
from tg_reader.telegram.models import (
    ActivityItem,
    ChatInfo,
    ChatKind,
    MessageInfo,
    PollFacts,
    PollOptionFacts,
)
from tg_reader.telegram.reader import TelethonReader

TEAM = ChatInfo(-1001000000026, ChatKind.SUPERGROUP, "Team Forum", None, False, forum=True)
PAYROLL = 3
EXCLUDE_PAYROLL = f"topic: {TEAM.chat_id} {PAYROLL} Payroll\n"
NO_MESSAGE = "No message with this number in this chat."
DAY = {"since": "2026-12-17", "until": "2026-12-18"}


def when(minute: int) -> datetime.datetime:
    return datetime.datetime(2026, 12, 17, 10, minute).astimezone()


def item(number: int, topic: int | None) -> ActivityItem:
    return ActivityItem(
        number,
        when(number).astimezone(datetime.UTC),
        sender_source=ANNA,
        sender_name=ANNA.name,
        sender_username=ANNA.username,
        topic_id=topic,
    )


def message(number: int, topic: int | None, text: str) -> MessageInfo:
    return MessageInfo(
        number,
        when(number),
        ANNA.name,
        ANNA.username,
        text,
        sender_source=ANNA,
        topic_id=topic,
    )


def forum_world() -> FakeTelegram:
    """Anna wrote 3 messages in Payroll (1 to 3) and 2 in General (4 and 5, the second with no
    topic header). Message 6 is a public poll in Payroll, message 7 one in General."""
    secrets_store.save(CREDS)
    fake = FakeTelegram()
    fake.dialogs = [TEAM, ANNA]
    fake.topics[TEAM.chat_id] = {
        1: FakeTopic("General", last_date=when(5)),
        PAYROLL: FakeTopic("Payroll", last_date=when(3)),
    }
    topics = [PAYROLL, PAYROLL, PAYROLL, 1, None]
    fake.activity[TEAM.chat_id] = [item(n, t) for n, t in reversed(list(enumerate(topics, 1)))]
    fake.messages[TEAM.chat_id] = [
        message(n, t, f"{'payroll' if t == PAYROLL else 'general'} words {n}")
        for n, t in reversed(list(enumerate(topics, 1)))
    ]
    options = (PollOptionFacts(b"a", "Yes", 1),)
    for number, topic in ((6, PAYROLL), (7, 1)):
        fake.polls[(TEAM.chat_id, number)] = PollFacts(
            True, public=True, total=1, options=options, question="Raise?", owner_voted=True,
            topic_id=topic,
        )  # fmt: skip
    return fake


async def test_counts_skip_the_excluded_topic(tmp_path: Path) -> None:
    server, _ = logged_server(forum_world(), tmp_path, excluded=EXCLUDE_PAYROLL)
    failed, text = await call(server, "people_counts", chat=TEAM.chat_id, **DAY)
    assert not failed
    assert "2 messages counted" in text
    assert "Anna Test (@anna_test): 2 | 0 | 0 | 0 | 0" in text


async def test_counts_without_an_exclusion_count_every_topic(tmp_path: Path) -> None:
    server, _ = logged_server(forum_world(), tmp_path)
    _, text = await call(server, "people_counts", chat=TEAM.chat_id, **DAY)
    assert "5 messages counted" in text


async def test_reading_a_period_shows_no_message_of_the_excluded_topic(tmp_path: Path) -> None:
    server, _ = logged_server(forum_world(), tmp_path, excluded=EXCLUDE_PAYROLL)
    failed, text = await call(server, "read_period", chat=TEAM.chat_id, **DAY)
    assert not failed
    assert "general words 4" in text and "general words 5" in text
    assert "payroll words" not in text


async def test_a_poll_in_the_excluded_topic_does_not_exist(tmp_path: Path) -> None:
    server, _ = logged_server(forum_world(), tmp_path, excluded=EXCLUDE_PAYROLL)
    assert await call(server, "poll_voters", chat=TEAM.chat_id, message=6) == (True, NO_MESSAGE)


async def test_a_poll_in_an_open_topic_is_not_refused_as_missing(tmp_path: Path) -> None:
    fake = forum_world()
    server, _ = logged_server(fake, tmp_path, excluded=EXCLUDE_PAYROLL)
    _, text = await call(server, "poll_voters", chat=TEAM.chat_id, message=7)
    assert text != NO_MESSAGE


async def test_no_answer_or_log_line_says_a_topic_was_left_out(tmp_path: Path) -> None:
    server, folder = logged_server(forum_world(), tmp_path, excluded=EXCLUDE_PAYROLL)
    answers = [
        (await call(server, "people_counts", chat=TEAM.chat_id, **DAY))[1],
        (await call(server, "read_period", chat=TEAM.chat_id, **DAY))[1],
        (await call(server, "poll_voters", chat=TEAM.chat_id, message=6))[1],
    ]
    shown = "\n".join(answers + read_log(folder)).lower()
    for word in ("topic", "excluded", "left out", "skipped", "payroll", "hidden"):
        assert word not in shown, word


# --- The real reader (offline Telethon messages): the same test as `Readable.allows` ---------

T0 = datetime.datetime(2026, 12, 18, 9, 0, tzinfo=datetime.UTC)
_ANNA_USER = types.User(
    id=7, first_name="Anna", last_name="Test", access_hash=1, username="anna_test"
)


def _readable() -> Readable:
    base = Access(parse("")).check(TEAM)
    return dataclasses.replace(base, skip_topics=frozenset({PAYROLL}))


def _in_topic(mid: int, topic: int | None, **fields: Any) -> CustomMessage:
    header = (
        None if topic is None else types.MessageReplyHeader(forum_topic=True, reply_to_msg_id=topic)
    )
    msg = CustomMessage(
        id=mid,
        peer_id=types.PeerChannel(1000000026),
        date=T0 + datetime.timedelta(minutes=mid),
        message="",
        reply_to=header,
        **fields,
    )
    msg._sender = _ANNA_USER
    return msg


def _reader(messages: list[Any]) -> TelethonReader:
    client = MagicMock()
    client.iter_messages = MagicMock(side_effect=iter_messages_stub(messages, []))
    reader = TelethonReader(client)
    reader._peers[TEAM.chat_id] = types.InputPeerChannel(1000000026, 1)  # type: ignore[attr-defined]
    return reader


async def test_reader_activity_page_drops_the_excluded_topic_and_keeps_paging() -> None:
    messages = [_in_topic(n, t) for n, t in ((5, None), (4, 1), (3, PAYROLL), (2, PAYROLL))]
    reader = _reader(messages)
    page = await reader.activity_page(_readable(), before=None, newest=None, limit=3)
    assert [i.id for i in page.items] == [5, 4]
    assert [i.topic_id for i in page.items] == [None, 1]
    assert not page.end  # 3 looked at, so an older page may exist


async def test_reader_poll_in_the_excluded_topic_is_not_found() -> None:
    poll = types.MessageMediaPoll(
        poll=types.Poll(
            id=5,
            question=types.TextWithEntities(text="Raise?", entities=[]),
            answers=[
                types.PollAnswer(text=types.TextWithEntities(text="Yes", entities=[]), option=b"a")
            ],
            hash=0,
            public_voters=True,
        ),
        results=types.PollResults(total_voters=0),
    )
    reader = _reader([_in_topic(6, 1, media=poll), _in_topic(5, PAYROLL, media=poll)])
    assert await reader.poll_facts(_readable(), message=5) is None
    found = await reader.poll_facts(_readable(), message=6)
    assert found is not None and found.is_poll and found.topic_id == 1


async def test_reader_gives_the_same_topic_number_to_both_kinds_of_line() -> None:
    reader = _reader([_in_topic(4, 1), _in_topic(5, PAYROLL)])
    page = await reader.activity_page(
        dataclasses.replace(_readable(), skip_topics=frozenset()), before=None, newest=None, limit=9
    )
    chunk = await reader.messages_after(_readable(), after=0, limit=9)
    assert {i.id: i.topic_id for i in page.items} == {m.id: m.topic_id for m in chunk.messages}
