"""Spec 039: the unread number of a forum group in `unread_chats` comes from its topics.

@spec: 039-forum-unread

Synthetic names only; every list lives in the test's temporary folder.
"""

from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from catchup_world import ago, ask, chat, history, person, world
from default_access_world import call, lists
from fakes import FakeTelegram, FakeTopic

from tg_reader.errors import FloodWait, NotAnswering, Offline, TgError
from tg_reader.server import build_server
from tg_reader.telegram.models import ChatInfo, ChatKind

WHOLE = "Telegram's counter for the whole group"


def forum(number: int = -1001, name: str = "Garden Club Test", **state: object) -> ChatInfo:
    state.setdefault("count", 203)
    return chat(number, ChatKind.SUPERGROUP, name, forum=True, **state)  # type: ignore[arg-type]


def topics(*unread: int | None) -> dict[int, FakeTopic]:
    return {
        n: FakeTopic(f"Topic {n}", last_date=ago(n), unread=count)
        for n, count in enumerate(unread, start=1)
    }


def scene(group: ChatInfo, *unread: int | None) -> FakeTelegram:
    fake = world(group)
    fake.topics[group.chat_id] = topics(*unread)
    return fake


def line(text: str, group: ChatInfo) -> str:
    (found,) = [x for x in text.split("\n") if x.startswith(f"{group.chat_id}  ")]
    return found


def topic_calls(fake: FakeTelegram) -> list[object]:
    return [args[0] for name, args in fake.calls if name == "forum_topics"]


async def overview(fake: FakeTelegram, tmp_path: Path, group: ChatInfo, **args: object) -> str:
    is_error, text = await ask(fake, tmp_path, **args)  # type: ignore[arg-type]
    assert not is_error, text
    return line(text, group)


# --- The number --------------------------------------------------------------


async def test_every_topic_read_shows_both_numbers_and_keeps_the_group(tmp_path: Path) -> None:
    group = forum()
    got = await overview(scene(group, 0, 0), tmp_path, group)
    assert f"  unread in topics: 0 ({WHOLE}: 203)  " in got


async def test_a_sum_equal_to_the_chat_counter_is_the_plain_number(tmp_path: Path) -> None:
    group = forum(count=7)
    got = await overview(scene(group, 3, 4), tmp_path, group)
    assert "  unread 7  " in got
    assert WHOLE not in got


async def test_a_sum_above_the_chat_counter_shows_both(tmp_path: Path) -> None:
    group = forum(count=2)
    got = await overview(scene(group, 3, 4), tmp_path, group)
    assert f"unread in topics: 7 ({WHOLE}: 2)" in got


async def test_two_pages_of_topics_are_summed(tmp_path: Path) -> None:
    group = forum()
    fake = scene(group, *([1] * 150))
    got = await overview(fake, tmp_path, group)
    assert f"unread in topics: 150 ({WHOLE}: 203)" in got
    assert len(topic_calls(fake)) == 2


async def test_an_excluded_topic_is_not_in_the_sum(tmp_path: Path) -> None:
    group = forum(count=9)
    got = await overview(scene(group, 2, 4), tmp_path, group, excluded=f"topic: {group.chat_id} 2")
    assert f"unread in topics: 2 ({WHOLE}: 9)" in got
    assert got.endswith("(a topic is excluded; the count may include it)")


# --- Who gets a request ------------------------------------------------------


async def test_no_request_for_other_chats_or_a_forum_with_nothing_counted(
    tmp_path: Path,
) -> None:
    quiet = forum(count=0, marked_unread=True)
    fake = world(quiet, person(1, count=2), chat(-5, ChatKind.GROUP, "Book Circle Test", count=3))
    await ask(fake, tmp_path)
    assert topic_calls(fake) == []


async def test_an_excluded_chat_gets_no_request(tmp_path: Path) -> None:
    group = forum()
    fake = scene(group, 1)
    await ask(fake, tmp_path, excluded=f"{group.chat_id}")
    assert topic_calls(fake) == []


async def test_a_chat_beyond_the_limit_gets_no_request(tmp_path: Path) -> None:
    first, second = forum(-1001, "One Test", hours=1), forum(-1002, "Two Test", hours=2)
    fake = world(first, second)
    await ask(fake, tmp_path, limit=1)
    assert topic_calls(fake) == [first.chat_id]


