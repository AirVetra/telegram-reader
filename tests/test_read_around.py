"""Spec 017, `read_around` (tech spec 2.3, 2.5, 2.6 rules a, c, d): counts, the two requests,
the boundary lines and the marker. Fake Telegram only; synthetic names.
"""

import math
from pathlib import Path

import pytest
from fakes import FakeTelegram
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from test_read_messages import (
    group,
    make,
    msg,
    newest_first,
    signed_in,  # noqa: F401 - autouse fixture
    text_of,
    utc_zone,  # noqa: F401 - autouse fixture
)

from tg_reader import errors, formatting, service
from tg_reader.errors import InvalidInput

ASK = "Ask for between 0 and 25 messages before and after."
NEWEST = "This is the newest message in the chat."
START = "This is the start of the chat."


async def around(server: MCPServer, **args: object) -> CallToolResult:
    result = await server.call_tool("read_around", args)
    assert isinstance(result, CallToolResult)
    return result


def ids(text: str) -> list[int]:
    return [int(line.split()[0][1:]) for line in text.split("\n") if line.startswith("#")]


def reader_calls(fake: FakeTelegram) -> list[tuple[str, tuple[object, ...]]]:
    return [(n, a) for n, a in fake.calls if n in ("messages_up_to", "messages_after")]


@pytest.fixture
def fake() -> FakeTelegram:
    f = FakeTelegram()
    f.dialogs = [group(-1, "Test Group 1")]
    f.messages[-1] = newest_first(100)
    return f


async def test_defaults_two_requests_with_their_limits(fake: FakeTelegram) -> None:
    text = text_of(await around(make(fake), chat=-1, message=50))
    assert ids(text) == list(range(55, 44, -1))
    assert reader_calls(fake) == [
        ("messages_up_to", (-1, 50, 7)),
        ("messages_after", (-1, 50, 6, None)),
    ]


async def test_after_zero_still_asks_for_one_newer(fake: FakeTelegram) -> None:
    text = text_of(await around(make(fake), chat=-1, message=50, messages_after=0))
    assert ids(text) == [50, 49, 48, 47, 46, 45]
    assert ("messages_after", (-1, 50, 1, None)) in reader_calls(fake)
    assert NEWEST not in text


async def test_counts_checked_before_connecting(fake: FakeTelegram) -> None:
    """Row l: a bad count is refused before any connection; the fake records no call."""
    for args in ({"messages_before": 30}, {"messages_after": -1}, {"messages_after": 26}):
        result = await around(make(fake), chat=-1, message=50, **args)
        assert result.is_error is True
        assert text_of(result) == ASK
    assert fake.calls == []


async def test_non_whole_count_refused_with_text(fake: FakeTelegram) -> None:
    """Row m: 2.5 is not read as 2; the text is ours, not the SDK's."""
    result = await around(make(fake), chat=-1, message=50, messages_before=2.5)
    assert result.is_error is True
    assert text_of(result) == ASK
    assert fake.calls == []
    whole = await around(make(fake), chat=-1, message=50, messages_before=2.0, messages_after=0)
    assert ids(text_of(whole)) == [50, 49, 48]


@pytest.mark.parametrize("bad", [True, False, math.inf, -math.inf, math.nan, 0.5, 25.5, 26.0])
def test_validate_around_refuses(bad: float) -> None:
    with pytest.raises(InvalidInput) as caught:
        service.validate_around(bad, 0)
    assert caught.value.text == ASK
    with pytest.raises(InvalidInput):
        service.validate_around(0, bad)


def test_validate_around_gives_plain_ints() -> None:
    before, after = service.validate_around(25.0, 0)
    assert (before, after) == (25, 0)
    assert type(before) is int and type(after) is int


async def test_newest_line_from_newer_read(fake: FakeTelegram) -> None:
    """Row r: the newest line comes from the newer read only. Near the start the older read is
    short, and that must not give the newest line."""
    server = make(fake)
    near_start = text_of(await around(server, chat=-1, message=3))
    assert NEWEST not in near_start
    assert near_start.split("\n")[-1] == START
    near_newest = text_of(await around(server, chat=-1, message=98))
    assert near_newest.split("\n")[:3] == [formatting.HEADER, NEWEST, ""]
    assert START not in near_newest
    middle = text_of(await around(server, chat=-1, message=50))
    assert NEWEST not in middle and START not in middle


async def test_exactly_at_the_newest_and_the_first(fake: FakeTelegram) -> None:
    server = make(fake)
    newest = text_of(await around(server, chat=-1, message=95))  # 100 is the fifth newer
    assert NEWEST in newest
    assert ids(newest)[0] == 100
    almost = text_of(await around(server, chat=-1, message=94))  # 99 shown, 100 exists
    assert NEWEST not in almost
    first = text_of(await around(server, chat=-1, message=6))  # 1 is the fifth older
    assert first.endswith(START)
    assert ids(first)[-1] == 1
    second = text_of(await around(server, chat=-1, message=7))
    assert START not in second


