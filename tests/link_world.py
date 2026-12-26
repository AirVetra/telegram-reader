"""The synthetic scene of spec 061: "City News Test", a forum supergroup with a public name,
and "Book Circle Test", a supergroup without one. No network, no real account.
"""

import datetime
from pathlib import Path
from typing import Any

from fakes import FakeTelegram, FakeTopic
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent
from voice_scene import FakeEngine
from voice_search_world import server_of

from tg_reader.telegram.models import ChatInfo, ChatKind, MessageInfo, message_link

NOW = datetime.datetime.now(datetime.UTC)
NEWS = ChatInfo(
    -1001234567890, ChatKind.SUPERGROUP, "City News Test", "city_news_test", False, forum=True
)
BOOKS = ChatInfo(-1001234567891, ChatKind.SUPERGROUP, "Book Circle Test", None, False)
LINK = "https://t.me/city_news_test/900"


def message(number: int, chat: ChatInfo = NEWS, body: str = "", **extra: Any) -> MessageInfo:
    return MessageInfo(
        number,
        NOW - datetime.timedelta(hours=1000 - number),
        "Anna Test",
        None,
        body or f"word number {number}",
        link=message_link(chat, number),
        **extra,
    )


def scene() -> FakeTelegram:
    fake = FakeTelegram()
    fake.dialogs = [NEWS, BOOKS]
    fake.topics[NEWS.chat_id] = {
        1: FakeTopic("General", last_date=NOW),
        5: FakeTopic("Plants", last_date=NOW),
        6: FakeTopic("Board", last_date=NOW),
    }
    fake.messages[NEWS.chat_id] = [
        message(902),
        message(901),
        message(900, topic_id=5),
        message(899),
    ]
    fake.messages[BOOKS.chat_id] = [message(n, BOOKS) for n in (902, 900)]
    return fake


async def answer(server: MCPServer, tool: str, arguments: dict[str, Any]) -> tuple[bool, str]:
    result = await server.call_tool(tool, arguments)
    assert isinstance(result, CallToolResult)
    block = result.content[0]
    assert isinstance(block, TextContent)
    return bool(result.is_error), block.text


async def run(
    tmp_path: Path, tool: str, arguments: dict[str, Any], exclusions: str = ""
) -> tuple[tuple[bool, str], list[tuple[str, tuple[object, ...]]]]:
    """One call on a fresh server: the answer and the requests of the fake."""
    fake = scene()
    path = tmp_path / "list.txt"
    path.write_text(exclusions, encoding="utf-8")
    result = await answer(server_of(fake, FakeEngine(), path), tool, arguments)
    return result, [(name, _without_times(args)) for name, args in fake.calls]


def _without_times(args: tuple[object, ...]) -> tuple[object, ...]:
    """A period counted back from "now" differs by microseconds between two calls."""
    return tuple("<time>" if isinstance(a, datetime.datetime) else a for a in args)
