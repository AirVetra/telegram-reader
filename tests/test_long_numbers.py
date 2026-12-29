"""The other places: text of digits only, longer than Python reads, gives the
usual refusal and never an unexpected error.

@spec: 071-person-card
"""

from pathlib import Path

import pytest
from mcp.types import CallToolResult
from pinned_world import BOOKS, GARDEN, scene, serve
from readable_world import CREDS
from test_read_messages import text_of

from tg_reader import link_input, secrets_store
from tg_reader.commands import calls
from tg_reader.errors import InvalidInput

LONG = "9" * 5000


@pytest.mark.parametrize(
    ("tool", "args", "expected"),
    [
        ("unread_chats", {"chat": LONG}, None),
        ("search_chat", {"chat": GARDEN.chat_id, "words": "a", "topic": LONG}, "topic"),
        ("read_messages", {"chat": GARDEN.chat_id, "topic": LONG}, "topic"),
        ("read_messages", {"chat": "https://t.me/c/57/3/9", "topic": LONG}, ""),
    ],
    ids=["unread_chats", "search_chat", "read_messages", "link and topic"],
)
async def test_digits_past_what_python_reads(
    tmp_path: Path, tool: str, args: dict[str, object], expected: str | None
) -> None:
    secrets_store.save(CREDS)
    fake = scene()

    result = await serve(fake, tmp_path).call_tool(tool, args)

    assert isinstance(result, CallToolResult)
    text = text_of(result)
    assert "Unexpected error" not in text and "ValueError" not in text, text[:300]
    if expected is None:  # no chat matched: an ordinary answer
        assert not result.is_error and BOOKS.name not in text, text[:300]
    elif expected:
        assert expected in text.casefold(), text[:300]


def test_a_link_number_of_too_many_digits_is_refused() -> None:
    with pytest.raises(InvalidInput):
        link_input.parse(f"https://t.me/city_news_test/{'0' * 30}7")


def test_calls_refuses_days_of_thousands_of_digits() -> None:
    assert calls._days([LONG]) is None
