"""Whole-feature acceptance tests for spec 033, through the in-process MCP server.

@spec: 033-names-and-unread-by-name
@regression

One journey: a phrase finds the chat, the chat
number answers the unread count — and the alphabet matching works both directions.
"""

import datetime
from pathlib import Path

import pytest
from fakes import FakeTelegram, unread_chat
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from test_read_messages import text_of, utc_zone  # noqa: F401 - autouse fixture

from tg_reader import secrets_store
from tg_reader.server import build_server
from tg_reader.telegram.models import ChatKind

CREDS = secrets_store.Credentials(api_id=1, api_hash="h" * 32, session="s")
NOW = datetime.datetime.now(datetime.UTC).replace(microsecond=0)


@pytest.fixture(autouse=True)
def signed_in() -> None:
    secrets_store.save(CREDS)


async def _no_sleep(_: float) -> None:
    return None


def serve(fake: FakeTelegram, path: Path | None = None) -> MCPServer:
    return build_server(lambda _creds: fake, _no_sleep, path)


async def call(server: MCPServer, tool: str, **args: object) -> str:
    result = await server.call_tool(tool, args)
    assert isinstance(result, CallToolResult)
    return text_of(result)


def ago(**kw: float) -> datetime.datetime:
    return NOW - datetime.timedelta(**kw)


def person(chat_id: int, name: str, **kw: object) -> object:
    return unread_chat(chat_id, ChatKind.PERSON, name, last=ago(hours=1), **kw)  # type: ignore[arg-type]


async def test_the_phrase_finds_the_chat_and_the_number_gives_its_unread() -> None:
    """ "Маркетинг на Кино" finds "Kino Маркет"; its number answers the unread count."""
    fake = FakeTelegram()
    fake.dialogs = [
        person(42, "Kino Маркет", count=6, mentions=2, username="kino_market"),
        person(43, "Other Test", count=1),
    ]
    server = serve(fake)
    found = await call(server, "find_chats", text="Маркетинг на Кино")
    assert "42  person  Kino Маркет  @kino_market" in found
    unread = await call(server, "unread_chats", chat=42)
    assert "42  person  Kino Маркет  @kino_market" in unread
    assert "unread 6" in unread and "mentions 2" in unread
    assert "Other Test" not in unread


async def test_the_same_word_in_the_other_alphabet_both_ways() -> None:
    fake = FakeTelegram()
    fake.dialogs = [
        person(11, "Kino Market Test", count=4),
        person(12, "Дмитрий Тест", count=1),
    ]
    server = serve(fake)
    cyrillic = await call(server, "find_chats", text="Кино")
    assert "11  person  Kino Market Test" in cyrillic
    latin = await call(server, "find_chats", text="Dmitry")
    assert "12  person  Дмитрий Тест" in latin
    by_name = await call(server, "unread_chats", chat="Кино")
    assert "unread 4" in by_name and "Kino Market Test" in by_name
    by_latin = await call(server, "unread_chats", chat="dmitry")
    assert "Дмитрий Тест" in by_latin and "unread 1" in by_latin
