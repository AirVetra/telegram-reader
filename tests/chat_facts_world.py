"""The synthetic scene of spec 062: a channel "City News Test" with the discussion group "City
Talk Test", a supergroup, a basic group, a person, a bot and Saved Messages. No network."""

import datetime
from dataclasses import replace
from pathlib import Path
from typing import Any

from fakes import FakeTelegram
from list_chats_world import chat, lists, no_sleep, scene
from mcp.types import CallToolResult, TextContent

from tg_reader.server import build_server
from tg_reader.telegram.models import (
    ChatFacts,
    ChatInfo,
    ChatKind,
    MessageInfo,
    PublicChat,
    ScheduledItem,
)

NEWS = replace(chat(-1001000000001, ChatKind.CHANNEL, "City News Test"), username="city_news_test")
TALK = ChatInfo(
    -1001000000002,
    ChatKind.SUPERGROUP,
    "City Talk Test",
    "city_talk_test",
    False,
    joined=False,
)
GARDEN = chat(-1001000000004, ChatKind.SUPERGROUP, "Garden Club Test")
FAMILY = chat(-5005, ChatKind.GROUP, "Family Test")
ANNA = chat(7001, ChatKind.PERSON, "Anna Test")
BOT = chat(7002, ChatKind.BOT, "Helper Bot Test")
SAVED = chat(1000, ChatKind.SAVED_MESSAGES, "Test User")


def world(**facts: ChatFacts) -> FakeTelegram:
    fake = scene(NEWS, GARDEN, FAMILY, ANNA, BOT, SAVED)
    fake.chat_facts_by[NEWS.chat_id] = facts.get(
        "news",
        ChatFacts(
            about="News of the city, every day. Talk to us: @city_talk_test",
            members=15234,
            linked=TALK,
            marks=("verified",),
        ),
    )
    fake.chat_facts_by[GARDEN.chat_id] = facts.get("garden", ChatFacts(members=12))
    fake.chat_facts_by[FAMILY.chat_id] = facts.get("family", ChatFacts(members=4))
    return fake


async def answer(
    fake: FakeTelegram, tmp_path: Path, tool: str, excluded: str = "", opened: str = "", **args: Any
) -> tuple[bool, str]:
    path = lists(tmp_path, excluded, opened)
    server = build_server(lambda _creds: fake, no_sleep, path)
    result = await server.call_tool(tool, args)
    assert isinstance(result, CallToolResult)
    block = result.content[0]
    assert isinstance(block, TextContent)
    return bool(result.is_error), block.text


def names(fake: FakeTelegram) -> list[str]:
    return [name for name, _ in fake.calls]


def public(
    chat_id: int,
    name: str,
    username: str,
    members: int | None = None,
    kind: ChatKind = ChatKind.CHANNEL,
    marks: tuple[str, ...] = (),
) -> PublicChat:
    info = ChatInfo(chat_id, kind, name, username, False, joined=False, marks=marks)
    return PublicChat(info, members)


def waiting(
    number: int,
    text: str,
    when: datetime.datetime,
    *,
    when_online: bool = False,
    processing: bool = False,
    repeat: int | None = None,
    **extra: object,
) -> ScheduledItem:
    message = MessageInfo(number, when, "Anna Test", None, text, **extra)  # type: ignore[arg-type]
    return ScheduledItem(message, when_online, processing, repeat)


def at(day: int, hour: int = 9) -> datetime.datetime:
    """A local time of January 2027, as the answer shows it."""
    return datetime.datetime(2027, 1, day, hour).astimezone()
