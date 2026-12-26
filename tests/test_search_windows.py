"""Spec 029, technical spec 4.1 "Service and formatting": windows in both searches, the limit,
the requests, a deleted result, the cut and the closing line (*k - 1* with its same-second
step), the "Not searched" line, and answers unchanged at the defaults. Fake Telegram only.

@spec: 029-search-context-folders
"""

import datetime
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import tzset
from search_windows_world import (
    ANNA,
    FAMILY_GROUP,
    HEADER,
    TRIP,
    WindowFake,
    at,
    call,
    found_numbers,
    groups,
    history_calls,
    msg,
    ok,
    scene,
    serve,
)
from test_read_messages import utc_zone  # noqa: F401 - autouse fixture

from tg_reader import errors, formatting
from tg_reader.errors import TgError
from tg_reader.telegram.models import MessageInfo, MessagePage, message_link

LONG = "x" * 2500


def closing_at(moment: datetime.datetime) -> str:
    return errors.more_results_before(formatting.moment_text(moment))


def before_text(moment: datetime.datetime) -> str:
    return moment.astimezone().strftime("%Y-%m-%d %H:%M:%S")


# --- requests and the limit ---------------------------------------------------


async def test_two_requests_per_result_each_its_own_call(tmp_path: Path) -> None:
    fake = scene()
    await ok(
        serve(fake, tmp_path), "search_chat", chat=TRIP.chat_id, words="contract",
        messages_before=1, messages_after=2,
    )  # fmt: skip
    assert history_calls(fake) == [
        ("messages_up_to", (TRIP.chat_id, 53, 3)),
        ("messages_after", (TRIP.chat_id, 53, 3, None)),
        ("messages_up_to", (TRIP.chat_id, 50, 3)),
        ("messages_after", (TRIP.chat_id, 50, 3, None)),
        ("messages_up_to", (TRIP.chat_id, 20, 3)),
        ("messages_after", (TRIP.chat_id, 20, 3, None)),
    ]


async def test_window_limit_is_passed_to_the_reader(tmp_path: Path) -> None:
    fake = scene()
    await ok(
        serve(fake, tmp_path), "search_chat", chat=TRIP.chat_id, words="contract", limit=30,
        messages_after=1,
    )  # fmt: skip
    assert ("search_messages", (TRIP.chat_id, "contract", 10)) in fake.calls


async def test_sender_path_with_windows_gives_ten_and_the_closing_line(tmp_path: Path) -> None:
    """Fifteen messages by "Anna Test" in her chat, limit 20, 1 before: the search asks for 10.
    The sender path's own rule of spec 014 then ends the part before the second of the tenth
    (her chat has more), so 9 are shown and the closing line names that second plus one."""
    fake = scene()
    fake.messages[ANNA.chat_id] = [
        msg(ANNA, n, 200 + n, f"note {n}", ANNA) for n in range(15, 0, -1)
    ]
    fake.messages[TRIP.chat_id] = []
    fake.common_chats[ANNA.chat_id] = []
    text = await ok(
        serve(fake, tmp_path), "search_all_chats", sender="@anna_test", limit=20,
        messages_before=1,
    )  # fmt: skip
    assert ("search_messages", (ANNA.chat_id, None, 10, ANNA.chat_id, None, None)) in fake.calls
    assert found_numbers(text) == list(range(15, 6, -1))
    assert text.endswith(closing_at(at(206) + datetime.timedelta(seconds=1)))


# --- a deleted result ---------------------------------------------------------


class DeletingFake(WindowFake):
    """Message 50 of "Trip Group Test" is deleted right after the search found it."""

    async def search_messages(self, chat, **kwargs):  # type: ignore[no-untyped-def,override]
        page: MessagePage = await super().search_messages(chat, **kwargs)
        self.messages[TRIP.chat_id] = [m for m in self.messages[TRIP.chat_id] if m.id != 50]
        return page


def deleting_scene() -> DeletingFake:
    plain = scene()
    fake = DeletingFake()
    fake.__dict__.update({k: v for k, v in plain.__dict__.items() if k != "calls"})
    return fake


