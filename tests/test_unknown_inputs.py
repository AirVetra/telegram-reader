"""An input that a tool does not have is refused, not ignored: an ignored filter gives a wrong
answer."""

import datetime
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeTelegram
from mcp.types import CallToolResult

from tg_reader.call_log import LOG_NAME, CallLog
from tg_reader.server import build_server

VALUE = "walrus-value"


def _no_client(_creds: object) -> Any:
    raise AssertionError("an unknown input must be refused before Telegram is asked")


async def _server(tmp_path: Path, factory: Any = _no_client) -> Any:
    now = datetime.datetime(2026, 12, 26, 12, 0).astimezone()
    probe = build_server(_no_client, exclusion_path=tmp_path / "none.txt")
    names = [tool.name for tool in await probe.list_tools()]
    log = CallLog(tmp_path, lambda: now, actions=names)
    path = tmp_path / "excluded-chats.txt"
    path.touch()
    return build_server(factory, exclusion_path=path, call_log=log)


def _text(result: object) -> str:
    assert isinstance(result, CallToolResult)
    assert result.is_error
    return result.content[0].text  # type: ignore[union-attr]


async def test_every_tool_refuses_an_unknown_input(tmp_path: Path) -> None:
    server = await _server(tmp_path)
    tools = await server.list_tools()
    assert len(tools) == 39  # spec 074
    for tool in tools:
        text = _text(await server.call_tool(tool.name, {"surprise": VALUE}))
        assert text.startswith("Unknown input: surprise. Nothing was done."), tool.name
        assert VALUE not in text, tool.name
        valid = list(tool.input_schema.get("properties", {}))
        expected = f"Valid inputs: {', '.join(valid)}." if valid else "This tool takes no inputs."
        assert text.endswith(expected), tool.name
    lines = (tmp_path / LOG_NAME).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 39  # spec 074
    assert all("refused" in line for line in lines)
    assert VALUE not in "".join(lines) and "surprise" not in "".join(lines)


async def test_a_valid_input_next_to_an_unknown_one_does_nothing(tmp_path: Path) -> None:
    server = await _server(tmp_path)
    text = _text(
        await server.call_tool("read_messages", {"chat": 4200, "messages": "[118]", "x": 1})
    )
    assert text.startswith("Unknown inputs: messages, x. Nothing was done. Valid inputs: chat, ")
    assert "118" not in text and "4200" not in text


async def test_a_long_or_odd_name_is_cut(tmp_path: Path) -> None:
    server = await _server(tmp_path)
    arguments = {"a\nb" + "c" * 100: 1} | {f"k{n}": 1 for n in range(8)}
    text = _text(await server.call_tool("status", arguments))
    assert "\n" not in text
    assert "ab" + "c" * 38 + ", k0, k1, k2, k3 and 4 more." in text
    assert "c" * 39 not in text


@pytest.mark.parametrize("arguments", [{}, {"text": "Anna"}])
async def test_known_inputs_go_on(tmp_path: Path, arguments: dict[str, Any]) -> None:
    server = await _server(tmp_path, lambda _creds: FakeTelegram())
    result = await server.call_tool("status" if not arguments else "find_chats", arguments)
    assert "Unknown input" not in result.content[0].text  # type: ignore[union-attr]


async def test_a_name_with_no_printable_character_is_still_named(tmp_path: Path) -> None:
    server = await _server(tmp_path)
    text = _text(await server.call_tool("status", {"\n\x00": 1}))
    assert text.startswith("Unknown input: (not printable). Nothing was done.")


# Some clients put fields of their own into the arguments. These are left out without a word.
CLIENT_FIELDS = ["_meta", "toolCallId", "conversation_id", "sessionId", "chatInput", "action"]


@pytest.mark.parametrize("field", CLIENT_FIELDS)
@pytest.mark.parametrize(("tool", "args"), [("status", {}), ("find_chats", {"text": "Anna"})])
async def test_a_client_field_changes_nothing(
    tmp_path: Path, field: str, tool: str, args: dict[str, Any]
) -> None:
    server = await _server(tmp_path, lambda _creds: FakeTelegram())
    given = args | {field: VALUE}
    kept = dict(given)

    without = await server.call_tool(tool, args)
    with_field = await server.call_tool(tool, given)

    assert with_field.is_error == without.is_error  # type: ignore[union-attr]
    assert with_field.content == without.content  # type: ignore[union-attr]
    assert given == kept  # the caller's dictionary is not changed
    log = (tmp_path / LOG_NAME).read_text(encoding="utf-8")
    first, second = log.splitlines()
    # Without the time: the two calls can fall in two different seconds.
    assert first.split(" | ")[1:] == second.split(" | ")[1:]
    assert field not in log and VALUE not in log


async def test_a_client_field_does_not_hide_a_wrong_filter(tmp_path: Path) -> None:
    server = await _server(tmp_path)
    arguments = dict.fromkeys(CLIENT_FIELDS, VALUE) | {"chat": 4200, "messages": "[118]"}
    text = _text(await server.call_tool("read_messages", arguments))
    assert text.startswith("Unknown input: messages. Nothing was done. Valid inputs: chat, ")
    assert not any(field in text for field in CLIENT_FIELDS)
    log = (tmp_path / LOG_NAME).read_text(encoding="utf-8")
    assert "refused" in log and VALUE not in log
    assert not any(field in log for field in CLIENT_FIELDS)


async def test_no_tool_has_an_input_named_like_a_client_field(tmp_path: Path) -> None:
    server = await _server(tmp_path)
    for tool in await server.list_tools():
        assert not set(tool.input_schema.get("properties", {})) & set(CLIENT_FIELDS), tool.name
