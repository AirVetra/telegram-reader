"""Spec 053: groups that need no request, and going on in parts (the cursor in `waiting.py`).

Most tests call `waiting.unanswered_mentions` to read the result's counts. Synthetic names.

@spec: 053-mentions-all-groups
"""

import datetime
from dataclasses import replace
from pathlib import Path

import pytest
from default_access_world import lists
from fakes import FakeTopic
from test_unanswered_mentions_acceptance import (
    ANNA,
    NOW,
    OWNER,
    World,
    ago,
    answer,
    group,
    mention,
    owner_message,
    stamp,
)

from tg_reader import errors, secrets_store, waiting
from tg_reader.errors import InvalidInput, TgError
from tg_reader.service import ChatListCache
from tg_reader.telegram.models import ChatInfo, UnreadState
from tg_reader.waiting import (
    MentionCursor,
    MentionsResult,
    mention_key,
    needs_request,
    parse_cursor,
    unanswered_mentions_answer,
)
from tg_reader.waits import FloodWaiter

CREDS = secrets_store.Credentials(api_id=1, api_hash="h" * 32, session="s")
START = NOW - datetime.timedelta(days=7)


@pytest.fixture(autouse=True)
def signed_in() -> None:
    secrets_store.save(CREDS)


async def _no_sleep(_: float) -> None:
    return None


def number(i: int) -> int:
    return -1000 - i


def named(i: int, **kw: object) -> ChatInfo:
    kw.setdefault("last", ago(minutes=10 + i))
    return group(number(i), f"Group {i}", **kw)


def world_of(groups: list[ChatInfo], *, mentions: bool = True) -> World:
    world = World(*groups, ANNA)
    if mentions:
        for i, chat in enumerate(groups):
            world.mention(chat, mention(100 + i, ago(hours=1), ANNA))
    return world


async def ask(
    world: World,
    path: Path | None = None,
    continue_from: str | None = None,
    *,
    now: datetime.datetime = NOW,
    limit: int = 50,
    **kw: object,
) -> MentionsResult:
    return await waiting.unanswered_mentions(
        limit,
        lambda _creds: world.script(),
        FloodWaiter(_no_sleep),
        path,
        now=now,
        continue_from=continue_from,
        **kw,  # type: ignore[arg-type]
    )


def searched(world: World) -> list[int]:
    return [args[0] for name, args in world.fake.calls if name == "mentions_page"]  # type: ignore[misc]


def shown(result: MentionsResult) -> list[int]:
    return [line.message.id for line in result.lines]


async def all_parts(world: World, **kw: object) -> list[MentionsResult]:
    parts = [await ask(world, **kw)]  # type: ignore[arg-type]
    while parts[-1].next_from is not None:
        assert len(parts) < 200
        parts.append(await ask(world, continue_from=parts[-1].next_from, **kw))  # type: ignore[arg-type]
    return parts


# --- Pure functions ---------------------------------------------------------------------------


def state(last: datetime.datetime | None, **kw: object) -> ChatInfo:
    base = group(-1, "G", last=NOW)
    assert base.unread is not None
    return replace(base, unread=replace(base.unread, last_date=last, **kw))  # type: ignore[arg-type]


def test_a_quiet_group_needs_no_request_and_the_period_start_itself_does() -> None:
    assert not needs_request(state(START - datetime.timedelta(seconds=1)), START)
    assert needs_request(state(START), START)


def test_a_missing_last_date_or_state_is_searched() -> None:
    assert needs_request(state(None), START)
    assert needs_request(replace(state(None), unread=None), START)


@pytest.mark.parametrize(
    ("last_out", "service", "forum", "wanted"),
    [
        (True, False, False, False),
        (True, True, False, True),
        (True, False, True, True),
        (False, False, False, True),
        (None, False, False, True),
    ],
)
def test_the_owner_wrote_last(
    last_out: bool | None, service: bool, forum: bool, wanted: bool
) -> None:
    chat = replace(state(NOW, last_out=last_out, last_service=service), forum=forum)
    assert needs_request(chat, START) is wanted


