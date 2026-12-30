"""A search by words loses no result without a line when more of them were sent in
one second than the answer can show. The same rules as the search by type (spec 042, 2.6).

Fake Telegram only.
"""

import datetime
from dataclasses import replace
from pathlib import Path

import pytest
from fakes import FakeTelegram, FakeTopic
from test_read_messages import signed_in, utc_zone  # noqa: F401 - autouse fixtures

from tg_reader import formatting, service
from tg_reader.errors import FloodWait, NotAnswering, Offline, TgError
from tg_reader.telegram.models import (
    ChatInfo,
    ChatKind,
    GlobalPage,
    Hit,
    MessageInfo,
    SearchCursor,
)
from tg_reader.waits import FloodWaiter

UTC = datetime.UTC
T = datetime.datetime(2026, 11, 20, 14, 0, 0, tzinfo=UTC)
NOW = datetime.datetime(2026, 11, 24, 12, 0, tzinfo=UTC)
GROUP = ChatInfo(-1, ChatKind.GROUP, "Test Group 1", None, False)
MORE = "More results may exist; ask for results before "


def msg(msg_id: int, seconds: int, text: str = "invoice") -> MessageInfo:
    when = T + datetime.timedelta(seconds=seconds)
    return MessageInfo(msg_id, when, "Alice Test", "alice_t", f"{text} {msg_id}")


def not_shown(second: datetime.datetime, higher: bool = True) -> str:
    end = "; ask with a higher limit." if higher else "."
    return f"Some messages of {formatting.moment_text(second)} are not shown{end}"


def before(moment: datetime.datetime) -> str:
    return f"{MORE}{formatting.moment_text(moment)}."


async def no_sleep(_: float) -> None:
    return None


def fake_with(*messages: MessageInfo, page_size: int = 100) -> FakeTelegram:
    """`messages` newest first; the same messages for both searches."""
    fake = FakeTelegram()
    fake.dialogs = [GROUP]
    fake.messages = {GROUP.chat_id: list(messages)}
    hits = [Hit(GROUP.chat_id, m.date, m) for m in messages]
    parts = [hits[i : i + page_size] for i in range(0, len(hits), page_size)] or [[]]
    cursor = None
    for number, part in enumerate(parts, start=1):
        last = number == len(parts)
        following = None if last else SearchCursor(number, None, number)
        fake.global_pages[cursor] = GlobalPage(tuple(part), following, last)
        cursor = following
    return fake


async def all_chats(
    fake: FakeTelegram, limit: int, before_text: str | None = None, **kw: object
) -> service.SearchAllResult:
    return await service.search_all_chats(
        "invoice",
        limit,
        lambda _creds: fake,
        FloodWaiter(no_sleep),
        None,
        before=before_text,
        **kw,  # type: ignore[arg-type]
    )


async def one_chat(
    fake: FakeTelegram, limit: int, before_text: str | None = None, **kw: object
) -> service.SearchResult:
    return await service.search_chat(
        GROUP.chat_id,
        "invoice",
        limit,
        lambda _creds: fake,
        FloodWaiter(no_sleep),
        None,
        now=NOW,
        before=before_text,
        **kw,  # type: ignore[arg-type]
    )


def lines(answer: str) -> list[str]:
    return answer.split("\n")


def numbers(answer: str) -> list[int]:
    return [int(line[1:].split()[0]) for line in lines(answer) if line.startswith("#")]


async def answer_all(fake: FakeTelegram, limit: int, before_text: str | None = None) -> str:
    return formatting.search_all_text(await all_chats(fake, limit, before_text))


async def answer_one(fake: FakeTelegram, limit: int, before_text: str | None = None) -> str:
    return formatting.search_chat_text(await one_chat(fake, limit, before_text))


ANSWERS = [answer_all, answer_one]


