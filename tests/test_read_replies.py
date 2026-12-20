"""Spec 017, `read_replies` on the history path (tech spec 2.4 steps 1-4 and 6-8, 2.5, 2.6):
the limit, the answered message, the paging check, the scan in chunks with its cap, and the
answer layout. Fake Telegram only; synthetic names.
"""

import logging
import math

import pytest
from fakes import FakeTelegram
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from test_read_messages import (
    group,
    make,
    msg,
    signed_in,  # noqa: F401 - autouse fixture
    text_of,
    utc_zone,  # noqa: F401 - autouse fixture
)

from tg_reader import formatting, service
from tg_reader.errors import FloodWait, InvalidInput, TgError
from tg_reader.telegram.models import ChatInfo, ChatKind, MessageInfo

ASK = "Ask for between 1 and 100 replies."
NOT_A_REPLY = "That is not a reply to this message."
NO_REPLIES = "No replies to this message."
NO_NUMBER = "No message with this number in this chat."
SHORTENED = "Shortened: some of the replies are left out."


async def replies(server: MCPServer, **args: object) -> CallToolResult:
    result = await server.call_tool("read_replies", args)
    assert isinstance(result, CallToolResult)
    return result


def ids(text: str) -> list[int]:
    return [int(line.split()[0][1:]) for line in text.split("\n") if line.startswith("#")]


def chat_of(*messages: MessageInfo) -> list[MessageInfo]:
    return sorted(messages, key=lambda m: m.id, reverse=True)


def plain(first: int, last: int) -> list[MessageInfo]:
    return [msg(n) for n in range(first, last + 1)]


def afters(fake: FakeTelegram) -> list[tuple[object, ...]]:
    return [args for name, args in fake.calls if name == "messages_after"]


@pytest.fixture
def fake() -> FakeTelegram:
    f = FakeTelegram()
    f.dialogs = [group(-1, "Test Group 1")]
    return f


async def test_only_direct_replies(fake: FakeTelegram) -> None:
    """Row e: 51, 52 and 60 reply to 50, 61 replies to 60; only 60, 52, 51, newest first."""
    fake.messages[-1] = chat_of(
        *plain(1, 50),
        msg(51, reply_to=50),
        msg(52, reply_to=50),
        *plain(53, 59),
        msg(60, reply_to=50),
        msg(61, reply_to=60),
    )
    text = text_of(await replies(make(fake), chat=-1, message=50))
    lines = text.split("\n")
    assert lines[:4] == [formatting.HEADER, "", "Replies to message 50", lines[3]]
    assert lines[3].startswith("#50  ")
    assert ids(text) == [50, 60, 52, 51]
    assert "More replies" not in text


async def test_limit_checked_before_connecting(fake: FakeTelegram) -> None:
    for bad in (0, 101, 2.5):
        result = await replies(make(fake), chat=-1, message=50, limit=bad)
        assert result.is_error is True
        assert text_of(result) == ASK
    assert fake.calls == []


@pytest.mark.parametrize("bad", [True, False, math.inf, math.nan, 0, 0.5, 100.5, 101])
def test_validate_replies_refuses(bad: float) -> None:
    with pytest.raises(InvalidInput) as caught:
        service.validate_replies(bad)
    assert caught.value.text == ASK


def test_validate_replies_gives_plain_int() -> None:
    value = service.validate_replies(20.0)
    assert value == 20 and type(value) is int


async def test_missing_message_and_out_of_range(fake: FakeTelegram) -> None:
    fake.messages[-1] = chat_of(*plain(1, 10))
    server = make(fake)
    for number in (500, 0, 2_147_483_648):
        result = await replies(server, chat=-1, message=number)
        assert (result.is_error, text_of(result)) == (True, NO_NUMBER)
    assert afters(fake) == []


async def test_no_replies_has_no_header(fake: FakeTelegram) -> None:
    fake.messages[-1] = chat_of(*plain(1, 10))
    result = await replies(make(fake), chat=-1, message=5)
    assert (result.is_error, text_of(result)) == (False, NO_REPLIES)