async def test_only_ten_forum_groups_are_checked(tmp_path: Path) -> None:
    groups = [forum(-1000 - n, f"Group {n} Test", hours=n) for n in range(1, 13)]
    fake = world(*groups)
    for group in groups:
        fake.topics[group.chat_id] = topics(0)
    _, text = await ask(fake, tmp_path)
    assert topic_calls(fake) == [g.chat_id for g in groups[:10]]
    for group in groups[10:]:
        assert f"unread 203 ({WHOLE}; topics not checked)" in line(text, group)


# --- When the topics do not give a number ------------------------------------


async def test_more_topics_than_two_pages_keeps_the_chat_counter(tmp_path: Path) -> None:
    group = forum()
    fake = scene(group, *([0] * 250))
    got = await overview(fake, tmp_path, group)
    assert f"unread 203 ({WHOLE}; the group has more topics than are checked)" in got
    assert len(topic_calls(fake)) == 2


@pytest.mark.parametrize("unread", [(), (1, None)])
async def test_missing_counts_keep_the_chat_counter(
    tmp_path: Path, unread: tuple[int | None, ...]
) -> None:
    group = forum()
    got = await overview(scene(group, *unread), tmp_path, group)
    assert f"unread 203 ({WHOLE}; topic counts not available)" in got


async def test_a_refused_group_does_not_stop_the_next(tmp_path: Path) -> None:
    first, second = forum(-1001, "One Test", hours=1), forum(-1002, "Two Test", hours=2)
    fake = world(first, second)
    fake.topics[second.chat_id] = topics(0)
    fake.errors["forum_topics"] = TgError("ChannelPrivate")
    _, text = await ask(fake, tmp_path)
    assert "topic counts not available" in line(text, first)
    assert f"unread in topics: 0 ({WHOLE}: 203)" in line(text, second)


@pytest.mark.parametrize("error", [FloodWait(3600), Offline("OSError")])
async def test_a_long_wait_or_offline_stops_the_topic_requests_not_the_overview(
    tmp_path: Path, error: TgError
) -> None:
    first, second = forum(-1001, "One Test", hours=1), forum(-1002, "Two Test", hours=2)
    fake = world(first, second, person(1, count=2))
    fake.errors["forum_topics"] = error
    is_error, text = await ask(fake, tmp_path)
    assert not is_error
    assert "Maria Test" in text
    for group in (first, second):
        assert "topic counts not available" in line(text, group)
    assert len(topic_calls(fake)) == 1


async def test_a_short_wait_is_waited_out(tmp_path: Path) -> None:
    group = forum()
    fake = scene(group, 0)
    fake.errors["forum_topics"] = FloodWait(5)
    got = await overview(fake, tmp_path, group)
    assert "unread in topics: 0" in got


# --- The other shapes of `unread_chats` --------------------------------------


async def test_a_named_chat_gets_the_topic_number(tmp_path: Path) -> None:
    group = forum()
    got = await overview(scene(group, 0), tmp_path, group, chat="Garden")
    assert f"unread in topics: 0 ({WHOLE}: 203)" in got


async def test_per_chat_shows_the_topic_number(tmp_path: Path) -> None:
    group = forum()
    fake = scene(group, 0, 1)
    fake.messages[group.chat_id] = history(3)
    _, text = await ask(fake, tmp_path, per_chat=3)
    assert f"supergroup, unread in topics: 1 ({WHOLE}: 203), mentions 0\n" in text
    assert "read_messages" not in [name for name, _ in fake.calls]


def test_readme_describes_the_number_of_a_forum_group() -> None:
    readme = (Path(__file__).parent.parent / "README.md").read_text(encoding="utf-8")
    assert f"unread in topics: 0 ({WHOLE}: 203)" in readme
    assert "at most 10 groups" in readme


async def test_per_chat_stopped_by_a_long_wait_asks_nothing_and_labels_the_group(
    tmp_path: Path,
) -> None:
    group = forum(hours=1)
    fake = world(group, person(1, count=1, hours=2), person(2, count=1, hours=3))
    fake.sequences["read_messages"] = [None, FloodWait(3600)]
    fake.messages = {1: history(1), 2: history(1)}
    _, text = await ask(fake, tmp_path, chats=[1, group.chat_id, 2], per_chat=1)
    assert f"unread 203 ({WHOLE}; topic counts not available)" in text
    assert topic_calls(fake) == []


