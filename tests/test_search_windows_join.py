"""Spec 029, technical spec 4.1 "Pure units": joining windows, the window counts, and the
neighbour helper shared with `read_around` (spec 017). Fake Telegram only; synthetic names.

@spec: 029-search-context-folders
"""

import datetime
import math
from pathlib import Path

import pytest
from fakes import FakeTelegram
from search_windows_world import FORUM, TRIP, call, history_calls, ok, scene, serve
from test_read_messages import utc_zone  # noqa: F401 - autouse fixture

from tg_reader import errors, service
from tg_reader.access import Access, ExclusionList, Readable, TopicState
from tg_reader.errors import InvalidInput
from tg_reader.telegram.models import ChatInfo, ChatKind, MessageInfo
from tg_reader.waits import FloodWaiter

WHEN = datetime.datetime(2026, 12, 19, 8, 0, tzinfo=datetime.UTC)
OTHER = ChatInfo(-2000, ChatKind.GROUP, "Other Group Test", None, False)


def message(n: int) -> MessageInfo:
    return MessageInfo(n, WHEN + datetime.timedelta(minutes=n), "Anna Test", None, f"m {n}")


def readable(chat: ChatInfo = TRIP) -> Readable:
    found = Access(ExclusionList()).try_check(chat)
    assert found is not None
    return found


def window(
    result: int,
    around: list[int],
    next_older: int | None,
    next_newer: int | None,
    chat: ChatInfo = TRIP,
) -> service._Window:
    return service._Window(
        service.Shown(readable(chat), message(result)),
        tuple(message(n) for n in around),
        next_older,
        next_newer,
    )


def numbers(group: service.Group) -> list[int]:
    return [m.id for m in group.messages]


# --- `_join_windows` ---------------------------------------------------------


def test_overlapping_windows_join() -> None:
    found = service._join_windows(
        [window(53, [55, 54, 52, 51], 50, 56), window(50, [52, 51, 49, 48], 47, 53)]
    )
    assert [numbers(g) for g in found] == [list(range(55, 47, -1))]
    assert found[0].found == frozenset({53, 50})
    assert found[0].results == (0, 1)


def test_windows_touching_through_next_older_join() -> None:
    """{53, 52} and {50, 49} with 51 deleted: 53's next older is 50, no message between."""
    found = service._join_windows([window(53, [52], 50, 54), window(50, [49], 48, 52)])
    assert [numbers(g) for g in found] == [[53, 52, 50, 49]]


def test_windows_touching_through_next_newer_join() -> None:
    found = service._join_windows([window(53, [52], None, None), window(50, [49], 48, 52)])
    assert [numbers(g) for g in found] == [[53, 52, 50, 49]]


def test_windows_with_a_message_between_stay_apart() -> None:
    found = service._join_windows([window(53, [52], 51, 54), window(50, [49], 48, 51)])
    assert [numbers(g) for g in found] == [[53, 52], [50, 49]]


def test_three_windows_join_transitively() -> None:
    """The first and the last do not touch; both touch the middle one."""
    found = service._join_windows(
        [window(60, [59], 58, None), window(57, [58, 56], 55, 59), window(54, [55], 53, 56)]
    )
    assert [numbers(g) for g in found] == [list(range(60, 53, -1))]
    assert found[0].results == (0, 1, 2)


def test_windows_of_different_chats_never_join() -> None:
    found = service._join_windows([window(53, [52], 50, 54), window(50, [49], 48, 52, OTHER)])
    assert [g.chat.chat_id for g in found] == [TRIP.chat_id, OTHER.chat_id]


def test_groups_follow_their_first_result() -> None:
    """Results interleave by date across chats: a later joined result keeps its group's place."""
    found = service._join_windows(
        [window(53, [52], 51, None), window(9, [8], 7, None, OTHER), window(51, [50], 49, 52)]
    )
    assert [(g.chat.chat_id, g.results) for g in found] == [
        (TRIP.chat_id, (0, 2)),
        (OTHER.chat_id, (1,)),
    ]


def test_a_result_keeps_its_search_form() -> None:
    labelled = message(52)
    shown = service._Window(
        service.Shown(readable(), MessageInfo(52, labelled.date, "Anna Test", None, "found")),
        (),
        51,
        53,
    )
    other = window(53, [52, 54], 51, 55)
    found = service._join_windows([other, shown])
    by_id = {m.id: m for m in found[0].messages}
    assert by_id[52].text == "found"


# --- `validate_window` -------------------------------------------------------


@pytest.mark.parametrize("bad", [6, -1, 2.5, True, False, math.inf, math.nan, 5.5])
def test_validate_window_refuses(bad: float) -> None:
    with pytest.raises(InvalidInput) as caught:
        service.validate_window(bad, 0)
    assert caught.value.text == errors.ASK_WINDOW_COUNTS
    with pytest.raises(InvalidInput):
        service.validate_window(0, bad)


def test_validate_window_gives_plain_ints() -> None:
    before, after = service.validate_window(5.0, 0)
    assert (before, after) == (5, 0)
    assert type(before) is int and type(after) is int