async def test_paging_number_must_be_a_direct_reply(fake: FakeTelegram) -> None:
    """Row n: a paging number that is a message but not a direct reply is refused; a number
    not above the message is refused without a request."""
    fake.messages[-1] = chat_of(
        *plain(1, 50), msg(51, reply_to=50), msg(52, reply_to=51), msg(53, reply_to=50)
    )
    server = make(fake)
    for paging in (52, 50, 40, 2_147_483_648, 500):
        result = await replies(server, chat=-1, message=50, before_message=paging)
        assert (result.is_error, text_of(result)) == (True, NOT_A_REPLY), paging
    paged = [args for name, args in fake.calls if name == "messages_up_to" and args[1] != 50]
    assert [args[1] for args in paged] == [52, 500]
    assert afters(fake) == []
    ok = await replies(server, chat=-1, message=50, before_message=53)
    assert ids(text_of(ok)) == [50, 51]


async def test_more_and_paging_stop_at_b(fake: FakeTelegram) -> None:
    fake.messages[-1] = chat_of(*plain(1, 50), *(msg(n, reply_to=50) for n in range(51, 81)))
    server = make(fake)
    first = text_of(await replies(server, chat=-1, message=50, limit=20))
    assert ids(first) == [50, *range(80, 60, -1)]
    assert first.split("\n")[-1] == "More replies exist; ask for replies before message 61."
    second = text_of(await replies(server, chat=-1, message=50, limit=20, before_message=61))
    assert ids(second) == [50, *range(60, 50, -1)]
    assert "More replies" not in second