async def test_deleted_result_shown_alone(tmp_path: Path) -> None:
    """Row s: a result deleted between the search and its window is shown alone, no error."""
    fake = deleting_scene()
    text = await ok(
        serve(fake, tmp_path), "search_chat", chat=TRIP.chat_id, words="contract",
        messages_before=1, messages_after=1,
    )  # fmt: skip
    assert groups(text) == [[54, 53, 52], [50], [21, 20, 19]]
    assert found_numbers(text) == [53, 50, 20]
    names = [name for name, _ in history_calls(fake)]
    assert names == ["messages_up_to", "messages_after", "messages_up_to"] + [
        "messages_up_to",
        "messages_after",
    ]


# --- the cut and the closing line --------------------------------------------


def r3_scene(anna_minutes: float) -> WindowFake:
    """Long messages: "Trip Group Test" 50 and 47 (by Anna) hold "contract" and join; Anna's
    one-to-one message 5 holds it too, at `anna_minutes` (between them in time). The Trip group
    with its windows nearly fills an answer, so Anna's group does not fit after it."""
    fake = scene()
    fake.messages[TRIP.chat_id] = [
        msg(TRIP, n, n, ("contract " if n in (50, 47) else "plain ") + LONG, ANNA)
        for n in range(100, 0, -1)
    ]
    fake.messages[ANNA.chat_id] = [
        msg(ANNA, n, anna_minutes + (n - 5) * 0.01, ("contract " if n == 5 else "") + LONG, ANNA)
        for n in range(10, 0, -1)
    ]
    fake.common_chats[ANNA.chat_id] = [TRIP.chat_id]
    return fake


@pytest.mark.parametrize("path", ["words", "sender"])
async def test_closing_line_names_k_minus_one_and_repeats(tmp_path: Path, path: str) -> None:
    """Row n and R3: Anna's group (result 2 of 3) does not fit; the closing line names result 1
    (Trip 50), not the oldest shown (Trip 47), so Anna's result is in the next part, and Trip 47
    shows again there."""
    fake = r3_scene(48.5)
    args: dict[str, object] = {"words": "contract"} if path == "words" else {"sender": "@anna_test"}
    if path == "sender":  # in her own chat the other messages are the owner's
        fake.messages[ANNA.chat_id] = [
            m if m.id == 5 else replace(m, sender_name="Test User", sender_source=None)
            for m in fake.messages[ANNA.chat_id]
        ]
        fake.messages[TRIP.chat_id] = [
            m if m.id in (50, 47) else replace(m, sender_name="Carol Test", sender_source=None)
            for m in fake.messages[TRIP.chat_id]
        ]
    server = serve(fake, tmp_path)
    text = await ok(
        server, "search_all_chats", messages_before=5, messages_after=5, limit=3, **args
    )
    assert len(text) < 40_000
    assert found_numbers(text) == [50, 47]
    assert f"In: {ANNA.name}" not in text
    assert text.split("\n")[-1] == closing_at(at(50))
    nxt = await ok(
        server, "search_all_chats", messages_before=5, messages_after=5, limit=3,
        before=before_text(at(50)), **args,
    )  # fmt: skip
    assert nxt.startswith(f"{HEADER}\n\nIn: {ANNA.name} (chat {ANNA.chat_id})")
    assert found_numbers(nxt)[0] == 5


