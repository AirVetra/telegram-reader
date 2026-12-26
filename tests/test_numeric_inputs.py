"""No numeric input of any tool reads `true` as 1 or `false` as 0.

The inputs come from the published schemas, so a tool added later is checked without a change
here. Synthetic names only.
"""

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeTelegram
from mcp.client import Client
from mcp.server.mcpserver import MCPServer
from mcp.types import TextContent

from tg_reader import call_log, secrets_store
from tg_reader.commands.calls import TOOL_ORDER
from tg_reader.secrets_store import Credentials
from tg_reader.server import build_server
from tg_reader.telegram.models import ChatInfo, ChatKind

CHAT = -100_000_000_0042
REFUSAL = "Give a number here, not true or false."
# A right value for each required input, by name; a new required name must be added here.
REQUIRED: dict[str, Any] = {
    "chat": CHAT,
    "message": 1,
    "messages": [1],
    "words": "word",
    "hashtag": "tag",
    "folder": "Work",
    "text": "name",
    "tag": "tag",
}
# Inputs that mean something only together with another one.
NEEDS: dict[str, dict[str, Any]] = {
    "attachment_text.start": {"messages": [1]},
    "voice_text.track": {"messages": [1]},
}


def _of_types(schema: Any) -> set[str]:
    """Every `type` named anywhere in one input's schema (unions and list items too)."""
    if isinstance(schema, dict):
        own = {schema["type"]} if isinstance(schema.get("type"), str) else set()
        return own.union(*(_of_types(value) for value in schema.values()))
    if isinstance(schema, list):
        return set().union(*(_of_types(value) for value in schema))
    return set()


def _server(tmp_path: Path) -> MCPServer:
    async def no_sleep(_: float) -> None:
        return None

    fake = FakeTelegram()
    fake.dialogs = [ChatInfo(CHAT, ChatKind.GROUP, "Garden club", None, False)]
    (tmp_path / "excluded.txt").write_text("")
    (tmp_path / "opened-chats.txt").write_text("")
    log = call_log.CallLog(tmp_path / "log", actions=TOOL_ORDER)
    return build_server(lambda _creds: fake, no_sleep, tmp_path / "excluded.txt", call_log=log)


@pytest.fixture
async def inputs(tmp_path: Path) -> AsyncIterator[tuple[MCPServer, list[tuple[str, str, Any]]]]:
    """The server and every numeric input of its tools: (tool, input, schema of the tool)."""
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32, session="s"))
    server = _server(tmp_path)
    found = [
        (tool.name, name, tool.input_schema)
        for tool in await server.list_tools()
        for name, schema in tool.input_schema.get("properties", {}).items()
        if _of_types(schema) & {"integer", "number"}
    ]
    assert len(found) > 50, "the walk over the schemas found too little"
    yield server, found


def _arguments(tool: str, name: str, schema: Any, value: Any) -> dict[str, Any]:
    required = {key: REQUIRED[key] for key in schema.get("required", [])}
    if "array" in _of_types(schema["properties"][name]):
        value = [value]
    return {**required, **NEEDS.get(f"{tool}.{name}", {}), name: value}


async def _answer(client: Client, tool: str, arguments: dict[str, Any]) -> tuple[bool, str]:
    """What Claude gets over MCP: (is it an error, the text)."""
    result = await client.call_tool(tool, arguments)
    block = result.content[0]
    assert isinstance(block, TextContent)
    return bool(result.is_error), block.text


async def test_true_and_false_are_refused_with_the_reason(
    inputs: tuple[MCPServer, list[tuple[str, str, Any]]], tmp_path: Path
) -> None:
    server, found = inputs
    wrong = []
    calls = []
    async with Client(server) as client:
        for tool, name, schema in found:
            lists = "array" in _of_types(schema["properties"][name])
            # A list may also arrive as JSON text, which the SDK parses, or hold a right item.
            sent: list[Any] = [_arguments(tool, name, schema, value) for value in (True, False)]
            if lists:
                sent += [{**sent[0], name: text} for text in ("[true]", "[false]")]
                sent.append({**sent[0], name: [1, True]})
            for arguments in sent:
                is_error, text = await _answer(client, tool, arguments)
                calls.append(tool)
                # The answer names the input, then the reason; one error, nothing else.
                if not (
                    is_error
                    and f"1 validation error for {tool}Arguments\n{name}\n  {REFUSAL}" in text
                    and "nan" not in text.lower().split()
                    and "input_value=nan" not in text
                ):
                    wrong.append(f"{tool}.{name}={arguments[name]!r}: {text[:200]}")
    assert not wrong, "\n".join(wrong)
    # The call log: the same line for every input, "refused" with no chat and count 0.
    lines = call_log.CallLog(tmp_path / "log", actions=TOOL_ORDER).lines(1).lines
    assert [line.action for line in lines] == calls
    assert {(line.outcome, line.chat, line.count) for line in lines} == {
        (call_log.Outcome.REFUSED, "-", 0)
    }


@pytest.mark.parametrize("tool", ["read_messages", "search_in_files"])
@pytest.mark.parametrize("name", ["chat", "sender"])
async def test_the_word_true_is_still_text(tmp_path: Path, tool: str, name: str) -> None:
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32, session="s"))
    server = _server(tmp_path)
    arguments = {"chat": CHAT, "words": "word", name: "true"}
    if tool == "read_messages" and name == "sender":
        tool = "search_chat"
    if tool == "read_messages":
        del arguments["words"]  # it has no such input; the call would be refused for that
    async with Client(server) as client:
        is_error, text = await _answer(client, tool, arguments)
    # The reader's own answer for a chat or person it cannot find by this text.
    assert is_error and "validation error" not in text and REFUSAL not in text, text
    assert not text.startswith("Unknown input"), text


@pytest.mark.parametrize("right", [5, "5", 5.0])
async def test_right_numbers_reach_the_tool_unchanged(
    inputs: tuple[MCPServer, list[tuple[str, str, Any]]], right: int | float | str
) -> None:
    server, found = inputs
    for tool, name, schema in found:
        meta = server._tool_manager.get_tool(tool).fn_metadata  # type: ignore[union-attr]
        value = meta.validate_arguments(_arguments(tool, name, schema, right))[name]
        item = value[0] if isinstance(value, list) else value
        # Text stays text where the input takes text; a whole float stays a float where it may.
        assert item == 5 or item == "5", f"{tool}.{name}: {right!r} became {item!r}"
        assert not isinstance(item, bool)