@pytest.mark.parametrize("ask", ANSWERS)
async def test_a_second_bigger_than_the_limit_is_named(ask) -> None:  # type: ignore[no-untyped-def]
    fake = fake_with(msg(3, 0), msg(2, 0), msg(1, 0))
    answer = await ask(fake, 2)
    assert numbers(answer) == [3, 2]
    assert lines(answer)[-2:] == [not_shown(T), before(T)]


@pytest.mark.parametrize("ask", ANSWERS)
async def test_a_second_bigger_than_the_largest_limit_is_named(ask) -> None:  # type: ignore[no-untyped-def]
    fake = fake_with(*(msg(n, 0) for n in range(60, 0, -1)))
    answer = await ask(fake, 50)
    assert lines(answer)[-2:] == [not_shown(T, higher=False), before(T)]


@pytest.mark.parametrize("ask", ANSWERS)
async def test_a_shared_second_goes_whole_to_the_next_part(ask) -> None:  # type: ignore[no-untyped-def]
    fake = fake_with(msg(3, 10), msg(2, 0), msg(1, 0))
    first = await ask(fake, 2)
    assert numbers(first) == [3]
    assert lines(first)[-1] == before(T + datetime.timedelta(seconds=10))
    second = await ask(fake, 2, (T + datetime.timedelta(seconds=10)).isoformat())
    assert numbers(second) == [2, 1]
    assert "are not shown" not in second


@pytest.mark.parametrize("ask", ANSWERS)
async def test_a_limit_that_ends_between_two_seconds_says_nothing(ask) -> None:  # type: ignore[no-untyped-def]
    fake = fake_with(msg(3, 10), msg(2, 5), msg(1, 0))
    answer = await ask(fake, 2)
    assert numbers(answer) == [3, 2]
    assert lines(answer)[-1] == before(T + datetime.timedelta(seconds=5))
    assert "are not shown" not in answer


@pytest.mark.parametrize("ask", ANSWERS)
async def test_a_second_that_the_size_cuts_goes_to_the_next_part(ask) -> None:  # type: ignore[no-untyped-def]
    long = "invoice " + "x" * 2100
    newer = [msg(100 - n, 100 - n, long) for n in range(15)]
    same = [msg(20 - n, 0, long) for n in range(8)]
    answer = await ask(fake_with(*newer, *same), 50)
    assert numbers(answer) == [m.id for m in newer]
    assert lines(answer)[-1] == before(T + datetime.timedelta(seconds=1))


async def test_one_chat_in_a_topic_names_the_second() -> None:
    fake = fake_with()
    forum = ChatInfo(-1, ChatKind.SUPERGROUP, "Test Group 1", None, False, forum=True)
    fake.dialogs = [forum]
    fake.topics[forum.chat_id] = {1: FakeTopic("General")}
    fake.messages = {forum.chat_id: [msg(3, 0), msg(2, 0), msg(1, 0)]}
    answer = formatting.search_chat_text(await one_chat(fake, 2, topic=1))
    assert lines(answer)[-2:] == [not_shown(T), before(T)]


async def test_one_chat_with_messages_around_names_the_second() -> None:
    fake = fake_with(msg(3, 0), msg(2, 0), msg(1, 0))
    result = await one_chat(fake, 2, messages_before=1)
    assert lines(formatting.search_chat_text(result))[-2] == not_shown(T)


# --- The reading past the last result -------------------------------------

SECRET = ChatInfo(-5, ChatKind.GROUP, "Test Secret Group", None, False)
DAY_BEFORE = -86400


def pages_of(fake: FakeTelegram, *pages: list[tuple[ChatInfo, MessageInfo]]) -> None:
    fake.global_pages = {}
    cursor = None
    for number, part in enumerate(pages, start=1):
        following = SearchCursor(number, None, number)
        hits = tuple(Hit(c.chat_id, m.date, m) for c, m in part)
        fake.global_pages[cursor] = GlobalPage(hits, following, number == len(pages))
        cursor = following