def test_the_order_is_unread_mentions_then_newest_then_number_then_no_date() -> None:
    unread = group(-9, "U", last=ago(days=2), mentions=1)
    newer = group(-8, "N", last=ago(hours=1))
    tie_low = group(-7, "A", last=ago(hours=2))
    tie_high = group(-6, "B", last=ago(hours=2))
    none = group(-5, "Z", last=None)
    order = sorted([none, tie_high, newer, tie_low, unread], key=mention_key)
    assert order == [unread, newer, tie_low, tie_high, none]


def test_a_cursor_survives_its_text_form() -> None:
    cursor = MentionCursor(1, 1798113600, -100500333, 1798196400)
    assert cursor.text() == "1.1798113600.-100500333.1798196400"
    assert parse_cursor(cursor.text()) == cursor


@pytest.mark.parametrize(
    "bad",
    ["", "x", "2.0.-1.5", "1.0.-1", "1.0.-1.5.6", "1.-1.-1.5", "1.0.a.5", "1.0.-1." + "9" * 11],
)
def test_a_cursor_the_reader_did_not_write_is_refused(bad: str) -> None:
    assert parse_cursor(bad) is None


async def test_a_bad_value_or_a_value_with_chat_gives_its_text_with_no_request() -> None:
    world = world_of([named(1)])
    good = MentionCursor(1, 0, -1, int(NOW.timestamp())).text()
    assert await answer(world, continue_from="nonsense") == errors.BAD_CONTINUE_FROM
    assert await answer(world, continue_from=good, chat=number(1)) == errors.CHAT_OR_CONTINUE
    with pytest.raises(InvalidInput):
        await ask(world, continue_from="nonsense")
    assert world.fake.calls == []


# --- AC-1: 70 groups, three parts -------------------------------------------------------------


@pytest.mark.parametrize("ties", [False, True], ids=["distinct-times", "one-time"])
async def test_three_parts_list_all_of_70_groups_once(ties: bool) -> None:
    groups = [named(i, **({"last": ago(minutes=5)} if ties else {})) for i in range(70)]
    world = world_of(groups)
    parts = await all_parts(world)
    assert [p.not_yet for p in parts] == [40, 10, 0]
    assert sorted(n for p in parts for n in shown(p)) == list(range(100, 170))
    assert sorted(searched(world)) == sorted(c.chat_id for c in groups)
    assert parts[-1].next_from is None and parts[-1].failed == 0


async def test_groups_without_a_last_date_are_reached_in_the_parts() -> None:
    groups = [named(i, last=None) for i in range(35)] + [named(i) for i in range(35, 40)]
    world = world_of(groups)
    parts = await all_parts(world)
    assert sorted(searched(world)) == sorted(c.chat_id for c in groups)
    assert len(parts) == 2


# --- AC-2, AC-3: groups that need no request --------------------------------------------------


async def test_80_quiet_groups_of_100_cost_nothing() -> None:
    live = [named(i) for i in range(20)]
    quiet = [named(i, last=ago(days=8)) for i in range(20, 100)]
    world = world_of(live)
    world.fake.dialogs += quiet
    result = await ask(world)
    assert len(searched(world)) == 20
    assert result.not_yet == 0 and result.failed == 0 and result.next_from is None
    text = unanswered_mentions_answer(result).text
    assert "checked" not in text and len(shown(result)) == 20


async def test_the_owner_wrote_last_gets_no_request_but_forum_and_service_do() -> None:
    plain = named(1, last_out=True)
    service = named(2, last_out=True, last_service=True)
    forum = replace(named(3, last_out=True), forum=True)
    world = world_of([plain, service, forum], mentions=False)
    world.fake.topics[forum.chat_id] = {1: FakeTopic("General")}
    await ask(world)
    assert searched(world) == [service.chat_id, forum.chat_id]