def test_window_and_around_limits_are_separate() -> None:
    assert service.MAX_WINDOW == 5
    assert service.MAX_AROUND == 25
    assert service.MAX_WINDOW_RESULTS == 10


def _checked(chat_id: int, topic: int) -> TopicState:
    return TopicState({chat_id: frozenset({topic})}, frozenset(), None)


# --- `_neighbours` -----------------------------------------------------------


async def neighbours(
    fake: FakeTelegram, chat: Readable, target: int, before: int, after: int
) -> service.Neighbours:
    ctx = service.Context(fake, fake.me, ExclusionList(), Access(ExclusionList()), fake.dialogs)  # type: ignore[arg-type]
    waiter = FloodWaiter(_no_sleep, lambda _text: None)
    return await service._neighbours(ctx, waiter, chat.chat.chat_id, chat, target, before, after)


async def _no_sleep(_: float) -> None:
    return None


async def test_neighbours_in_the_middle() -> None:
    fake = scene()
    found = await neighbours(fake, readable(), 50, 2, 3)
    assert found.target is not None and found.target.id == 50
    assert [m.id for m in found.older] == [49, 48]
    assert [m.id for m in found.newer] == [51, 52, 53]
    assert (found.next_older, found.next_newer) == (47, 54)
    assert not found.at_start and not found.at_newest
    assert history_calls(fake) == [
        ("messages_up_to", (TRIP.chat_id, 50, 4)),
        ("messages_after", (TRIP.chat_id, 50, 4, None)),
    ]


async def test_neighbours_at_the_start_and_the_newest() -> None:
    fake = scene()
    first = await neighbours(fake, readable(), 2, 3, 0)
    assert [m.id for m in first.older] == [1]
    assert first.next_older is None and first.at_start
    newest = await neighbours(fake, readable(), 99, 0, 3)
    assert [m.id for m in newest.newer] == [100]
    assert newest.next_newer is None and newest.at_newest


async def test_neighbours_of_a_deleted_message_make_one_request() -> None:
    fake = scene()
    fake.messages[TRIP.chat_id] = [m for m in fake.messages[TRIP.chat_id] if m.id != 50]
    found = await neighbours(fake, readable(), 50, 2, 2)
    assert found.target is None
    assert [name for name, _ in history_calls(fake)] == ["messages_up_to"]


async def test_neighbours_past_an_excluded_topic_at_the_cap() -> None:
    """A forum where every older message but one, far away, is in the excluded topic: the
    window stops at the 3,000-message cap; `next_older` is `None` only because nothing more
    was kept, and `at_start` stays false."""
    fake = scene()
    hidden = [
        MessageInfo(n, WHEN, "Anna Test", None, f"m {n}", topic_id=3) for n in range(3500, 1, -1)
    ]
    fake.messages[FORUM.chat_id] = [
        MessageInfo(3501, WHEN, "Anna Test", None, "harbour", topic_id=2),
        *hidden,
        MessageInfo(1, WHEN, "Anna Test", None, "far away", topic_id=2),
    ]
    access = Access(ExclusionList(topics={FORUM.chat_id: {3: 1}})).with_topics(
        _checked(FORUM.chat_id, 3)
    )
    forum = access.try_check(FORUM)
    assert forum is not None and forum.skip_topics
    found = await neighbours(fake, forum, 3501, 2, 0)
    assert list(found.older) == []
    assert found.next_older is None and not found.at_start


async def test_neighbours_next_older_from_kept_messages_past_a_topic() -> None:
    """Kept messages skip the excluded topic: 48's next older is 47 although 49 is closer."""
    fake = scene()
    access = Access(ExclusionList(topics={FORUM.chat_id: {3: 1}})).with_topics(
        _checked(FORUM.chat_id, 3)
    )
    forum = access.try_check(FORUM)
    assert forum is not None
    found = await neighbours(fake, forum, 50, 1, 0)
    assert [m.id for m in found.older] == [48]
    assert found.next_older == 47


# --- `read_around` uses the helper (rows o and y) ----------------------------


async def test_read_around_uses_neighbours_helper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Row o: `read_around` reads its window through `_neighbours`, so the two cannot drift."""
    used: list[int] = []
    real = service._neighbours

    async def spy(*args: object, **kwargs: object) -> service.Neighbours:
        used.append(1)
        return await real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(service, "_neighbours", spy)
    await ok(serve(scene(), tmp_path), "read_around", chat=TRIP.chat_id, message=50)
    assert used == [1]


async def test_read_around_request_count_for_missing_message(tmp_path: Path) -> None:
    """Row y: a missing message is known after the first request; no second request."""
    fake = scene()
    fake.messages[TRIP.chat_id] = [m for m in fake.messages[TRIP.chat_id] if m.id != 50]
    server = serve(fake, tmp_path)
    error, text = await call(server, "read_around", chat=TRIP.chat_id, message=50)
    assert (error, text) == (True, errors.NO_MESSAGE_NUMBER)
    assert [name for name, _ in history_calls(fake)] == ["messages_up_to"]