def excluded_scene(tmp_path: Path, first_page: int) -> tuple[FakeTelegram, Path]:
    """One readable hit, then 40 older hits of an excluded chat, `first_page` of them on the
    first page and one per page after that."""
    fake = FakeTelegram()
    fake.dialogs = [GROUP, SECRET]
    hidden = [(SECRET, msg(100 - n, DAY_BEFORE - n)) for n in range(40)]
    first = [(GROUP, msg(200, 0)), *hidden[:first_page]]
    pages_of(fake, first, *([hit] for hit in hidden[first_page:]))
    path = tmp_path / "list.txt"
    path.write_text("-5\n", encoding="utf-8")
    return fake, path


def requests(fake: FakeTelegram) -> int:
    return sum(name == "search_global_page" for name, _ in fake.calls)


@pytest.mark.parametrize(("first_page", "asked"), [(1, 1), (0, 2)])
async def test_a_full_answer_never_continues_from_a_hit_of_an_excluded_chat(
    tmp_path: Path, first_page: int, asked: int
) -> None:
    fake, path = excluded_scene(tmp_path, first_page)
    result = await service.search_all_chats(
        "invoice", 1, lambda _creds: fake, FloodWaiter(no_sleep), path
    )
    assert lines(formatting.search_all_text(result))[-1] == before(T)
    assert result.continue_before == T
    assert result.earliest_checked == T
    assert requests(fake) == asked


@pytest.mark.parametrize(
    "error", [FloodWait(3600), Offline("Offline"), NotAnswering("NotAnswering")]
)
async def test_an_error_on_the_extra_page_keeps_the_answer(error: TgError) -> None:
    fake = fake_with(msg(2, 0), msg(1, 0), page_size=1)
    fake.sequences["search_global_page"] = [None, error]
    result = await all_chats(fake, 1)
    answer = formatting.search_all_text(result)
    assert numbers(answer) == [2]
    assert result.more is True
    assert lines(answer)[-1] == before(T)
    assert "are not shown" not in answer
    assert requests(fake) == 2


async def test_only_one_page_more_is_read_to_learn_about_the_second(tmp_path: Path) -> None:
    fake = FakeTelegram()
    fake.dialogs = [GROUP, SECRET]
    hidden = [(SECRET, msg(100 - n, 0)) for n in range(10)]
    pages_of(fake, [(GROUP, msg(200, 0))], *([hit] for hit in hidden))
    path = tmp_path / "list.txt"
    path.write_text("-5\n", encoding="utf-8")
    result = await service.search_all_chats(
        "invoice", 1, lambda _creds: fake, FloodWaiter(no_sleep), path
    )
    assert requests(fake) == 2
    assert result.continue_before == T
    assert result.not_shown_at is None


async def test_an_error_before_the_answer_is_full_is_still_raised() -> None:
    fake = fake_with(msg(2, 0), msg(1, 0), page_size=1)
    fake.sequences["search_global_page"] = [None, Offline("Offline")]
    with pytest.raises(Offline):
        await all_chats(fake, 5)


async def test_a_topic_second_over_the_cap_never_names_the_same_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """More messages of one second than one part looks at."""
    monkeypatch.setattr(service, "MAX_SCANNED", 200)
    fake = fake_with()
    group = ChatInfo(-1, ChatKind.SUPERGROUP, "Test Group 1", None, False, forum=True)
    fake.dialogs = [group]
    fake.topics[group.chat_id] = {4: FakeTopic("Test Topic")}
    crowd = [replace(msg(1000 - n, 0), topic_id=4) for n in range(300)]
    fake.messages = {group.chat_id: [*crowd, replace(msg(1, -30), topic_id=4)]}
    moment = formatting.moment_text(T + datetime.timedelta(seconds=1))
    for _ in range(4):
        result = await one_chat(fake, 20, moment, topic=4)
        answer = formatting.search_chat_text(result)
        line = lines(answer)[-1]
        if "ask for results before " not in line:
            break
        following = line.split("ask for results before ")[1][:19].rstrip(".,")
        assert following < moment, answer
        moment = following
    assert numbers(answer) == [1]
