"""`search_all_chats` with a sender and no words: the limits of functional spec 2.2 (spec 014,
slice 2): 30 shared groups, 15 seconds including the shared list, the 3,000-message limit, a long
wait, a refusal in one group, and the "Not searched" line. Fake Telegram and a fake clock only.
"""

from pathlib import Path

import pytest
from fakes import FakeTelegram, unread_chat
from test_read_messages import utc_zone  # noqa: F401 - autouse fixture
from test_search_all_sender import Clock
from test_search_all_sender_everywhere import (
    ANNA,
    TRIP,
    WORK,
    at,
    msg,
    no_sleep,
    peer,
    scene,
    signed_in,  # noqa: F401 - autouse fixture
)

from tg_reader import access, errors, formatting, service
from tg_reader.access import Readable
from tg_reader.errors import FloodWait, LongWait, SenderNotFound, TgError
from tg_reader.telegram.models import ChatInfo, ChatKind, MessageInfo
from tg_reader.waits import FloodWaiter

BORIS = ChatInfo(102, ChatKind.PERSON, "Boris Test", "boris_test", False, contact=True)


def tail(*numbers: int) -> str:
    listed = ", ".join(str(n) for n in numbers)
    return f"Not searched: chats {listed}; search them one by one, or ask again later."


async def run(
    fake: FakeTelegram,
    limit: int = 20,
    path: Path | None = None,
    clock: Clock | None = None,
    **kw: object,
) -> service.SearchAllResult:
    extra: dict[str, object] = {} if clock is None else {"clock": clock}
    return await service.search_all_chats(
        None,
        limit,
        lambda _creds: fake,
        FloodWaiter(no_sleep),
        path,
        sender="@anna_test",
        **extra,
        **kw,  # type: ignore[arg-type]
    )


def texts(result: service.SearchAllResult) -> list[str]:
    return [s.message.text for s in result.shown]


def searched(fake: FakeTelegram) -> list[int]:
    return [int(str(a[0])) for name, a in fake.calls if name == "search_messages"]


def groups(count: int, *, one_to_one: bool) -> tuple[FakeTelegram, list[ChatInfo]]:
    """Anna shares `count` groups (-101 is "Group 01", the newest) and wrote once in each."""
    fake = FakeTelegram()
    made = [
        unread_chat(-(100 + i), ChatKind.GROUP, f"Group {i:02d}", last=at(1000 - i))
        for i in range(1, count + 1)
    ]
    fake.dialogs = [peer(ANNA), *made] if one_to_one else list(made)
    fake.senders["anna_test"] = ANNA
    fake.messages = {c.chat_id: [msg(i, ANNA, f"g{i:02d}", 500 - i)] for i, c in enumerate(made, 1)}
    if one_to_one:
        fake.messages[ANNA.chat_id] = [msg(900, ANNA, "hello", 600)]
    # Telegram's order is not the newest first: reverse it, so the service must sort.
    fake.common_chats = {ANNA.chat_id: [c.chat_id for c in reversed(made)]}
    return fake, made


# --- 30 groups, the order -----------------------------------------------------------------


async def test_35_groups_search_the_30_newest_and_list_the_five_others() -> None:
    fake, made = groups(35, one_to_one=False)
    result = await run(fake, limit=50)
    assert texts(result) == [f"g{i:02d}" for i in range(1, 31)]
    assert result.not_searched == tuple(c.chat_id for c in made[30:])
    last_line = formatting.search_all_text(result).splitlines()[-1]
    assert last_line == tail(*(c.chat_id for c in made[30:]))
    assert searched(fake) == [c.chat_id for c in made[:30]]


async def test_the_one_to_one_chat_does_not_count_toward_the_30() -> None:
    fake, made = groups(31, one_to_one=True)
    result = await run(fake, limit=50)
    assert searched(fake)[0] == ANNA.chat_id
    assert len(searched(fake)) == 31  # the one-to-one chat and 30 groups
    assert "hello" in texts(result)
    assert result.not_searched == (made[30].chat_id,)


async def test_an_excluded_group_is_removed_before_the_30_and_never_listed(
    tmp_path: Path,
) -> None:
    fake, made = groups(31, one_to_one=False)
    path = tmp_path / "list.txt"
    path.write_text(f"{made[0].chat_id}\n", encoding="utf-8")  # the newest one
    result = await run(fake, limit=50, path=path)
    assert result.not_searched == ()
    assert len(result.shown) == 30
    assert "Not searched" not in formatting.search_all_text(result)
    assert str(made[0].chat_id) not in formatting.search_all_text(result)


