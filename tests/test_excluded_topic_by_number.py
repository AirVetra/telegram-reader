"""Every tool that takes a message number refuses a message of an excluded forum topic
(specs 018 and 023). A numbered topic and General (a message with no topic number).

Synthetic names only. Fake Telegram, temporary lists, no network.
"""

import dataclasses
import datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from default_access_world import CREDS, call, lists, serve
from fakes import FakeFile, FakeTelegram, FakeTopic
from history_stub import iter_messages_stub
from telethon import TelegramClient
from telethon.tl import types
from telethon.tl.custom import Message

from tg_reader import errors, secrets_store
from tg_reader.access import Access, parse
from tg_reader.telegram.models import (
    AttachmentFacts,
    ChatInfo,
    ChatKind,
    MessageInfo,
    PollFacts,
    PollOptionFacts,
    ReactionCountFacts,
    ReactionFacts,
)
from tg_reader.telegram.reader import TelethonReader

FORUM = ChatInfo(
    -1001000000077, ChatKind.SUPERGROUP, "Garden Forum", "test_garden_forum", False, forum=True
)
WHEN = datetime.datetime(2026, 12, 18, 12, 0, tzinfo=datetime.UTC)
EXCLUDED = (True, errors.TOPIC_EXCLUDED)
OPEN = 20  # a file of the allowed topic "Trips" (2)
HIDDEN = 10  # a file of the excluded topic; OPEN_LOW is below it, OPEN is above it
OPEN_LOW = 5
# (number of the excluded topic, the topic number on the hidden message)
TOPICS = pytest.mark.parametrize(
    ("number", "on_message"), [(3, 3), (1, None)], ids=["topic", "general"]
)
CHATS = pytest.mark.parametrize(
    "chat", [FORUM.chat_id, f"@{FORUM.username}"], ids=["number", "name"]
)
SHAPES = ["readable", "too-large", "not-a-file", "protected"]


def message(number: int, topic_id: int | None) -> MessageInfo:
    return MessageInfo(number, WHEN, "Anna Test", None, "words", topic_id=topic_id)


def add_file(
    fake: FakeTelegram, msg: MessageInfo, name: str, content: bytes, shape: str = "readable"
) -> None:
    size = 26_214_400 if shape == "too-large" else len(content)
    facts = AttachmentFacts(
        msg, shape != "not-a-file", name, size, shape == "protected", False
    )  # fmt: skip
    fake.facts[(FORUM.chat_id, msg.id)] = facts
    fake.files[(FORUM.chat_id, msg.id)] = FakeFile(content)


def world(on_message: int | None, shape: str = "readable") -> FakeTelegram:
    secrets_store.save(CREDS)
    fake = FakeTelegram()
    fake.dialogs = [FORUM]
    fake.topics[FORUM.chat_id] = {
        1: FakeTopic("General"),
        2: FakeTopic("Trips"),
        3: FakeTopic("Medical"),
    }
    open_message, hidden, low = message(OPEN, 2), message(HIDDEN, on_message), message(OPEN_LOW, 2)
    fake.messages[FORUM.chat_id] = [open_message, hidden, low]
    add_file(fake, open_message, "route.txt", b"allowed route text")
    add_file(fake, hidden, "secret-plan.txt", b"canary secret text", shape)
    add_file(fake, low, "list.txt", b"allowed list text")
    return fake


async def ask(
    fake: FakeTelegram, tmp_path: Path, tool: str, number: int, **args: object
) -> tuple[bool, str]:
    names = {1: "General", 3: "Medical"}
    path = lists(tmp_path, excluded=f"topic: {FORUM.chat_id} {number} {names[number]}\n")
    return await call(serve(fake, path), tool, **args)


def fetched(fake: FakeTelegram) -> list[int]:
    return [int(args[1]) for name, args in fake.calls if name == "fetch_file"]  # type: ignore[call-overload]


@TOPICS
@CHATS
@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize(
    "numbers",
    [[HIDDEN], [OPEN, HIDDEN], [HIDDEN, OPEN], [HIDDEN, OPEN_LOW], [OPEN_LOW, HIDDEN]],
    ids=["alone", "higher-first", "higher-last", "lower-last", "lower-first"],
)
async def test_attachment_text_refuses_the_excluded_topic(
    tmp_path: Path,
    number: int,
    on_message: int | None,
    chat: str | int,
    shape: str,
    numbers: list[int],
) -> None:
    fake = world(on_message, shape)
    answer = await ask(fake, tmp_path, "attachment_text", number, chat=chat, messages=numbers)
    # The whole answer is the refusal: no name, size, type or text of any file.
    assert answer == EXCLUDED
    assert fetched(fake) == []  # not even the file of an allowed message