async def test_closing_line_same_second_step(tmp_path: Path) -> None:
    """Row x: Trip 53 and 50 join into one long group; Anna's result 5 (not shown) falls in the
    same second as Trip 50 (result *k - 1*). The line names that second plus one, so the next
    part starts with that second: Trip 50 shows again, alone, and Anna's result follows it."""
    fake = scene()
    second = at(50)
    fake.messages[TRIP.chat_id] = [
        msg(TRIP, n, n, ("contract " if n in (53, 50) else "plain ") + LONG, ANNA)
        for n in range(100, 0, -1)
    ]
    fake.messages[TRIP.chat_id] = [
        replace(m, date=second + datetime.timedelta(milliseconds=600)) if m.id == 50 else m
        for m in fake.messages[TRIP.chat_id]
    ]
    fake.messages[ANNA.chat_id] = [
        msg(ANNA, n, 40 + n * 0.01, ("contract " if n == 5 else "") + "y" * 1000, ANNA)
        for n in range(10, 0, -1)
    ]
    fake.messages[ANNA.chat_id] = [
        replace(m, date=second + datetime.timedelta(milliseconds=200)) if m.id == 5 else m
        for m in fake.messages[ANNA.chat_id]
    ]
    server = serve(fake, tmp_path)
    args = {"words": "contract", "messages_before": 5, "messages_after": 5, "limit": 3}
    text = await ok(server, "search_all_chats", **args)
    assert found_numbers(text) == [53, 50]
    step = second + datetime.timedelta(seconds=1)
    assert text.split("\n")[-1] == closing_at(step)
    nxt = await ok(server, "search_all_chats", before=before_text(step), **args)
    assert found_numbers(nxt) == [50, 5]


async def test_not_searched_line_stays_last(tmp_path: Path) -> None:
    """Spec 014's line comes after the closing line, also with windows."""
    fake = scene()
    fake.sequences["search_messages"] = [None, TgError("ChannelPrivate")]
    fake.common_chats[ANNA.chat_id] = [TRIP.chat_id, FAMILY_GROUP.chat_id]
    # Search order: her chat, then the shared groups newest first ("Family Group" fails).
    text = await ok(
        serve(fake, tmp_path), "search_all_chats", sender="@anna_test", limit=3,
        messages_before=1,
    )  # fmt: skip
    lines = text.split("\n")
    assert lines[-1] == errors.not_searched([FAMILY_GROUP.chat_id])
    assert lines[-3].startswith("More results may exist; ask for results before ")
    assert found_numbers(text) == [10, 9]  # spec 014: the part ends before the edge second


# --- answers unchanged at the defaults (row p) --------------------------------


@pytest.mark.parametrize(
    ("tool", "args", "defaults"),
    [
        (
            "search_chat",
            {"chat": TRIP.chat_id, "words": "contract"},
            {"messages_before": 0, "messages_after": 0},
        ),
        (
            "search_all_chats",
            {"words": "contract"},
            {"messages_before": 0, "messages_after": 0, "folder": None},
        ),
        ("search_all_chats", {"sender": "@anna_test"}, {"messages_before": 0.0, "folder": None}),
        ("unread_chats", {"include_muted": True}, {"folder": None}),
    ],
)
async def test_no_window_answer_unchanged(
    tmp_path: Path, tool: str, args: dict[str, object], defaults: dict[str, object]
) -> None:
    """Row p: the new inputs at their defaults give today's answer and today's requests."""
    plain_fake, default_fake = scene(), scene()
    plain = await call(serve(plain_fake, tmp_path / "plain"), tool, **args)
    given = await call(serve(default_fake, tmp_path / "given"), tool, **args, **defaults)
    assert given == plain
    assert default_fake.calls == plain_fake.calls
    assert "(found)" not in plain[1]
    assert "list_folders" not in {name for name, _ in plain_fake.calls}


async def test_no_window_search_all_answer_is_todays_layout(tmp_path: Path) -> None:
    fake = scene()
    text = await ok(serve(fake, tmp_path), "search_all_chats", words="contract")
    # The global search sets each result's link from its chat, as today.
    anna = {m.id: replace(m, link=message_link(ANNA, m.id)) for m in fake.messages[ANNA.chat_id]}
    trip = {m.id: replace(m, link=message_link(TRIP, m.id)) for m in fake.messages[TRIP.chat_id]}
    blocks = [
        f"In: Anna Test (chat {ANNA.chat_id})\n{formatting.message_block(anna[5])}",
        *(
            f"In: Trip Group Test (chat {TRIP.chat_id})\n{formatting.message_block(trip[n])}"
            for n in (53, 50, 20)
        ),
    ]
    assert text == "\n\n".join([HEADER, *blocks])