async def test_work_group_excluded_with_31_groups_gives_no_line(tmp_path: Path) -> None:
    fake, made = groups(31, one_to_one=False)
    path = tmp_path / "list.txt"
    path.write_text(f"{made[5].chat_id}\n", encoding="utf-8")
    text = formatting.search_all_text(await run(fake, limit=50, path=path))
    assert "Not searched" not in text


async def test_the_groups_go_newest_message_of_the_chat_first_not_in_telegrams_order() -> None:
    fake, made = groups(5, one_to_one=True)
    await run(fake)
    assert searched(fake) == [ANNA.chat_id, *(c.chat_id for c in made)]


# --- the 15 seconds --------------------------------------------------------------------------


def slow_work(fake: FakeTelegram, clock: Clock) -> None:
    """Searching "Work Group" takes 20 seconds: its first message is Boris's, so the search
    stops on the budget before it reaches Anna's "notes"."""
    fake.messages[WORK.chat_id] = [msg(6, BORIS, "boris", 25), msg(4, ANNA, "notes", 20)]

    def tick() -> None:
        last = fake.calls[-1]
        if last[0] == "search_messages" and last[1][0] == WORK.chat_id:
            clock.now += 20.0

    fake.on_scan = tick


async def test_a_search_that_passes_15_seconds_lists_that_chat_and_keeps_the_rest() -> None:
    fake, clock = scene(), Clock()
    slow_work(fake, clock)
    result = await run(fake, clock=clock)
    assert texts(result) == ["hello", "plan"]
    text = formatting.search_all_text(result)
    assert text.splitlines()[-1] == tail(WORK.chat_id)


async def test_the_budget_is_checked_before_each_chat_after_the_first() -> None:
    fake, clock = scene(), Clock()

    def tick() -> None:
        last = fake.calls[-1]
        if last[0] == "search_messages" and last[1][0] == TRIP.chat_id:
            clock.now += 20.0

    fake.on_scan = tick
    result = await run(fake, clock=clock)
    assert "notes" not in texts(result)
    assert WORK.chat_id not in searched(fake)
    assert result.not_searched == (TRIP.chat_id, WORK.chat_id)  # Trip did not finish


async def test_the_15_seconds_include_the_time_spent_getting_the_shared_list() -> None:
    clock = Clock()

    class SlowList(FakeTelegram):
        async def common_chats_page(self, user: int, *, max_id: int, limit: int):  # type: ignore[no-untyped-def]
            clock.now += 20.0
            return await super().common_chats_page(user, max_id=max_id, limit=limit)

    fake = SlowList()
    fake.__dict__.update(scene().__dict__)
    result = await run(fake, clock=clock)
    assert searched(fake)[0] == ANNA.chat_id  # the first chat is always searched
    assert searched(fake) == [ANNA.chat_id]
    assert result.not_searched == (ANNA.chat_id, TRIP.chat_id, WORK.chat_id)


async def test_a_waited_out_flood_wait_is_not_counted_in_the_budget() -> None:
    fake, clock = scene(), Clock()
    waiter = FloodWaiter(no_sleep)

    async def sleep(seconds: float) -> None:
        clock.now += seconds

    waiter = FloodWaiter(sleep)
    fake.sequences["search_messages"] = [None, FloodWait(50)]
    result = await service.search_all_chats(
        None, 20, lambda _c: fake, waiter, None, sender="@anna_test", clock=clock
    )
    assert texts(result) == ["hello", "plan", "notes"]
    assert result.not_searched == ()


# --- a long wait, a refusal in one group, the 3,000 messages --------------------------------


async def test_a_long_wait_lists_that_chat_and_every_later_chat() -> None:
    fake = scene()
    fake.sequences["search_messages"] = [None, FloodWait(120)]
    result = await run(fake)
    assert texts(result) == ["hello"]
    assert result.not_searched == (TRIP.chat_id, WORK.chat_id)
    assert searched(fake) == [ANNA.chat_id, TRIP.chat_id]  # nothing asked after the long wait


async def test_a_wait_over_60_seconds_in_the_last_group_keeps_hello_and_plan() -> None:
    fake = scene()
    fake.sequences["search_messages"] = [None, None, FloodWait(120)]
    result = await run(fake)
    assert texts(result) == ["hello", "plan"]
    assert formatting.search_all_text(result).splitlines()[-1] == tail(WORK.chat_id)


