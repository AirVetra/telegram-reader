"""The synthetic scene of spec 037: "Book Circle Test" (a group), "Maria Test" (a person) and
"Garden Club Test" (a forum group). No network, no real account.
"""

import datetime
from pathlib import Path

from fakes import FakeTelegram, FakeTopic
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from test_read_messages import text_of

from tg_reader.server import build_server
from tg_reader.telegram.models import ChatInfo, ChatKind, MessageInfo

NOW = datetime.datetime.now(datetime.UTC).replace(microsecond=0)
BOOKS = ChatInfo(-1001000000037, ChatKind.SUPERGROUP, "Book Circle Test", None, False)
MARIA = ChatInfo(3701, ChatKind.PERSON, "Maria Test", None, False)
GARDEN = ChatInfo(-1001000000038, ChatKind.SUPERGROUP, "Garden Club Test", None, False, forum=True)
GENERAL, PLANTS, TOOLS, BOARD = 1, 2, 3, 4


def message(
    number: int, text: str = "", *, hours: int = 1, topic: int | None = None
) -> MessageInfo:
    return MessageInfo(
        number,
        NOW - datetime.timedelta(hours=hours),
        "Anna Test",
        None,
        text or f"note {number}",
        topic_id=topic,
    )


def scene() -> FakeTelegram:
    fake = FakeTelegram()
    fake.dialogs = [BOOKS, MARIA, GARDEN]
    fake.topics[GARDEN.chat_id] = {
        GENERAL: FakeTopic("General", last_date=NOW),
        PLANTS: FakeTopic("Plants", last_date=NOW),
        TOOLS: FakeTopic("Tools", last_date=NOW),
        BOARD: FakeTopic("Board", last_date=NOW),
    }
    return fake


def pin(fake: FakeTelegram, chat: ChatInfo, *messages: MessageInfo) -> None:
    """The pinned messages of a chat, kept newest first; they are also its messages."""
    ordered = sorted(messages, key=lambda m: m.id, reverse=True)
    fake.pinned[chat.chat_id] = ordered
    fake.messages[chat.chat_id] = ordered


async def _no_sleep(_: float) -> None:
    return None


def serve(fake: FakeTelegram, tmp_path: Path, exclusions: str | None = "") -> MCPServer:
    path = tmp_path / "list.txt"
    if exclusions is not None:
        path.write_text(exclusions, encoding="utf-8")
    return build_server(lambda _creds: fake, _no_sleep, path)


async def call(server: MCPServer, tool: str, **args: object) -> str:
    result = await server.call_tool(tool, args)
    assert isinstance(result, CallToolResult)
    return text_of(result)


def pinned_calls(fake: FakeTelegram) -> list[tuple[object, ...]]:
    return [args for name, args in fake.calls if name == "pinned_page"]


def numbers(text: str) -> list[int]:
    return [int(line[1:].split()[0]) for line in text.split("\n") if line.startswith("#")]