def test_windows_answer_counts_results_not_messages() -> None:
    """`Answer.shown` (the call log count) is the number of results in the shown groups."""
    from search_windows_world import trip_messages

    from tg_reader import service
    from tg_reader.access import Access, ExclusionList

    readable = Access(ExclusionList()).try_check(TRIP)
    assert readable is not None
    by_id: dict[int, MessageInfo] = {m.id: m for m in trip_messages()}
    windows = [
        service._Window(service.Shown(readable, by_id[n]), (by_id[n + 1], by_id[n - 1]), None, None)
        for n in (53, 50, 20)
    ]
    found = service._join_windows(windows)
    answer = formatting._windows_answer(found, [by_id[n].date for n in (53, 50, 20)], None)
    assert answer.shown == 3
    assert groups(answer.text) == [[54, 53, 52], [51, 50, 49], [21, 20, 19]]


def test_shortened_first_group_drops_older_message_at_equal_distance() -> None:
    """Functional spec 2.2: at an equal cut distance, the older window message goes first."""
    from search_windows_world import trip_messages

    from tg_reader import service
    from tg_reader.access import Access, ExclusionList

    readable = Access(ExclusionList()).try_check(TRIP)
    assert readable is not None
    by_id = {m.id: m for m in trip_messages()}
    group = service.Group(TRIP, (by_id[7], by_id[6], by_id[5]), frozenset({6}), (0,))
    blocks = formatting._group_blocks(group)
    room = len(formatting._group_text(group, [blocks[1], blocks[2]]))
    shortened, _ = formatting._shortened_first_group(group, room)
    assert "#5  " in shortened
    assert "#7  " not in shortened


def test_windows_answer_does_not_reserve_absent_closing_or_shortened_lines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A complete answer with no continuation must use the whole actual answer budget."""
    from search_windows_world import trip_messages

    from tg_reader import service

    messages = trip_messages()
    first = tuple(replace(messages[i], text="x" * 140) for i in range(10))
    second = tuple(replace(messages[i], id=100 + i, text="y" * 140) for i in range(10))
    groups_to_show = (
        service.Group(TRIP, first, frozenset({first[0].id}), (0,)),
        service.Group(TRIP, second, frozenset({second[0].id}), (1,)),
    )
    monkeypatch.setattr(formatting, "MAX_ANSWER", 5000)
    answer = formatting._windows_answer(groups_to_show, [first[0].date, second[0].date], None)
    assert answer.shown == 2
    assert "Shortened:" not in answer.text
    assert "#100  " in answer.text


@pytest.mark.parametrize("closing", ["asked-before", "one-second-later"])
def test_windows_answer_with_an_offset_only_in_the_closing_moment_keeps_the_limit(
    closing: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The closing line can name a moment of the repeated hour, with its offset, when no
    result date has one. The room for that line must count it."""
    from search_windows_world import trip_messages

    from tg_reader import service

    def utc(day: int, hour: int, minute: int, second: int = 0) -> datetime.datetime:
        return datetime.datetime(2026, 10, day, hour, minute, second, tzinfo=datetime.UTC)

    monkeypatch.setenv("TZ", "Europe/Berlin")
    tzset()
    if closing == "asked-before":  # every result is shown
        dates = [utc(24, 20, 0), utc(24, 19, 0)]
        more_before = utc(25, 1, 30)  # 02:30 for the second time
    else:  # the second and third result share 02:59:59, so the next second is the first 02:00
        dates = [utc(25, 2, 30), utc(25, 0, 59, 59), utc(25, 0, 59, 59)]
        more_before = None
    message = trip_messages()[0]
    shown = tuple(
        service.Group(
            TRIP,
            (replace(message, id=i + 1, text="x" * 500),),
            frozenset({i + 1}),
            (i,),
        )
        for i in range(len(dates))
    )
    try:
        whole = len(formatting._windows_answer(shown, dates, more_before).text)
        for limit in range(900, whole + 1):  # one result alone takes about 820
            monkeypatch.setattr(formatting, "MAX_ANSWER", limit)
            answer = formatting._windows_answer(shown, dates, more_before)
            assert len(answer.text) <= limit
    finally:
        monkeypatch.undo()
        tzset()