async def test_free_groups_do_not_use_the_limit_of_30() -> None:
    free = [named(i, last_out=True) for i in range(40)]
    live = [named(i) for i in range(40, 70)]
    world = world_of(live, mentions=False)
    world.fake.dialogs += free
    result = await ask(world)
    assert len(searched(world)) == 30 and result.not_yet == 0


async def test_not_yet_counts_only_groups_that_need_a_request() -> None:
    live = [named(i) for i in range(33)]
    world = world_of(live, mentions=False)
    world.fake.dialogs += [named(i, last=ago(days=9)) for i in range(33, 43)]
    assert (await ask(world)).not_yet == 3


# --- AC-4: new messages between parts ---------------------------------------------------------


def touch(world: World, chat_id: int, when: datetime.datetime, **kw: object) -> None:
    for i, chat in enumerate(world.fake.dialogs):
        if chat.chat_id == chat_id:
            assert chat.unread is not None
            unread: UnreadState = replace(chat.unread, last_date=when, **kw)  # type: ignore[arg-type]
            world.fake.dialogs[i] = replace(chat, unread=unread)


LATER = NOW + datetime.timedelta(hours=1)


async def test_a_group_that_got_a_new_message_is_counted() -> None:
    world = world_of([named(i) for i in range(40)])
    first = await ask(world)
    assert first.new_messages == 0
    touch(world, number(35), NOW + datetime.timedelta(minutes=5))  # not checked yet: moves up
    touch(world, number(2), NOW + datetime.timedelta(minutes=5))  # already checked
    world.fake.calls.clear()
    second = await ask(world, continue_from=first.next_from, now=LATER)
    assert second.new_messages == 2
    assert number(35) not in searched(world)
    assert len(searched(world)) == 9 and second.not_yet == 0


async def test_a_new_message_that_is_the_owners_own_is_not_counted() -> None:
    world = world_of([named(i) for i in range(40)])
    first = await ask(world)
    touch(world, number(35), NOW + datetime.timedelta(minutes=5), last_out=True)
    second = await ask(world, continue_from=first.next_from, now=LATER)
    assert second.new_messages == 0


async def test_a_group_that_lost_its_unread_mentions_is_not_missed() -> None:
    marked = [named(i, mentions=1) for i in range(35)]
    world = world_of(marked)
    first = await ask(world)
    touch(world, number(34), ago(minutes=44), mentions=0)  # it was in the next part
    touch(world, number(3), ago(minutes=13), mentions=0)  # it was already checked
    world.fake.calls.clear()
    await ask(world, continue_from=first.next_from, now=LATER)
    assert set(searched(world)) >= {number(i) for i in range(30, 35)}


# --- The chat list is read fresh (review findings 1 to 4) -------------------------------------


@pytest.mark.parametrize(
    ("args", "last"),
    [({}, ago(days=9)), ({"since_hours": 1}, ago(hours=2))],
    ids=["default", "one-hour"],
)
async def test_a_group_that_was_quiet_in_an_earlier_list_is_searched(
    args: dict[str, int], last: datetime.datetime
) -> None:
    quiet = named(1, last=last)
    world = world_of([quiet], mentions=False)
    cache = ChatListCache()
    await ask(world, cache=cache, **args)  # type: ignore[arg-type]
    when = NOW + datetime.timedelta(seconds=5)
    touch(world, quiet.chat_id, when)
    world.mention(quiet, mention(5, when, ANNA))
    result = await ask(world, cache=cache, now=NOW + datetime.timedelta(seconds=20), **args)  # type: ignore[arg-type]
    assert shown(result) == [5]


