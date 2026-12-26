"""`search_chat` asked for voice or audio content names the tool that searches speech."""

from pathlib import Path

import pytest
from content_world import server_for
from fakes import FakeTelegram

from tg_reader import errors


@pytest.mark.parametrize("content", ["voice", "audio", " Voice ", "AUDIO"])
async def test_search_chat_names_search_in_voice_for_spoken_content(
    tmp_path: Path, content: str
) -> None:
    fake = FakeTelegram()
    result = await server_for(fake, tmp_path).call_tool(
        "search_chat", {"chat": 1, "content": content}
    )
    assert result.is_error  # type: ignore[union-attr]
    text = result.content[0].text  # type: ignore[union-attr]
    assert text == errors.SPOKEN_CONTENT
    assert text.startswith(errors.BAD_CONTENT)
    assert "search_in_voice" in text
    assert not fake.calls
