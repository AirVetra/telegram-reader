"""Spec 042, fixes of the review: addresses at the cut (AC-14, AC-15), the end of a part
inside one second (2.6), empty texts with limits (AC-17) and a wrong type in all chats (AC-3).

@spec: 042-search-by-type
@regression
"""

import datetime
import re
from pathlib import Path
from typing import Any

import pytest
import search_windows_world
from content_world import (
    BOOKS,
    GARDEN,
    MARIA,
    NOW,
    call,
    file,
    global_page,
    msg,
    numbers,
    scene,
    server_for,
)
from rich_world import info, p, rich, t
from telethon.tl import types
from test_read_messages import signed_in, utc_zone  # noqa: F401 - autouse fixtures

from tg_reader import errors
from tg_reader.formatting import message_block
from tg_reader.telegram.models import (
    ChatInfo,
    ChatKind,
    GlobalPage,
    Link,
    MessageInfo,
    SearchCursor,
)

FILL = "x" * 2100
# (an early address, the address after the cut that the early one holds)
HELD = [
    ("https://example.org/docs.html", "https://example.org/docs"),
    ("https://shop.example.org", "example.org"),
    ("anna@example.org", "example.org"),
    ("https://example.org:8443/x", "https://example.org"),
]
FOLLOWED = ["?", "-", "%", "/", ".", ")"]