@pytest.mark.parametrize(
    ("args", "last"),
    [({}, ago(days=9)), ({"since_hours": 1}, ago(hours=2))],
    ids=["default", "one-hour"],
)
async def test_a_group_call_searches_a_group_that_the_cached_list_shows_as_quiet(
    args: dict[str, int], last: datetime.datetime
) -> None:
    quiet = named(1, last=last)
    world = world_of([quiet], mentions=False)
    cache = ChatListCache()
    await ask(world, cache=cache, chat=number(1), **args)  # type: ignore[arg-type]
    world.mention(quiet, mention(5, NOW + datetime.timedelta(seconds=5), ANNA))
    later = NOW + datetime.timedelta(seconds=20)
    result = await ask(world, cache=cache, chat=number(1), now=later, **args)  # type: ignore[arg-type]
    assert shown(result) == [5]


async def test_every_call_over_all_groups_reads_the_list_once_and_a_group_call_does_not() -> None:
    world = world_of([named(1)])
    cache = ChatListCache()
    for _ in range(2):
        world.fake.calls.clear()
        await ask(world, cache=cache)
        assert [name for name, _ in world.fake.calls].count("list_dialogs") == 1
    world.fake.calls.clear()
    await ask(world, cache=cache, chat=number(1))
    assert [name for name, _ in world.fake.calls].count("list_dialogs") == 0


async def test_parts_asked_within_60_seconds_count_the_new_message() -> None:
    world = world_of([named(i) for i in range(40)], mentions=False)
    cache = ChatListCache()
    first = await ask(world, cache=cache)
    touch(world, number(2), NOW + datetime.timedelta(seconds=5), mentions=1)
    later = NOW + datetime.timedelta(seconds=30)
    second = await ask(world, cache=cache, continue_from=first.next_from, now=later)
    assert second.new_messages == 1


async def test_a_message_in_the_same_second_as_the_first_reading_is_counted() -> None:
    world = world_of([named(i) for i in range(40)], mentions=False)
    first = await ask(world)
    touch(world, number(35), NOW)  # moved up, in the very second the list was read
    second = await ask(world, continue_from=first.next_from, now=LATER)
    assert second.new_messages == 1


async def test_a_message_sent_while_the_list_was_being_read_is_counted() -> None:
    """The main folder is read first and the archive after it: a quiet group is mentioned
    after its folder was read, and an archived group holds a newer message."""
    busy = [named(i, last=NOW - datetime.timedelta(seconds=10 + i)) for i in range(31)]
    quiet = named(99, last=ago(days=9))
    archived = replace(named(98, last=NOW + datetime.timedelta(seconds=4)), archived=True)
    world = world_of([*busy, quiet, archived], mentions=False)
    first = await ask(world)  # asked at NOW, before the reading
    touch(world, quiet.chat_id, NOW + datetime.timedelta(seconds=2))
    second = await ask(world, continue_from=first.next_from, now=LATER)
    assert second.new_messages >= 1


# --- The period is the asked one (finding 5) --------------------------------------------------


async def test_a_single_call_counts_exactly_the_asked_period() -> None:
    chat = named(1, last=ago(minutes=5))
    world = world_of([chat], mentions=False)
    world.mention(chat, mention(5, NOW - datetime.timedelta(hours=1, seconds=30), ANNA))
    result = await ask(world, since_hours=1)
    assert shown(result) == []
    starts = [a[1] for name, a in world.fake.calls if name == "mentions_page"]
    assert starts == [NOW - datetime.timedelta(hours=1)]


# --- AC-5: parts end by time ------------------------------------------------------------------


async def test_parts_that_end_by_time_check_at_least_one_and_reach_all() -> None:
    clock = [0.0]

    def tick() -> None:
        clock[0] += 20.0  # one group takes more than the whole budget

    groups = [named(i) for i in range(4)]
    world = world_of(groups)
    world.fake.on_mentions_page = tick
    world.fake.dialogs.append(named(9, last_out=True))
    parts = await all_parts(world, clock=lambda: clock[0])
    assert [p.not_yet for p in parts] == [3, 2, 1, 0]
    assert searched(world) == [c.chat_id for c in groups]