async def test_both_lines_in_a_short_chat() -> None:
    fake = FakeTelegram()
    fake.dialogs = [group(-1, "Test Group 1")]
    fake.messages[-1] = newest_first(3)
    lines = text_of(await around(make(fake), chat=-1, message=2)).split("\n")
    assert lines[:2] == [formatting.HEADER, NEWEST]
    assert lines[-2:] == ["", START]
    assert ids("\n".join(lines)) == [3, 2, 1]


async def test_target_line_ends_with_the_marker() -> None:
    """R6: a sender whose name imitates the marker does not move it; the target's own first
    line ends with " (this message)"."""
    fake = FakeTelegram()
    fake.dialogs = [group(-1, "Test Group 1")]
    fake.messages[-1] = [
        msg(3, sender_name="Mallory Test (this message)", sender_username=None),
        msg(2, reply_to=1),
        msg(1),
    ]
    lines = text_of(await around(make(fake), chat=-1, message=2)).split("\n")
    target = lines.index("#2  2026-11-20 14:06  Alice Test (@alice_t) (this message)")
    assert lines[target + 1 : target + 4] == ["reply to 1", "  text 2", "no link"]
    marked = [line for line in lines if line.startswith("#") and line.endswith("(this message)")]
    assert marked[1] == lines[target]


@pytest.mark.parametrize("number", [0, -1, 2_147_483_648])
async def test_number_out_of_range_makes_no_request(fake: FakeTelegram, number: int) -> None:
    result = await around(make(fake), chat=-1, message=number)
    assert result.is_error is True
    assert text_of(result) == errors.NO_MESSAGE_NUMBER
    assert reader_calls(fake) == []


async def test_missing_message_makes_no_second_request(fake: FakeTelegram) -> None:
    fake.messages[-1] = [m for m in fake.messages[-1] if m.id != 52]
    server = make(fake)
    for number in (500, 52):
        assert text_of(await around(server, chat=-1, message=number)) == errors.NO_MESSAGE_NUMBER
    assert [n for n, _ in reader_calls(fake)] == ["messages_up_to", "messages_up_to"]


async def test_unknown_chat(fake: FakeTelegram, tmp_path: Path) -> None:
    # Changed on purpose (fail closed): an empty list; a missing one refuses.
    empty_list = tmp_path / "empty.txt"
    empty_list.touch()
    result = await around(make(fake, empty_list), chat=999, message=5)
    assert text_of(result) == "Chat not found: 999."
    assert reader_calls(fake) == []


LONG = "x" * 1500
SHORTENED = errors.SHORTENED_WINDOW


@pytest.fixture
def long_fake() -> FakeTelegram:
    f = FakeTelegram()
    f.dialogs = [group(-1, "Test Group 1")]
    f.messages[-1] = newest_first(100, text=LONG)
    return f


async def long_window(fake: FakeTelegram, **args: object) -> str:
    text = text_of(await around(make(fake), chat=-1, **args))
    assert len(text) <= formatting.MAX_ANSWER
    return text


async def test_shortening_drops_furthest_first(long_fake: FakeTelegram) -> None:
    """Row i: the target stays; the messages kept are the closest ones, not the newest ones.
    Near the start (0 before, 25 after at message 1) the oldest message is the target."""
    text = await long_window(long_fake, message=1, messages_before=0, messages_after=25)
    shown = ids(text)
    assert shown[-1] == 1
    assert 1 < len(shown) < 26
    assert shown == list(range(len(shown), 0, -1))
    assert text.split("\n")[-3:] == [START, "", SHORTENED]


async def test_shortening_near_the_newest(long_fake: FakeTelegram) -> None:
    text = await long_window(long_fake, message=100, messages_before=25, messages_after=0)
    shown = ids(text)
    assert shown[0] == 100
    assert shown == list(range(100, 100 - len(shown), -1))
    assert len(shown) < 26
    lines = text.split("\n")
    assert lines[:2] == [formatting.HEADER, NEWEST]
    assert lines[-1] == SHORTENED and START not in text


async def test_tie_keeps_the_newer_first(long_fake: FakeTelegram) -> None:
    text = await long_window(long_fake, message=50, messages_before=25, messages_after=25)
    shown = ids(text)
    assert 50 in shown and len(shown) < 51
    newer = [n for n in shown if n > 50]
    older = [n for n in shown if n < 50]
    assert len(newer) == len(shown) // 2 and len(older) == (len(shown) - 1) // 2
    assert shown == list(range(50 + len(newer), 50 - len(older) - 1, -1))
    assert text.endswith(SHORTENED)


async def test_boundary_line_only_when_its_message_is_shown(long_fake: FakeTelegram) -> None:
    """Row j: a boundary line goes when shortening leaves out the message that touches it."""
    server = make(long_fake)
    newest = text_of(await around(server, chat=-1, message=75, messages_after=25))
    assert 100 not in ids(newest) and NEWEST not in newest and SHORTENED in newest
    start = text_of(await around(server, chat=-1, message=26, messages_before=25, messages_after=0))
    assert 1 not in ids(start) and START not in start and SHORTENED in start
    kept = text_of(await around(server, chat=-1, message=1, messages_before=0, messages_after=25))
    assert START in kept and kept.endswith(SHORTENED)
