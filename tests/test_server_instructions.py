"""The server instructions and the version a client gets when it connects (spec 060, AC-17)."""

import re

import pytest
from fakes import FakeTelegram
from mcp.client import Client

from tg_reader import __version__
from tg_reader.instructions import SERVER_INSTRUCTIONS
from tg_reader.server import build_server


async def test_initialize_returns_instructions_and_version() -> None:
    async with Client(build_server(lambda _creds: FakeTelegram())) as client:
        assert client.instructions == SERVER_INSTRUCTIONS
        assert client.server_info.version == __version__


def test_below_2000_characters_and_ascii() -> None:
    assert len(SERVER_INSTRUCTIONS) < 2000
    assert SERVER_INSTRUCTIONS.isascii()


@pytest.fixture
async def tool_names() -> set[str]:
    return {t.name for t in await build_server(lambda _creds: FakeTelegram()).list_tools()}


def test_every_tool_is_named(tool_names: set[str]) -> None:
    words = set(re.findall(r"[a-z_]+", SERVER_INSTRUCTIONS))
    assert tool_names - words == set()


def test_every_named_tool_exists(tool_names: set[str]) -> None:
    named = set(re.findall(r"\b[a-z]+(?:_[a-z]+)+\b", SERVER_INSTRUCTIONS))
    assert named - tool_names - {"per_chat"} == set()


async def test_list_chats_description_length_and_names() -> None:
    tools = await build_server(lambda _creds: FakeTelegram()).list_tools()
    (tool,) = [t for t in tools if t.name == "list_chats"]
    description = tool.description or ""
    assert len(description) <= 1200
    for other in ("find_chats", "unread_chats", "folder_chats", "waiting_chats"):
        assert f"`{other}`" in description
    assert tool.annotations is not None and tool.annotations.read_only_hint is True