async def test_a_third_short_wait_in_one_request_is_a_long_wait() -> None:
    fake = scene()
    fake.sequences["search_messages"] = [None, FloodWait(1), FloodWait(1), FloodWait(1)]
    result = await run(fake)
    assert texts(result) == ["hello"]
    assert result.not_searched == (TRIP.chat_id, WORK.chat_id)


async def test_a_long_wait_getting_the_shared_list_is_still_an_error() -> None:
    fake = scene()
    fake.errors["common_chats_page"] = FloodWait(120)
    with pytest.raises(LongWait):
        await run(fake)


async def test_a_refusal_in_one_group_lists_it_and_the_others_are_searched() -> None:
    fake = scene()
    fake.sequences["search_messages"] = [None, TgError("CHAT_ADMIN_REQUIRED")]
    result = await run(fake)
    assert texts(result) == ["hello", "notes"]
    assert result.not_searched == (TRIP.chat_id,)


async def test_sender_not_found_in_a_chat_is_still_the_sender_error() -> None:
    fake = scene()
    fake.sequences["search_messages"] = [TgError("SenderNotFound")]
    with pytest.raises(SenderNotFound):
        await run(fake)


async def test_a_chat_over_3000_messages_keeps_what_was_found_and_is_listed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "MAX_SCANNED", 2)
    fake = scene()
    fake.messages[TRIP.chat_id] = [
        msg(10, BORIS, "b1", 48),
        msg(11, ANNA, "plan", 47),
        msg(12, BORIS, "b2", 46),
        msg(13, ANNA, "later", 45),
    ]
    result = await run(fake)
    assert "plan" in texts(result)
    assert "later" not in texts(result)
    assert result.not_searched == (TRIP.chat_id,)


# --- the line and its place --------------------------------------------------------------------


def result_of(messages: list[MessageInfo], **kw: object) -> service.SearchAllResult:
    readable = Readable(ANNA, access._TOKEN)
    shown = tuple(service.Shown(readable, m) for m in messages)
    return service.SearchAllResult(shown, None, has_sender=True, **kw)  # type: ignore[arg-type]


def test_the_not_searched_text_is_word_for_word() -> None:
    assert errors.not_searched([-5, 7, -100123]) == (
        "Not searched: chats -5, 7, -100123; search them one by one, or ask again later."
    )


def test_the_not_searched_line_comes_after_the_closing_line() -> None:
    item = msg(1, ANNA, "hello", 1)
    result = result_of([item], more=True, continue_before=item.date, not_searched=(-2, -3))
    lines = formatting.search_all_text(result).splitlines()
    assert lines[-1] == tail(-2, -3)
    assert lines[-2] == ""
    assert lines[-3].startswith("More results may exist; ask for results before ")


def test_a_no_match_text_gets_the_line_on_the_next_line_without_a_header() -> None:
    result = service.SearchAllResult((), None, has_sender=True, not_searched=(-2,))
    assert formatting.search_all_text(result) == (
        # no claim that there is none.
        f"{errors.no_content_in_part('messages', limits=False)}\n{tail(-2)}"
    )
    limited = service.SearchAllResult((), None, limited=True, has_sender=True, not_searched=(-2,))
    assert formatting.search_all_text(limited) == (
        f"{errors.no_content_in_part('messages', limits=True)}\n{tail(-2)}"
    )


async def test_nothing_found_while_a_chat_did_not_finish_gives_the_two_lines() -> None:
    fake, clock = scene(), Clock()
    fake.messages[ANNA.chat_id] = []
    fake.messages[TRIP.chat_id] = []
    slow_work(fake, clock)
    text = formatting.search_all_text(await run(fake, clock=clock))
    assert text == f"{errors.no_content_in_part('messages', limits=False)}\n{tail(WORK.chat_id)}"


@pytest.mark.parametrize("size", range(1900, 2000, 3))
def test_the_answer_with_both_lines_stays_within_40000_characters(size: int) -> None:
    items = [msg(i, ANNA, "x" * size, i) for i in range(1, 40)]
    line = tail(*range(-1, -40, -1))
    result = result_of(
        items, more=True, continue_before=items[-1].date, not_searched=tuple(range(-1, -40, -1))
    )
    text = formatting.search_all_text(result)
    assert len(text) <= formatting.MAX_ANSWER
    assert text.endswith(line)


def test_no_line_without_unsearched_chats() -> None:
    item = msg(1, ANNA, "hello", 1)
    assert "Not searched" not in formatting.search_all_text(result_of([item]))