# --- Telethon gives up after its own retries ---------------------------------


def gave_up() -> NotAnswering:
    return NotAnswering("NotAnswering")


async def test_a_request_telethon_gave_up_on_stops_the_topic_requests(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    first, second = forum(-1001, "One Test", hours=1), forum(-1002, "Two Test", hours=2)
    fake = world(first, second)
    fake.errors["forum_topics"] = gave_up()
    is_error, text = await ask(fake, tmp_path)
    assert not is_error
    for group in (first, second):
        assert "topic counts not available" in line(text, group)
    assert len(topic_calls(fake)) == 1
    assert "topic counts stopped (NotAnswering)" in caplog.text
    assert "One Test" not in caplog.text


async def test_a_request_telethon_gave_up_on_keeps_the_messages_of_per_chat(
    tmp_path: Path,
) -> None:
    group = forum(hours=2)
    fake = world(person(1, count=1, hours=1), group)
    fake.messages = {1: history(1)}
    fake.errors["forum_topics"] = gave_up()
    is_error, text = await ask(fake, tmp_path, per_chat=1)
    assert not is_error
    assert "text 1" in text
    assert f"unread 203 ({WHOLE}; topic counts not available)" in text


async def test_another_value_error_is_not_hidden(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    group = forum()
    fake = scene(group, 0)
    fake.errors["forum_topics"] = ValueError("a mistake of our own")  # type: ignore[assignment]
    with pytest.raises(Exception, match="Error executing tool unread_chats"):
        await ask(fake, tmp_path)
    assert "ValueError" in caplog.text  # it is logged, by class and place (spec 054)
    assert "a mistake of our own" not in caplog.text


# --- The time limit of the topic step ----------------------------------------


async def ask_timed(
    fake: FakeTelegram,
    tmp_path: Path,
    clock: Callable[[], float],
    sleep: Callable[[float], Awaitable[None]],
    **args: object,
) -> str:
    server = build_server(lambda _creds: fake, sleep, lists(tmp_path), clock)
    is_error, text = await call(server, "unread_chats", **args)
    assert not is_error, text
    return text


async def no_sleep(_: float) -> None:
    return None


@pytest.mark.parametrize("args", [{}, {"per_chat": 1}, {"chat": "Test"}])
async def test_no_topic_request_starts_after_20_seconds(
    tmp_path: Path, args: dict[str, object]
) -> None:
    groups = [forum(-1000 - n, f"Group {n} Test", hours=n) for n in range(1, 5)]
    fake = world(*groups)
    for group in groups:
        fake.topics[group.chat_id] = topics(0)
    # Every topic request takes 12 seconds.
    text = await ask_timed(fake, tmp_path, lambda: 12.0 * len(topic_calls(fake)), no_sleep, **args)
    assert len(topic_calls(fake)) == 2
    assert text.count("unread in topics: 0") == 2
    assert text.count("topics not checked") == 2


async def test_the_time_limit_holds_between_the_pages_of_a_group(tmp_path: Path) -> None:
    group = forum()
    fake = scene(group, *([1] * 150))
    text = await ask_timed(fake, tmp_path, lambda: 25.0 * len(topic_calls(fake)), no_sleep)
    assert len(topic_calls(fake)) == 1
    assert f"unread 203 ({WHOLE}; topics not checked)" in line(text, group)


async def test_a_wait_telegram_asks_for_does_not_count(tmp_path: Path) -> None:
    now = [0.0]

    async def sleep(seconds: float) -> None:
        now[0] += seconds

    first, second = forum(-1001, "One Test", hours=1), forum(-1002, "Two Test", hours=2)
    fake = world(first, second)
    fake.topics = {first.chat_id: topics(0), second.chat_id: topics(0)}
    fake.errors["forum_topics"] = FloodWait(30)
    text = await ask_timed(fake, tmp_path, lambda: now[0], sleep)
    assert text.count("unread in topics: 0") == 2


def test_readme_names_the_time_limit_of_the_topic_requests() -> None:
    readme = (Path(__file__).parent.parent / "README.md").read_text(encoding="utf-8")
    assert "no new topic request starts later than 20 seconds" in readme