async def test_scan_cap_gives_window_line(
    fake: FakeTelegram, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Row o: with the cap patched to 5, replies after the fifth message are not looked at,
    and the answer says where the look stopped."""
    monkeypatch.setattr(service, "REPLIES_SCAN_CAP", 5)
    fake.messages[-1] = chat_of(
        *plain(1, 10), msg(11, reply_to=10), *plain(12, 15), msg(16, reply_to=10), *plain(17, 30)
    )
    server = make(fake)
    text = text_of(await replies(server, chat=-1, message=10))
    assert ids(text) == [10, 11]
    assert text.split("\n")[-1] == "Only the first 3,000 messages after message 15 were checked."
    assert afters(fake) == [(-1, 10, 5, None)]
    fake.messages[-1] = chat_of(*plain(1, 30))
    none = text_of(await replies(server, chat=-1, message=10))
    assert none == f"{NO_REPLIES}\nOnly the first 3,000 messages after message 15 were checked."


async def test_scan_reaching_the_end_has_no_window_line(fake: FakeTelegram) -> None:
    fake.messages[-1] = chat_of(*plain(1, 10), msg(11, reply_to=10))
    text = text_of(await replies(make(fake), chat=-1, message=10))
    assert "were checked" not in text
    assert afters(fake) == [(-1, 10, 100, None)]


async def test_flood_wait_repeats_one_chunk(fake: FakeTelegram) -> None:
    """Row t: a wait on the third chunk repeats only that chunk; no `after` value is asked
    for twice except the chunk that waited."""
    fake.messages[-1] = chat_of(*plain(1, 10), *plain(11, 260), msg(261, reply_to=10))
    fake.sequences["messages_after"] = [None, None, FloodWait(3), None]
    text = text_of(await replies(make(fake), chat=-1, message=10))
    assert ids(text) == [10, 261]
    assert [args[1] for args in afters(fake)] == [10, 110, 210, 210]


async def test_long_replies_are_shortened_oldest_out(fake: FakeTelegram) -> None:
    fake.messages[-1] = chat_of(
        msg(1, "x" * 1990), *(msg(n, "y" * 1990, reply_to=1) for n in range(2, 32))
    )
    text = text_of(await replies(make(fake), chat=-1, message=1, limit=30))
    assert len(text) <= 40_000
    shown = ids(text)
    assert shown[0] == 1 and shown[1] == 31 and len(shown) < 31
    lines = text.split("\n")
    assert lines[-2:] == [
        SHORTENED,
        f"More replies exist; ask for replies before message {shown[-1]}.",
    ]


# Slice 4: supergroup reply threads (tech spec 2.4 step 5).
SUPER = ChatInfo(-1000000000002, ChatKind.SUPERGROUP, "Test Supergroup", None, False)


@pytest.fixture
def super_fake() -> FakeTelegram:
    f = FakeTelegram()
    f.dialogs = [SUPER]
    return f


@pytest.mark.parametrize(
    ("answered", "root"),
    [
        (msg(60, reply_to=55, reply_top=50), 50),
        (msg(60, reply_to=55), 55),
        (msg(60), 60),
    ],
    ids=["top", "parent", "itself"],
)
async def test_root_choice(super_fake: FakeTelegram, answered: MessageInfo, root: int) -> None:
    super_fake.messages[SUPER.chat_id] = chat_of(*plain(1, 59), answered)
    await replies(make(super_fake), chat=SUPER.chat_id, message=60)
    assert afters(super_fake)[0] == (SUPER.chat_id, 60, 100, root)


async def test_no_thread_outside_supergroups(fake: FakeTelegram) -> None:
    fake.messages[-1] = chat_of(*plain(1, 59), msg(60, reply_to=55, reply_top=50))
    await replies(make(fake), chat=-1, message=60)
    assert [a[3] for a in afters(fake)] == [None]


async def test_reply_to_a_reply_found_through_root(super_fake: FakeTelegram) -> None:
    """Row f: 61 answers 60, which answers the thread's first message 50; Telegram files 61
    under 50's thread only, so 61 is found by asking for the root's thread."""
    super_fake.messages[SUPER.chat_id] = chat_of(
        *plain(1, 50),
        msg(60, reply_to=50),
        msg(61, reply_to=60, reply_top=50),
        msg(62, reply_to=50),
    )
    text = text_of(await replies(make(super_fake), chat=SUPER.chat_id, message=60))
    assert ids(text) == [60, 61]


THREAD_CHAT = (*plain(1, 50), msg(51, reply_to=50), msg(52, reply_to=51, reply_top=50))


@pytest.mark.parametrize("name", ["MsgIdInvalid", "PeerIdInvalid"])
async def test_fallback_only_on_refused_thread(
    super_fake: FakeTelegram, caplog: pytest.LogCaptureFixture, name: str
) -> None:
    """Row q: a refused first thread request gives the history from the message again; the
    warning holds the error name only; any other error is raised, with no history request."""
    super_fake.messages[SUPER.chat_id] = chat_of(*THREAD_CHAT)
    super_fake.sequences["messages_after"] = [TgError(name)]
    with caplog.at_level(logging.DEBUG):
        text = text_of(await replies(make(super_fake), chat=SUPER.chat_id, message=51))
    assert ids(text) == [51, 52]
    assert afters(super_fake) == [(SUPER.chat_id, 51, 100, 50), (SUPER.chat_id, 51, 100, None)]
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and name in warnings[0]
    assert not any(ch.isdigit() for ch in warnings[0])

    other = FakeTelegram()
    other.dialogs = [SUPER]
    other.messages[SUPER.chat_id] = chat_of(*THREAD_CHAT)
    other.sequences["messages_after"] = [TgError("ChannelPrivate")]
    result = await replies(make(other), chat=SUPER.chat_id, message=51)
    assert result.is_error
    assert [a[3] for a in afters(other)] == [50]


async def test_no_fallback_after_thread_worked(super_fake: FakeTelegram) -> None:
    """Row q: once a thread request succeeded, a later refusal is raised, not hidden."""
    super_fake.messages[SUPER.chat_id] = chat_of(
        *plain(1, 50), *(msg(n, reply_to=50) for n in range(51, 201))
    )
    super_fake.sequences["messages_after"] = [None, TgError("MsgIdInvalid")]
    result = await replies(make(super_fake), chat=SUPER.chat_id, message=50)
    assert result.is_error
    assert [a[3] for a in afters(super_fake)] == [50, 50]
