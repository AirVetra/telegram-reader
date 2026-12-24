"""Shared synthetic scene for the spec 015 tests: a fake Telegram, an MCP server, temp lists.

Synthetic names only. Every list and the record live in the test's temporary folder.
"""

import datetime
from pathlib import Path

from fakes import FakeTelegram
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent

from tg_reader import secrets_store
from tg_reader.secrets_store import Credentials
from tg_reader.server import build_server
from tg_reader.telegram.models import ChatInfo, ChatKind, MessageInfo

# Test helper: this process must never reach the real macOS Keychain, also when a script
# imports this module outside pytest (see `secrets_store.forbid_real_keychain`).
secrets_store.forbid_real_keychain()

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")
WHEN = datetime.datetime(2026, 12, 18, 9, 30, tzinfo=datetime.UTC)

ANNA = ChatInfo(42, ChatKind.PERSON, "Anna Test", "anna_test", False)
BORIS = ChatInfo(43, ChatKind.PERSON, "Boris Test", "boris_test", False)
CLIENT_X = ChatInfo(-1001, ChatKind.GROUP, "Client Project X", None, False)
NEW_Y = ChatInfo(-1002, ChatKind.GROUP, "New Client Y", None, False)
SAVED = ChatInfo(7, ChatKind.SAVED_MESSAGES, "Test User", None, False)
TEST_CHANNEL = ChatInfo(
    -1009, ChatKind.CHANNEL, "Test Channel", "test_channel", False, joined=False
)

CHAT_NOT_OPEN = "This chat is not open yet. The owner has not opened it."
CHAT_EXCLUDED = "This chat is excluded by the owner, so it cannot be read."


def message(chat: ChatInfo) -> MessageInfo:
    return MessageInfo(1, WHEN, "Anna Test", None, f"hello from {chat.name}")


def world(*chats: ChatInfo) -> FakeTelegram:
    """A signed-in fake whose account holds `chats`, each with one message."""
    secrets_store.save(CREDS)
    fake = FakeTelegram()
    fake.dialogs = list(chats)
    for chat in (*chats, NEW_Y, TEST_CHANNEL):
        fake.messages[chat.chat_id] = [message(chat)]
    fake.public["test_channel"] = TEST_CHANNEL
    return fake


def lists(tmp_path: Path, *, opened: str | None = None, excluded: str | None = None) -> Path:
    """Write the temporary lists; returns the exclusion list path.

    Without `excluded` or `opened` that list is an empty file: a missing file fails closed
    (an empty opened list is mode A).
    """
    tmp_path.mkdir(parents=True, exist_ok=True)
    # Bytes: a text-mode write would turn "\n" into "\r\n" on Windows.
    (tmp_path / "opened-chats.txt").write_bytes((opened or "").encode("utf-8"))
    path = tmp_path / "excluded-chats.txt"
    path.write_bytes((excluded or "").encode("utf-8"))
    return path


def serve(fake: FakeTelegram, path: Path) -> MCPServer:
    """The real server over `fake`. Its clock moves 1000 s per look, so the 60-second chat-list
    cache never hides a chat added between two calls (the cache window is slice 7)."""

    async def no_sleep(_: float) -> None:
        return None

    ticks = iter(range(0, 10**9, 1000))
    return build_server(lambda _creds: fake, no_sleep, path, lambda: float(next(ticks)))


async def call(server: MCPServer, tool: str, **args: object) -> tuple[bool, str]:
    """`(is_error, text)` of one tool call."""
    result = await server.call_tool(tool, args)
    assert isinstance(result, CallToolResult)
    assert len(result.content) == 1
    block = result.content[0]
    assert isinstance(block, TextContent)
    return bool(result.is_error), block.text


async def read(server: MCPServer, chat: ChatInfo | str) -> tuple[bool, str]:
    target = chat if isinstance(chat, str) else chat.chat_id
    return await call(server, "read_messages", chat=target)


def reads_ok(answer: tuple[bool, str], chat: ChatInfo) -> bool:
    return not answer[0] and f"hello from {chat.name}" in answer[1]
