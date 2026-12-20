"""The writer against the real MCP SDK path (spec 020, technical spec 2.5): what the SDK raises
and what the tool body sees, through `server.call_tool(name, arguments, context=None)`.

@spec: 020-local-call-log
"""

from pathlib import Path

import pytest
from call_log_world import GROUP, call, logged_server, read_log, scene
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from pydantic import ValidationError

from tg_reader import call_log, service


async def test_refused_argument_arrives_as_tool_error_with_validation_cause(
    tmp_path: Path,
) -> None:
    server, folder = logged_server(scene(), tmp_path)
    with pytest.raises(ToolError) as caught:
        await server.call_tool("read_messages", {"chat": GROUP.chat_id, "limit": 0}, context=None)
    assert type(caught.value) is ToolError
    assert isinstance(caught.value.__cause__, ValidationError)
    assert len(read_log(folder)) == 1


async def test_crash_arrives_as_unexpected_tool_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("synthetic crash")

    monkeypatch.setattr(service, "unread_chats", boom)
    server, folder = logged_server(scene(), tmp_path)
    with pytest.raises(UnexpectedToolError):
        await server.call_tool("unread_chats", {}, context=None)
    assert len(read_log(folder)) == 1


async def test_note_set_in_the_override_is_seen_inside_the_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[call_log.CallNote | None] = []
    original = service.find_chats

    async def spy(*args: object, **kwargs: object) -> object:
        seen.append(call_log.current_note.get())
        return await original(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(service, "find_chats", spy)
    server, _ = logged_server(scene(), tmp_path)
    await call(server, "find_chats", text="Client")
    assert len(seen) == 1 and seen[0] is not None
    assert call_log.current_note.get() is None  # reset after the call


async def test_tool_called_directly_uses_a_throwaway_note(tmp_path: Path) -> None:
    server, folder = logged_server(scene(), tmp_path)
    tool = server._tool_manager.get_tool("find_chats")  # type: ignore[attr-defined]
    assert tool is not None
    text = await tool.fn(text="Client")
    assert "Client Project X" in text
    assert read_log(folder) == []  # only `call_tool` writes