async def test_the_first_group_of_a_part_is_checked_when_the_time_is_already_over() -> None:
    ticks = iter(range(0, 10**6, 20))
    world = world_of([named(1), named(2)])
    result = await ask(world, clock=lambda: float(next(ticks)))
    assert searched(world) == [number(1)] and result.not_yet == 1
    assert result.next_from is not None


# --- AC-6: refused and cut off ----------------------------------------------------------------


async def test_a_refused_group_is_failed_and_not_repeated() -> None:
    groups = [named(i) for i in range(40)]
    world = world_of(groups, mentions=False)
    world.fake.sequences["mentions_page"] = [TgError("ChannelPrivate")]
    first = await ask(world)
    assert (first.failed, first.not_yet) == (1, 10)
    second = await ask(world, continue_from=first.next_from, now=LATER)
    assert second.failed == 0
    assert searched(world).count(number(0)) == 1
    assert unanswered_mentions_answer(first).text.splitlines()[-2:] == [
        errors.could_not_check(1),
        errors.not_yet_groups(10, first.next_from or ""),
    ]


async def test_an_owner_scan_cut_off_is_failed() -> None:
    chat = named(1)
    world = world_of([chat])
    for i in range(21):
        world.post(chat, owner_message(200 + i, ago(minutes=30), service=True))
    result = await ask(world)
    assert (result.failed, result.not_yet) == (1, 0)


# --- AC-8: one period -------------------------------------------------------------------------


@pytest.mark.parametrize("args", [{}, {"since_hours": 24}], ids=["default", "since-hours"])
async def test_the_second_part_uses_the_period_of_the_first(args: dict[str, int]) -> None:
    hours = args.get("since_hours", 168)
    world = world_of([named(i) for i in range(31)], mentions=False)
    edge = NOW - datetime.timedelta(hours=hours) + datetime.timedelta(minutes=30)
    world.mention(named(30), mention(7, edge, ANNA))
    first = await ask(world, **args)  # type: ignore[arg-type]
    second = await ask(world, continue_from=first.next_from, now=LATER, **args)  # type: ignore[arg-type]
    starts = {a[1] for name, a in world.fake.calls if name == "mentions_page"}
    assert len(starts) == 1
    assert shown(second) == [7]
    assert second.lines[0].message.date == edge
    assert "waiting" in unanswered_mentions_answer(second).text


# --- What a later part says (findings 8, 9) ----------------------------------------------------


async def test_the_last_part_says_from_which_point_it_went_on() -> None:
    groups = [named(i) for i in range(31)]
    world = world_of(groups, mentions=False)
    first = await ask(world)
    second = await ask(world, continue_from=first.next_from, now=LATER)
    assert unanswered_mentions_answer(second).text == (
        f"{errors.NO_MENTIONS_REMAINING}\n{errors.went_on_after(stamp(ago(minutes=39)))}"
    )


async def test_a_made_up_value_never_says_that_everything_was_checked() -> None:
    world = world_of([named(i) for i in range(5)])
    made_up = MentionCursor(1, 1, 0, int(NOW.timestamp())).text()  # after every group
    result = await ask(world, continue_from=made_up)
    text = unanswered_mentions_answer(result).text
    assert errors.NO_MENTIONS_DEFAULT not in text and "7 days" not in text
    assert "Went on from continue_from" in text
    assert searched(world) == []


@pytest.mark.parametrize("first", [0, 9_999_999_999], ids=["long-ago", "future"])
async def test_a_made_up_time_keeps_the_period_in_range(first: int) -> None:
    world = world_of([named(1)])
    made_up = MentionCursor(0, 9_999_999_999, 0, first).text()
    await ask(world, continue_from=made_up, since_hours=8760)
    starts = [a[1] for name, a in world.fake.calls if name == "mentions_page"]
    assert len(starts) == 1
    assert datetime.datetime(1970, 1, 1, tzinfo=datetime.UTC) <= starts[0]  # type: ignore[operator]
    assert starts[0] <= NOW - datetime.timedelta(hours=8760)  # type: ignore[operator]