@TOPICS
async def test_attachment_text_still_reads_an_allowed_topic(
    tmp_path: Path, number: int, on_message: int | None
) -> None:
    fake = world(on_message)
    failed, text = await ask(
        fake, tmp_path, "attachment_text", number, chat=FORUM.chat_id, messages=[OPEN, OPEN_LOW]
    )
    assert not failed
    assert "allowed route text" in text and "allowed list text" in text
    assert fetched(fake) == [OPEN, OPEN_LOW]


@TOPICS
@pytest.mark.parametrize("tool", ["read_around", "read_replies"])
async def test_reading_by_number_refuses_the_excluded_topic(
    tmp_path: Path, number: int, on_message: int | None, tool: str
) -> None:
    answer = await ask(
        world(on_message), tmp_path, tool, number, chat=FORUM.chat_id, message=HIDDEN
    )
    assert answer == EXCLUDED


@TOPICS
async def test_reactions_of_the_excluded_topic_do_not_exist(
    tmp_path: Path, number: int, on_message: int | None
) -> None:
    fake = world(on_message)
    fake.reactions[(FORUM.chat_id, HIDDEN)] = ReactionFacts(
        counts=(ReactionCountFacts("e:\U0001f44d", 1),), topic_id=on_message
    )
    answer = await ask(
        fake, tmp_path, "message_reactions", number, chat=FORUM.chat_id, message=HIDDEN
    )
    assert answer == (True, errors.NO_MESSAGE_NUMBER)
    assert "reaction_list_page" not in [name for name, _ in fake.calls]


@TOPICS
async def test_a_poll_of_the_excluded_topic_does_not_exist(
    tmp_path: Path, number: int, on_message: int | None
) -> None:
    fake = world(on_message)
    fake.polls[(FORUM.chat_id, HIDDEN)] = PollFacts(
        True,
        public=True,
        total=1,
        options=(PollOptionFacts(b"a", "Yes", 1),),
        question="Canary?",
        owner_voted=True,
        topic_id=on_message,
    )
    answer = await ask(fake, tmp_path, "poll_voters", number, chat=FORUM.chat_id, message=HIDDEN)
    assert answer == (True, errors.NO_MESSAGE_NUMBER)
    assert "poll_votes_page" not in [name for name, _ in fake.calls]


@pytest.mark.parametrize(("top", "expected"), [(3, 3), (None, None)], ids=["topic", "general"])
async def test_reader_gives_the_attachment_facts_their_topic(
    top: int | None, expected: int | None
) -> None:
    # The service check reads this number; without it every file would count as General.
    header = (
        None if top is None else types.MessageReplyHeader(forum_topic=True, reply_to_msg_id=top)
    )
    raw = Message(
        id=HIDDEN, peer_id=types.PeerChannel(1000000077), date=WHEN, message="", reply_to=header
    )
    client = MagicMock(spec=TelegramClient)
    client.iter_messages = MagicMock(side_effect=iter_messages_stub([raw], []))
    reader = TelethonReader(client)
    reader._peers[FORUM.chat_id] = types.InputPeerChannel(1000000077, 1)  # type: ignore[attr-defined]
    facts = await reader.attachment_facts(Access(parse("")).check(FORUM), message=HIDDEN)
    assert facts is not None and facts.message.topic_id == expected


@TOPICS
async def test_reader_reactions_of_the_excluded_topic_do_not_exist(
    number: int, on_message: int | None
) -> None:
    header = (
        None
        if on_message is None
        else types.MessageReplyHeader(forum_topic=True, reply_to_msg_id=on_message)
    )
    raw = Message(
        id=HIDDEN, peer_id=types.PeerChannel(1000000077), date=WHEN, message="", reply_to=header
    )
    client = MagicMock(spec=TelegramClient)
    client.iter_messages = MagicMock(side_effect=iter_messages_stub([raw], []))
    reader = TelethonReader(client)
    reader._peers[FORUM.chat_id] = types.InputPeerChannel(1000000077, 1)  # type: ignore[attr-defined]
    readable = dataclasses.replace(Access(parse("")).check(FORUM), skip_topics=frozenset({number}))
    assert await reader.reaction_facts(readable, message=HIDDEN) is None