def u16(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2


def plain(body: str, *addresses: str) -> MessageInfo:
    """A message as the reader maps it, with one entity for every address, in order."""
    entities: list[Any] = []
    start = 0
    for address in addresses:
        at = body.index(address, start)
        start = at + len(address)
        kind = types.MessageEntityEmail if "@" in address else types.MessageEntityUrl
        entities.append(kind(u16(body[:at]), u16(address)))
    return info(1, text=body, entities=entities)


def rich_post(*parts: str | list[str]) -> MessageInfo:
    """A rich post: a `str` is plain words, a one-item list is a visible address."""
    blocks = [p(x) if isinstance(x, str) else p(types.TextAutoUrl(t(x[0]))) for x in parts]
    return info(1, rich(*blocks))


def link_rows(message: MessageInfo) -> list[str]:
    block = message_block(message, cut_links=True)
    return [line for line in block.split("\n") if line.startswith("Link: ")]


@pytest.mark.parametrize("early, late", HELD)
def test_an_address_held_by_an_earlier_one_is_still_listed(early: str, late: str) -> None:
    message = plain(f"🎲 see {early} {FILL} {late}", early, late)
    assert link_rows(message) == [f"Link: {late}"]
    assert link_rows(rich_post([early], FILL, [late])) == [f"Link: {late}"]


@pytest.mark.parametrize("mark", FOLLOWED)
def test_an_address_before_the_cut_gets_no_line_whatever_follows(mark: str) -> None:
    early = "https://example.org/a"
    assert link_rows(plain(f"did you see {early}{mark} {FILL}", early)) == []
    assert link_rows(rich_post(f"{FILL[:10]}", [early], mark + FILL)) == []


def test_the_cut_is_at_the_end_of_the_address() -> None:
    address = "https://example.org/a"
    for room, rows in ((0, []), (1, [f"Link: {address}"])):
        body = "y" * (2000 - len(address) - 1 + room) + f" {address} tail"
        assert link_rows(plain(body, address)) == rows


def test_an_address_shown_and_repeated_after_the_cut_gets_no_line() -> None:
    address = "https://example.org/a"
    assert link_rows(plain(f"{address} {FILL} {address}", address, address)) == []


@pytest.mark.parametrize(
    "before_cut, late",
    [
        (t("see https://example.org/docs.html soon"), "https://example.org/docs"),
        (t("mail anna@example.org"), "example.org"),
        (types.TextUrl(t("example.org mirror"), "https://mirror.example.net", 0), "example.org"),
    ],
)
def test_words_that_stand_elsewhere_in_a_rich_post_do_not_hide_a_link(
    before_cut: Any, late: str
) -> None:
    post = info(1, rich(p(before_cut), p(FILL), p(types.TextAutoUrl(t(late)))))
    assert f"Link: {late}" in link_rows(post)


async def test_a_cut_rich_post_in_a_link_search(tmp_path: Path) -> None:
    message = rich_post(["https://example.org/early"], FILL, ["https://example.org/late"])
    fake = scene()
    fake.messages[BOOKS.chat_id] = [message]
    fake.global_pages[None] = global_page((BOOKS, message))
    server = server_for(fake, tmp_path)
    for tool, args in (("search_chat", {"chat": BOOKS.chat_id}), ("search_all_chats", {})):
        answer = await call(server, tool, content="links", **args)
        assert "\nLink: https://example.org/late\n" in answer
        assert "\nLink: https://example.org/early" not in answer


# --- The end of a part inside one second -----------------------------------------------------

SECOND = NOW - datetime.timedelta(hours=1)
AFTER = SECOND + datetime.timedelta(seconds=1)


def next_before(answer: str) -> str:
    found = re.search(r"ask for results before ([0-9T :+-]+)", answer)
    assert found, answer
    return found.group(1).strip()


def moment(answer: str) -> datetime.datetime:
    """The next part's `before`; the tests run in UTC."""
    return datetime.datetime.fromisoformat(next_before(answer)).replace(tzinfo=datetime.UTC)


def slow(fake: Any, tmp_path: Path, seconds: float, **lists: str) -> Any:
    """A server over `fake` where every search request takes `seconds`."""
    clock = [0.0]
    answer_page = fake.content_page

    async def content_page(*args: Any, **kwargs: Any) -> Any:
        clock[0] += seconds
        return await answer_page(*args, **kwargs)

    fake.content_page = content_page
    fake.on_global_page = lambda: clock.__setitem__(0, clock[0] + seconds)
    return search_windows_world.serve(fake, tmp_path, clock=clock, **lists)


def asked(fake: Any) -> int:
    return len([c for c in fake.calls if c[0] in ("content_page", "search_global_page")])


def not_looked(moment_shown: datetime.datetime) -> str:
    return f"Some messages of {moment_shown:%Y-%m-%d %H:%M:%S} may not have been looked at."


def full_second(count: int, mine: int | None = None) -> Any:
    """`count` files of another sender in `SECOND`, number `mine` of them (in the order read)
    is the one-to-one partner's own; one older file of the partner."""
    fake = scene()
    files_ = [
        file(n, at=SECOND, sender=MARIA if count + 1 - n == mine else BOOKS)
        for n in range(count + 1, 1, -1)
    ]
    older = file(1, at=SECOND - datetime.timedelta(minutes=1), sender=MARIA)
    fake.messages[MARIA.chat_id] = [*files_, older]
    return fake


MINE: dict[str, Any] = {"chat": MARIA.chat_id, "content": "files", "sender": MARIA.chat_id}
EARLIER = SECOND - datetime.timedelta(seconds=1)


async def test_one_chat_moves_past_a_full_second(tmp_path: Path) -> None:
    """Every request uses more than the firm end. Telegram's `max_date` is inclusive, so the
    second part reads the same second again and moves one more second back."""
    fake = full_second(150)
    server = slow(fake, tmp_path, 100)
    answer = await search_windows_world.ok(server, "search_chat", before=AFTER.isoformat(), **MINE)
    for second in (SECOND, EARLIER):
        assert answer.split("\n")[-2] == not_looked(second)
        assert moment(answer) == second
        answer = await search_windows_world.ok(
            server, "search_chat", before=next_before(answer), **MINE
        )
    assert "#1  " in answer and "not looked at" not in answer


async def test_all_chats_moves_past_a_full_second(tmp_path: Path) -> None:
    fake = scene()
    fake.global_pages[None] = GlobalPage(
        global_page((BOOKS, file(2, at=SECOND))).hits, SearchCursor(1, None, 1), False
    )
    server = slow(fake, tmp_path, 100)
    args: dict[str, Any] = {"content": "files", "chat_type": "people"}
    first = await call_ok(server, before=AFTER.isoformat(), **args)
    assert first.split("\n")[0] == not_looked(SECOND)
    assert moment(first) == SECOND
    older = file(1, at=SECOND - datetime.timedelta(minutes=1))
    fake.global_pages[None] = global_page((MARIA, older))  # what `max_date` then gives
    second = await call_ok(server, before=next_before(first), **args)
    assert "#1  " in second and "not looked at" not in second


async def test_a_match_further_on_in_a_full_second_is_found(tmp_path: Path) -> None:
    fake = full_second(300, mine=151)
    answer = await search_windows_world.ok(
        slow(fake, tmp_path, 16), "search_chat", before=AFTER.isoformat(), **MINE
    )
    assert "#150  " in answer
    assert answer.split("\n")[-2] == not_looked(SECOND)
    assert moment(answer) == SECOND
    assert asked(fake) == 2


async def test_the_line_with_messages_around(tmp_path: Path) -> None:
    fake = full_second(300, mine=1)
    answer = await search_windows_world.ok(
        slow(fake, tmp_path, 16),
        "search_chat",
        before=AFTER.isoformat(),
        messages_before=1,
        **MINE,
    )
    assert answer.split("\n")[-2:] == [
        not_looked(SECOND),
        errors.more_results_before(f"{SECOND:%Y-%m-%d %H:%M:%S}"),
    ]


async def test_thousands_of_files_in_one_second_stop_at_the_firm_end(tmp_path: Path) -> None:
    fake = full_second(3500)
    answer = await search_windows_world.ok(
        slow(fake, tmp_path, 14), "search_chat", before=AFTER.isoformat(), **MINE
    )
    assert asked(fake) == 3
    assert answer.split("\n")[0] == not_looked(SECOND)
    assert moment(answer) == SECOND


async def test_a_sender_without_words_stops_at_the_firm_end(tmp_path: Path) -> None:
    fake = full_second(3500)
    answer = await call_ok(
        slow(fake, tmp_path, 14), content="files", sender=MARIA.chat_id, before=AFTER.isoformat()
    )
    assert asked(fake) == 3
    assert answer.endswith(errors.not_searched((MARIA.chat_id,)))


async def test_closed_chats_do_not_lift_the_limit(tmp_path: Path) -> None:
    newcomer = ChatInfo(-1001000000061, ChatKind.SUPERGROUP, "Nora Closed Test", None, False)
    fake = scene()
    fake.messages[MARIA.chat_id] = []
    cursors = [None, *[SearchCursor(n, None, n) for n in range(1, 30)]]
    for number, cursor in enumerate(cursors):
        hit = file(100 - number, hours=number + 2)
        fake.global_pages[cursor] = GlobalPage(
            global_page((newcomer, hit)).hits, SearchCursor(number + 1, None, number + 1), False
        )
    server = slow(fake, tmp_path, 6, opened="mode: review\n")
    await search_windows_world.ok(server, "read_messages", chat=MARIA.chat_id)  # records today
    fake.add_chat(newcomer)
    answer = await call_ok(server, content="files", before=NOW.isoformat())
    assert asked(fake) == 3
    assert "not looked at" not in answer


@pytest.mark.parametrize("before", [None, NOW.isoformat()], ids=["no-before", "before"])
async def test_a_normal_search_stops_at_fifteen_seconds(tmp_path: Path, before: str | None) -> None:
    fake = scene()
    fake.messages[MARIA.chat_id] = [file(n, hours=300 - n, sender=BOOKS) for n in range(250, 0, -1)]
    fake.global_pages[None] = GlobalPage(
        global_page((BOOKS, file(2, hours=3))).hits, SearchCursor(1, None, 1), False
    )
    server = slow(fake, tmp_path, 16)
    await search_windows_world.ok(server, "search_chat", before=before, **MINE)
    assert asked(fake) == 1
    fake.calls.clear()
    answer = await call_ok(server, content="files", chat_type="people", before=before)
    assert asked(fake) == 1
    assert "not looked at" not in answer


def timed(fake: Any, tmp_path: Path, *hits: MessageInfo) -> Any:
    """One all-chats page, more to come, after which the time of the search is over."""
    page = global_page(*[(BOOKS, m) for m in hits])
    fake.global_pages[None] = GlobalPage(page.hits, SearchCursor(1, None, 1), False)
    return slow(fake, tmp_path, 100)


async def test_an_all_chats_part_that_ends_by_time(tmp_path: Path) -> None:
    older = SECOND - datetime.timedelta(minutes=5)
    fake = scene()
    server = timed(fake, tmp_path, file(2, at=SECOND), file(1, at=older))
    answer = await call_ok(server, content="files")
    assert "#2  " in answer and "#1  " not in answer
    assert moment(answer) == older + datetime.timedelta(seconds=1)


async def call_ok(server: Any, **args: object) -> str:
    return await search_windows_world.ok(server, "search_all_chats", **args)


# --- Empty texts and a wrong type ------------------------------------------------------------


async def test_a_topic_is_a_limit_with_messages_around(tmp_path: Path) -> None:
    answer = await call(
        server_for(scene(), tmp_path), "search_chat", chat=GARDEN.chat_id, content="files",
        topic="Plants", messages_before=1,
    )  # fmt: skip
    assert answer == "No files in this chat with these limits."


async def test_a_type_of_chat_is_a_limit_with_a_sender(tmp_path: Path) -> None:
    answer = await call(
        server_for(scene(), tmp_path), "search_all_chats", content="files",
        sender=MARIA.chat_id, chat_type="people",
    )  # fmt: skip
    assert answer == "No files from this sender in your chats with these limits."


async def test_a_wrong_type_in_all_chats(tmp_path: Path) -> None:
    fake = scene()
    result = await server_for(fake, tmp_path).call_tool("search_all_chats", {"content": "videos"})
    assert result.is_error  # type: ignore[union-attr]
    assert result.content[0].text == errors.BAD_CONTENT  # type: ignore[union-attr]
    assert not fake.calls


# --- The third review ------------------------------------------------------------------------


def real_global(fake: Any, hits: list[tuple[ChatInfo, MessageInfo]], size: int = 100) -> None:
    """The all-chats search as Telegram pages it: newest first, `max_date` inclusive."""
    ordered = global_page(*hits).hits

    async def page(words: str, *, max_date: Any, cursor: Any, **_: Any) -> GlobalPage:
        fake.calls.append(("search_global_page",))
        if fake.on_global_page is not None:
            fake.on_global_page()
        left = [h for h in ordered if max_date is None or h.date <= max_date]
        end = (cursor.offset_id if cursor else 0) + size
        more = end < len(left)
        following = SearchCursor(end, None, end) if more else None
        return GlobalPage(tuple(left[end - size : end]), following, not more)

    fake.search_global_page = page


def one_second(count: int) -> Any:
    """`count` files sent in `SECOND` in the one-to-one chat, and one older file."""
    older = file(1, at=SECOND - datetime.timedelta(minutes=1), sender=MARIA)
    mine = [file(n, at=SECOND, sender=MARIA) for n in range(count + 1, 1, -1)]
    fake = scene()
    fake.messages[MARIA.chat_id] = [*mine, older]
    real_global(fake, [(MARIA, m) for m in fake.messages[MARIA.chat_id]])
    return fake


THREE_WAYS: list[tuple[str, dict[str, Any]]] = [
    ("search_chat", {"chat": MARIA.chat_id}),
    ("search_all_chats", {}),
    ("search_all_chats", {"sender": MARIA.chat_id}),
]


def not_shown(higher: bool) -> str:
    end = "; ask with a higher limit." if higher else "."
    return f"Some messages of {SECOND:%Y-%m-%d %H:%M:%S} are not shown{end}"


@pytest.mark.parametrize("tool, args", THREE_WAYS)
@pytest.mark.parametrize("count, limit", [(25, 20), (5, 3)])
async def test_a_second_bigger_than_the_limit_is_named(
    tmp_path: Path, tool: str, args: dict[str, Any], count: int, limit: int
) -> None:
    server = server_for(one_second(count), tmp_path)
    answer = await call(server, tool, content="files", limit=limit, **args)
    assert len(numbers(answer)) == limit
    assert answer.split("\n")[-2] == not_shown(higher=True)
    assert moment(answer) == SECOND
    whole = await call(server, tool, content="files", limit=50, **args)
    assert len(numbers(whole)) == count + (1 if count < 50 else 0)
    assert "not shown" not in whole


@pytest.mark.parametrize("tool, args", THREE_WAYS)
@pytest.mark.parametrize(
    "count, extra", [(55, {"limit": 50}), (15, {"messages_before": 1}), (55, {"limit": 500})]
)
async def test_a_second_bigger_than_the_largest_limit_is_named(
    tmp_path: Path, tool: str, args: dict[str, Any], count: int, extra: dict[str, Any]
) -> None:
    server = server_for(one_second(count), tmp_path)
    answer = await call(server, tool, content="files", **extra, **args)
    assert answer.split("\n")[-2] == not_shown(higher=False)


@pytest.mark.parametrize("tool, args", THREE_WAYS)
async def test_a_limit_that_ends_between_two_seconds_says_nothing(
    tmp_path: Path, tool: str, args: dict[str, Any]
) -> None:
    server = server_for(one_second(20), tmp_path)
    answer = await call(server, tool, content="files", **args)
    assert len(numbers(answer)) == 20 and "not shown" not in answer


@pytest.mark.parametrize("before", [None, AFTER.isoformat()], ids=["no-before", "before"])
async def test_closed_chats_with_the_newest_hits_are_passed(
    tmp_path: Path, before: str | None
) -> None:
    newcomer = ChatInfo(-1001000000061, ChatKind.SUPERGROUP, "Nora Closed Test", None, False)
    closed = [
        (newcomer, file(n, at=SECOND - datetime.timedelta(seconds=600 - n))) for n in range(2, 502)
    ]
    older = (MARIA, file(1, at=SECOND - datetime.timedelta(hours=1)))
    fake = scene()
    fake.messages[MARIA.chat_id] = []
    real_global(fake, [*closed, older])
    server = slow(fake, tmp_path, 6, opened="mode: review\n")
    await search_windows_world.ok(server, "read_messages", chat=MARIA.chat_id)  # records today
    fake.add_chat(newcomer)
    args: dict[str, Any] = {"content": "files"}
    answer = await call_ok(server, before=before, **args)
    moments = []
    for _ in range(4):
        if "#1  " in answer:
            break
        moments.append(moment(answer))
        answer = await call_ok(server, before=next_before(answer), **args)
    assert "#1  " in answer
    assert moments == sorted(set(moments), reverse=True)


@pytest.mark.parametrize("tool", ["search_chat", "search_all_chats"])
async def test_an_album_at_the_end_of_a_part_that_ran_out_of_time(
    tmp_path: Path, tool: str
) -> None:
    others = [
        file(n, at=NOW - datetime.timedelta(minutes=200 - n), sender=BOOKS)
        for n in range(103, 5, -1)
    ]
    album = [
        file(n, at=SECOND - datetime.timedelta(hours=3), sender=MARIA) for n in range(5, 0, -1)
    ]
    fake = scene()
    fake.messages[MARIA.chat_id] = [*others, *album]
    real_global(fake, [*[(BOOKS, m) for m in others], *[(MARIA, m) for m in album]])
    server = slow(fake, tmp_path, 16)
    args: dict[str, Any] = (
        {"chat": MARIA.chat_id, "sender": MARIA.chat_id}
        if tool == "search_chat"
        else {"chat_type": "people"}
    )
    first = await search_windows_world.ok(server, tool, content="files", **args)
    assert "#" not in first
    second = await search_windows_world.ok(
        server, tool, content="files", before=next_before(first), **args
    )
    assert [n for n in range(1, 6) if f"#{n}  " in second] == [1, 2, 3, 4, 5]


@pytest.mark.parametrize(
    "tool, args",
    [("search_chat", {"chat": BOOKS.chat_id}), ("search_all_chats", {})],
)
async def test_only_the_senders_files_of_a_group_over_pages(
    tmp_path: Path, tool: str, args: dict[str, Any]
) -> None:
    mine = {250, 130, 20}
    fake = scene()
    fake.messages[BOOKS.chat_id] = [
        file(n, at=NOW - datetime.timedelta(minutes=300 - n), sender=MARIA if n in mine else None)
        for n in range(250, 0, -1)
    ]
    fake.messages[MARIA.chat_id] = []
    fake.common_chats[MARIA.chat_id] = [BOOKS.chat_id]
    server = server_for(fake, tmp_path)
    answer = await call(server, tool, content="files", sender=MARIA.chat_id, **args)
    assert numbers(answer) == [250, 130, 20]
    pages = [c for c in fake.calls if c[0] == "content_page" and c[1][0] == BOOKS.chat_id]
    assert len(pages) == 3


async def test_an_unknown_sender_is_still_not_found(tmp_path: Path) -> None:
    fake = scene()
    for tool, args in (("search_chat", {"chat": BOOKS.chat_id}), ("search_all_chats", {})):
        server = server_for(fake, tmp_path)
        result = await server.call_tool(tool, {"content": "files", "sender": "999", **args})
        assert result.content[0].text == errors.sender_not_found("999")  # type: ignore[union-attr]
    assert not [c for c in fake.calls if c[0] == "content_page"]


# --- AC-30: the 40,000-character cut inside one second -----------------------------------------

CUT_TOOLS = [
    ("search_chat", {"chat": BOOKS.chat_id}),
    ("search_all_chats", {}),
    ("search_all_chats", {"sender": MARIA.chat_id}),
]


def long_links(newer: int, same: int, between: int = 0) -> Any:
    """`same` long link posts in one second, after `newer` ones, each in its own minute;
    `between` long texts stand after every post of that second."""
    addresses = [f"https://example.org/{'a' * 60}/{n:02d}" for n in range(45)]
    body = "\n".join(addresses)
    links = plain(body, *addresses).links

    def post(number: int, at: datetime.datetime) -> MessageInfo:
        return msg(number, body, at=at, sender=MARIA, links=links)

    top = [post(100 + n, SECOND + datetime.timedelta(minutes=n)) for n in range(newer, 0, -1)]
    fake = scene()
    step = between + 1
    rows = [
        post(n, SECOND) if n % step == 0 else msg(n, "y" * 1500, at=SECOND, sender=MARIA)
        for n in range(same * step, step - 1, -1)
    ]
    fake.messages[BOOKS.chat_id] = [*top, *rows]
    fake.messages[MARIA.chat_id] = []
    fake.common_chats[MARIA.chat_id] = [BOOKS.chat_id]
    real_global(fake, [(BOOKS, m) for m in fake.messages[BOOKS.chat_id] if m.links])
    return fake


@pytest.mark.parametrize(("tool", "args"), CUT_TOOLS)
async def test_a_second_that_the_size_cuts_goes_to_the_next_part(
    tmp_path: Path, tool: str, args: dict[str, Any]
) -> None:
    server = server_for(long_links(newer=7, same=6), tmp_path)
    first = await call(server, tool, content="links", **args)
    assert "Some messages of" not in first
    rest = await call(server, tool, content="links", before=next_before(first), **args)
    assert numbers(first) + numbers(rest) == [*range(107, 100, -1), 6, 5, 4, 3, 2, 1]


@pytest.mark.parametrize("window", [{}, {"messages_before": 1}])
@pytest.mark.parametrize(("tool", "args"), CUT_TOOLS)
async def test_a_second_larger_than_the_answer_is_named(
    tmp_path: Path, tool: str, args: dict[str, Any], window: dict[str, int]
) -> None:
    server = server_for(long_links(newer=0, same=20), tmp_path)
    first = await call(server, tool, content="links", **args, **window)
    assert 0 < len(numbers(first)) < 20
    assert len(first) <= 40_000
    lines = first.split("\n")
    at = next(i for i, line in enumerate(lines) if line.startswith("Some messages of"))
    assert lines[at].endswith(" are not shown.")
    assert lines[at + 1].startswith("More results may exist")
    rest = await search_windows_world.ok(
        server, tool, content="links", before=next_before(first), **args, **window
    )
    assert "#" not in rest


@pytest.mark.parametrize(("tool", "args"), CUT_TOOLS)
async def test_windows_in_one_second_are_not_repeated(
    tmp_path: Path, tool: str, args: dict[str, Any]
) -> None:
    server = server_for(long_links(newer=0, same=10, between=3), tmp_path)
    ask = {"content": "links", "messages_before": 1, "messages_after": 1, **args}
    first = await search_windows_world.ok(server, tool, **ask)
    assert first.count("In: ") < 10 and len(first) <= 40_000
    assert re.search(r"Some messages of [^\n]+ are not shown\.\nMore results may exist", first)
    rest = await search_windows_world.ok(server, tool, before=next_before(first), **ask)
    assert "#" not in rest


@pytest.mark.parametrize("same_second", [False, True])
@pytest.mark.parametrize("words", [False, True])
@pytest.mark.parametrize("tool", ["search_chat", "search_all_chats"])
async def test_neighbouring_results_with_many_links_stay_within_the_answer(
    tmp_path: Path, tool: str, words: bool, same_second: bool
) -> None:
    links = tuple(Link(f"https://example.org/{'a' * 160}/{n}", f"w{n}", True) for n in range(20))
    posts = [
        msg(
            n,
            "word " * 400,
            at=SECOND if same_second else SECOND + datetime.timedelta(minutes=n),
            sender=MARIA,
            links=links,
        )
        for n in range(10, 0, -1)
    ]
    fake = scene()
    fake.messages[BOOKS.chat_id] = posts
    fake.messages[MARIA.chat_id] = []
    real_global(fake, [(BOOKS, m) for m in posts])
    server = server_for(fake, tmp_path)
    ask: dict[str, Any] = {"messages_before": 1, "messages_after": 1}
    ask |= {"words": "word"} if words else {"content": "links"}
    ask |= {"chat": BOOKS.chat_id} if tool == "search_chat" else {}
    first = await search_windows_world.ok(server, tool, **ask)
    assert len(first) <= 40_000
    seen = [int(n) for n in re.findall(r"^#(\d+)  .*\(found\)$", first, re.MULTILINE)]
    assert 0 < len(seen) < 10
    if same_second:
        assert "are not shown." in first
        return
    while "More results may exist" in first:
        first = await search_windows_world.ok(server, tool, before=next_before(first), **ask)
        assert len(first) <= 40_000
        seen += [int(n) for n in re.findall(r"^#(\d+)  .*\(found\)$", first, re.MULTILINE)]
    assert seen == list(range(10, 0, -1))


@pytest.mark.parametrize("tool", ["search_chat", "search_all_chats"])
async def test_voice_is_not_a_type_of_the_searches(tmp_path: Path, tool: str) -> None:
    """Spec 057: the voice filter is for `search_in_voice` only. `search_chat` says so."""
    fake = scene()
    arguments = {"content": "voice"} | ({"chat": GARDEN.chat_id} if tool == "search_chat" else {})
    result = await server_for(fake, tmp_path).call_tool(tool, arguments)
    assert result.is_error  # type: ignore[union-attr]
    expected = errors.SPOKEN_CONTENT if tool == "search_chat" else errors.BAD_CONTENT
    assert result.content[0].text == expected  # type: ignore[union-attr]
    assert not fake.calls