async def test_a_since_date_is_the_same_in_every_part() -> None:
    world = world_of([named(i) for i in range(31)], mentions=False)
    since = f"{ago(days=3).astimezone():%Y-%m-%d %H:%M}"
    first = await ask(world, since=since)
    await ask(world, continue_from=first.next_from, now=LATER, since=since)
    starts = {a[1] for name, a in world.fake.calls if name == "mentions_page"}
    assert starts == {datetime.datetime.fromisoformat(since).astimezone()}


async def test_a_group_that_is_still_to_be_checked_is_not_counted_as_new() -> None:
    world = world_of([named(i) for i in range(40)], mentions=False)
    first = await ask(world)
    touch(world, number(35), ago(minutes=45), mentions=0)  # unchanged place
    cursor = parse_cursor(first.next_from or "")
    assert cursor is not None
    moved = replace(cursor, first=int(ago(hours=2).timestamp())).text()
    second = await ask(world, continue_from=moved, now=LATER)
    assert second.new_messages == 30  # the checked groups only, not the 10 still to check


async def test_the_value_is_the_last_group_handled_also_when_it_was_free() -> None:
    busy = [named(i) for i in range(30)]
    free = named(30, last_out=True)
    world = world_of([*busy, free, named(31)], mentions=False)
    result = await ask(world)
    cursor = parse_cursor(result.next_from or "")
    assert cursor is not None and cursor.chat_id == free.chat_id


async def test_a_group_with_too_many_mentions_is_named_in_its_part() -> None:
    groups = [named(i) for i in range(31)]
    world = world_of(groups, mentions=False)
    for n in range(301):
        world.mention(groups[30], mention(1000 - n, ago(minutes=60 + n), ANNA))
    first = await ask(world)
    assert first.capped == 0
    second = await ask(world, continue_from=first.next_from, now=LATER)
    assert second.capped == 1
    text = unanswered_mentions_answer(second).text
    assert errors.capped_mention_groups(1) in text


# --- AC-9: excluded and closed between parts --------------------------------------------------


@pytest.mark.parametrize("which", [29, 35], ids=["the-cursor-group", "a-later-group"])
async def test_a_group_excluded_between_parts(tmp_path: Path, which: int) -> None:
    world = world_of([named(i) for i in range(40)])
    path = lists(tmp_path, excluded="")
    first = await ask(world, path)
    path.write_text(f"{number(which)}\n", encoding="utf-8")
    world.fake.calls.clear()
    second = await ask(world, path, first.next_from, now=LATER)
    assert number(which) not in searched(world)
    assert set(searched(world)) == {number(i) for i in range(30, 40)} - {number(which)}
    assert second.not_yet == second.failed == second.new_messages == 0


async def test_a_closed_group_is_not_in_the_value_searched_or_counted(tmp_path: Path) -> None:
    world = world_of([named(i) for i in range(1, 40)])
    path = lists(tmp_path, opened="mode: review\n")
    await ask(world, path)  # seeds the record of known chats
    closed = named(0)  # newest: it would be first
    world.fake.add_chat(closed)
    world.mention(closed, mention(999, ago(hours=1), ANNA))
    world.fake.calls.clear()
    first = await ask(world, path)
    assert first.next_from is not None and str(closed.chat_id) not in first.next_from
    second = await ask(world, path, first.next_from, now=LATER)
    assert closed.chat_id not in searched(world)
    assert 999 not in shown(first) + shown(second)


# --- AC-10: today's lines ---------------------------------------------------------------------


async def test_30_groups_give_no_new_field() -> None:
    world = world_of([named(i) for i in range(30)])
    result = await ask(world)
    assert result.next_from is None and result.not_yet == result.failed == 0
    assert "checked" not in unanswered_mentions_answer(result).text
    assert OWNER.chat_id not in searched(world)
