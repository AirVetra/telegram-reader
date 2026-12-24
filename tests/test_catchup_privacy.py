"""Spec 041, safety (functional 2.5): an excluded or closed chat is in no part of a `per_chat`
answer, gets no message request, and nothing is marked as read. The canary word stands in
the names and texts of the hidden chats.

@spec: 041-what-i-missed
"""

from pathlib import Path

import pytest
from catchup_world import ask, chat, in_lines, msg, person, reads, world
from default_access_world import call, lists
from fakes import FakeTelegram, FakeTopic
from mcp.server.mcpserver import MCPServer

from tg_reader import errors
from tg_reader.server import build_server
from tg_reader.telegram.models import ChatInfo, ChatKind

CANARY = "zqcanary"
OPEN = person(1, count=2, mark=1)
EXCLUDED = person(555001, f"{CANARY} Excluded Test", count=7777, mentions=8888)
CLOSED = person(555002, f"{CANARY} Closed Test", count=6666)


def scene(*extra: ChatInfo) -> FakeTelegram:
    texts = {1: [msg(2)]}
    for hidden in (EXCLUDED, CLOSED):
        texts[hidden.chat_id] = [msg(5, text=f"{CANARY} text")]
    return world(OPEN, *extra, texts=texts)


def server_with_clock(fake: FakeTelegram, path: Path, clock: list[float]) -> MCPServer:
    async def no_sleep(_: float) -> None:
        return None

    return build_server(lambda _creds: fake, no_sleep, path, lambda: clock[0])


async def seeded(tmp_path: Path, fake: FakeTelegram) -> tuple[MCPServer, list[float]]:
    """Review mode records the chats there are now; `CLOSED` comes later, so it is closed."""
    clock = [0.0]
    path = lists(tmp_path, opened="mode: review\n", excluded=f"{EXCLUDED.chat_id}\n")
    server = server_with_clock(fake, path, clock)
    assert not (await call(server, "read_messages", chat=OPEN.chat_id))[0]
    fake.add_chat(CLOSED)
    clock[0] += 1000  # past the 60-second chat-list cache
    fake.calls.clear()
    return server, clock


def nothing_of_the_hidden_chats(text: str) -> None:
    for part in (CANARY, "555001", "555002", "7777", "8888", "6666"):
        assert part not in text.casefold(), part


@pytest.mark.parametrize(
    "args",
    [
        {"per_chat": 3},
        {"per_chat": 3, "limit": 1},
        {"per_chat": 3, "include_muted": True},
        {"per_chat": 3, "chat": "Test"},
        {"per_chat": 3, "chats": [1, 555001, 555002]},
    ],
)
async def test_an_excluded_and_a_closed_chat_are_in_no_part(
    tmp_path: Path, args: dict[str, object]
) -> None:
    fake = scene(EXCLUDED)
    server, _ = await seeded(tmp_path, fake)
    is_error, text = await call(server, "unread_chats", **args)
    assert not is_error
    assert len(in_lines(text)) == 1
    nothing_of_the_hidden_chats(text)
    assert "Not covered" not in text
    assert [r[0] for r in reads(fake)] == [1]


async def test_the_numbers_for_the_next_part_never_hold_a_hidden_chat(tmp_path: Path) -> None:
    second = person(2, "Boris Test", count=1, hours=2)
    fake = scene(EXCLUDED, second)
    server, _ = await seeded(tmp_path, fake)
    _, text = await call(server, "unread_chats", per_chat=1, limit=1)
    assert "Not covered: 1 chat.\n" in text
    assert "chats [2] for the next part." in text
    nothing_of_the_hidden_chats(text)


async def test_chats_naming_only_hidden_and_unknown_numbers_finds_nothing(
    tmp_path: Path,
) -> None:
    fake = scene(EXCLUDED)
    server, _ = await seeded(tmp_path, fake)
    answer = await call(server, "unread_chats", per_chat=3, chats=[555001, 555002, 999])
    assert answer == (False, "No chats found for these numbers.")
    assert reads(fake) == []


@pytest.mark.parametrize("broken", [None, "Maria Test\n"])
async def test_a_missing_or_broken_exclusion_list_sends_nothing(
    tmp_path: Path, broken: str | None
) -> None:
    fake = scene()
    path = lists(tmp_path, excluded=broken)
    if broken is None:
        path.unlink()
    server = server_with_clock(fake, path, [0.0])
    with_messages = await call(server, "unread_chats", per_chat=3)
    assert with_messages == await call(server, "unread_chats")
    assert with_messages[0]
    assert fake.calls == []


async def test_only_the_requests_of_today_are_sent_and_nothing_is_marked(
    tmp_path: Path,
) -> None:
    plain, catchup = scene(), scene()
    await ask(plain, tmp_path / "a")
    await ask(catchup, tmp_path / "b", per_chat=3)
    before = {name for name, _ in plain.calls}
    assert {name for name, _ in catchup.calls} == before | {"read_messages"}
    assert catchup.write_requests == []


async def test_a_forum_with_an_excluded_topic_keeps_the_count_note_and_reads_nothing(
    tmp_path: Path,
) -> None:
    forum = chat(-7, ChatKind.SUPERGROUP, "Garden Club Test", count=4, forum=True)
    fake = world(forum, texts={-7: [msg(9, text=f"{CANARY} seeds", topic_id=3)]})
    fake.topics[forum.chat_id] = {3: FakeTopic(f"{CANARY} topic")}
    _, text = await ask(fake, tmp_path, excluded="topic: -7 3\n", per_chat=3)
    assert in_lines(text) == [
        "In: Garden Club Test (chat -7), supergroup, unread in topics: 0 "
        "(Telegram's counter for the whole group: 4), mentions 0  "
        f"{errors.TOPIC_COUNT_NOTE}"
    ]
    assert CANARY not in text
    assert reads(fake) == []
