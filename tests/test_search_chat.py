"""`search_chat` through the in-process MCP server with a fake Telegram (functional spec 2.4)."""

from pathlib import Path

import pytest
from fakes import FakeTelegram
from mcp.types import CallToolResult
from test_read_messages import (
    EXCLUDED,
    channel,
    group,
    make,
    msg,
    newest_first,
    signed_in,  # noqa: F401 - autouse fixture
    text_of,
    utc_zone,  # noqa: F401 - autouse fixture
)

from tg_reader import formatting


async def search(server: object, **args: object) -> CallToolResult:
    result = await server.call_tool("search_chat", args)  # type: ignore[attr-defined]
    assert isinstance(result, CallToolResult)
    return result


def searches(fake: FakeTelegram) -> list[tuple[object, ...]]:
    return [args for name, args in fake.calls if name == "search_messages"]


@pytest.fixture
def fake() -> FakeTelegram:
    f = FakeTelegram()
    f.dialogs = [group(-1, "Test Group 1"), channel(-1001, "Test Channel", "test_channel_1")]
    return f


async def test_match_ignoring_case_shows_number_date_sender_text_and_link(
    fake: FakeTelegram,
) -> None:
    fake.messages[-1001] = [
        msg(9, "Other", link="https://t.me/test_channel_1/9"),
        msg(7, "The Budget is ready", link="https://t.me/test_channel_1/7"),
    ]
    result = await search(make(fake), chat=-1001, words="budget")
    assert not result.is_error
    assert text_of(result).split("\n") == [
        formatting.HEADER,
        "",
        "#7  2026-11-20 14:11  Alice Test (@alice_t)",
        "  The Budget is ready",
        "https://t.me/test_channel_1/7",
    ]
    assert searches(fake) == [(-1001, "budget", 20)]


async def test_match_without_link_says_no_link(fake: FakeTelegram) -> None:
    fake.messages[-1] = [msg(2, "budget plan")]
    assert text_of(await search(make(fake), chat=-1, words="BUDGET")).endswith("\nno link")


async def test_all_words_must_match_in_any_order(fake: FakeTelegram) -> None:
    fake.messages[-1] = [msg(3, "plan the budget"), msg(2, "budget only")]
    out = text_of(await search(make(fake), chat=-1, words="budget plan"))
    assert "#3" in out
    assert "#2" not in out


async def test_more_than_50_matches_gives_50_and_more_results(fake: FakeTelegram) -> None:
    fake.messages[-1] = newest_first(60, text="test message")
    result = await search(make(fake), chat=-1, words="test", limit=50)
    lines = text_of(result).split("\n")
    assert len([ln for ln in lines if ln.startswith("#")]) == 50
    assert lines[-1] == "More results may exist; ask for results before 2026-11-20 14:15:00."
    assert searches(fake) == [(-1, "test", 50)]


async def test_limit_above_50_is_read_as_50(fake: FakeTelegram) -> None:
    fake.messages[-1] = newest_first(60, text="test message")
    await search(make(fake), chat=-1, words="test", limit=80)
    assert searches(fake)[0][2] == 50


async def test_few_matches_have_no_more_line(fake: FakeTelegram) -> None:
    fake.messages[-1] = newest_first(3, text="test message")
    assert "More results" not in text_of(await search(make(fake), chat=-1, words="test"))


async def test_size_cap_stops_early_with_more_results(fake: FakeTelegram) -> None:
    fake.messages[-1] = newest_first(50, text="test " + "x" * 1900)
    out = text_of(await search(make(fake), chat=-1, words="test", limit=50))
    assert len(out) <= formatting.MAX_ANSWER
    assert out.split("\n")[-1].startswith("More results may exist; ask for results before ")
    assert out.count("\n#") < 50


async def test_excluded_chat_is_refused_and_never_reaches_the_fake(
    fake: FakeTelegram, tmp_path: Path
) -> None:
    path = tmp_path / "list.txt"
    path.write_text("-1 Test Group 1\n", encoding="utf-8")
    fake.messages[-1] = [msg(1, "budget")]
    result = await search(make(fake, path), chat=-1, words="budget")
    assert result.is_error is True
    assert text_of(result) == EXCLUDED
    assert searches(fake) == []


async def test_unknown_chat_is_reported(fake: FakeTelegram) -> None:
    result = await search(make(fake), chat=-999, words="budget")
    assert result.is_error is True
    assert text_of(result) == "Chat not found: -999."


async def test_no_match_text_has_no_header(fake: FakeTelegram) -> None:
    fake.messages[-1] = [msg(1, "hello")]
    out = text_of(await search(make(fake), chat=-1, words="budget"))
    assert out == 'No messages in this chat contain "budget".'
    assert formatting.HEADER not in out


async def test_only_read_operations_are_called(fake: FakeTelegram) -> None:
    fake.messages[-1] = [msg(1, "budget")]
    await search(make(fake), chat=-1, words="budget")
    allowed = {"connect", "get_me", "list_dialogs", "list_folders", "resolve_public",
               "search_messages", "disconnect"}  # fmt: skip
    assert {n for n, _ in fake.calls} <= allowed
