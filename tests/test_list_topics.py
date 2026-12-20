"""Spec 018, the list of topics: `service.list_topics`, `formatting.list_topics_answer` and the
fake's topic pages (tech spec 2.4 `forum_topics`, 2.6 "`list_topics`", 2.7, 2.8).

@spec: 018-forum-topics

Synthetic scene only: "Family Forum" (topics "General" 1, "Trips" 2, "Medical" 3) and "Plain
Group". No network, no real account, the in-memory keyring. Fixed now: 18 Dec 2026 12:00.
"""

import datetime
from pathlib import Path

import pytest
from fakes import FakeTelegram, FakeTopic
from test_read_messages import utc_zone  # noqa: F401 - autouse fixture

from tg_reader import errors, formatting, secrets_store, service
from tg_reader.errors import ChatExcluded, InvalidInput, NoTopics
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import ChatInfo, ChatKind, TopicInfo
from tg_reader.waits import FloodWaiter

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")
NOW = datetime.datetime(2026, 12, 18, 12, 0, tzinfo=datetime.UTC)
FORUM = ChatInfo(-1001000000018, ChatKind.SUPERGROUP, "Family Forum", None, False, forum=True)
PLAIN = ChatInfo(-1001000000019, ChatKind.SUPERGROUP, "Plain Group", None, False)


@pytest.fixture(autouse=True)
def signed_in() -> None:
    secrets_store.save(CREDS)


async def no_sleep(_: float) -> None:
    return None


def list_file(tmp_path: Path, text: str = "") -> Path:
    path = tmp_path / "list.txt"
    path.write_text(text, encoding="utf-8")
    return path


def hours_ago(n: int) -> datetime.datetime:
    return NOW - datetime.timedelta(hours=n)


def scene() -> FakeTelegram:
    fake = FakeTelegram()
    fake.dialogs = [FORUM, PLAIN]
    fake.topics[FORUM.chat_id] = {
        1: FakeTopic("General", last_date=hours_ago(5)),
        2: FakeTopic("Trips", last_date=hours_ago(1)),
        3: FakeTopic("Medical", locked=True, last_date=hours_ago(3)),
    }
    return fake


def many(fake: FakeTelegram, count: int, name: str = "Topic") -> None:
    fake.topics[FORUM.chat_id] = {
        n: FakeTopic(f"{name} {n}", last_date=NOW - datetime.timedelta(minutes=n))
        for n in range(1, count + 1)
    }


async def run(
    fake: FakeTelegram, tmp_path: Path, limit: int | float = 20, chat: str | int = FORUM.chat_id
) -> service.TopicsResult:
    waiter = FloodWaiter(no_sleep, lambda _: None)
    return await service.list_topics(chat, limit, lambda _c: fake, waiter, list_file(tmp_path))


# --- The limit ----------------------------------------------------------------


@pytest.mark.parametrize("limit", [0, -3, 0.0, True, False, 2.5, float("nan"), float("inf")])
async def test_bad_limit_is_refused_before_any_connection(
    tmp_path: Path, limit: int | float
) -> None:
    def no_client(_c: object) -> FakeTelegram:
        raise AssertionError("connected before the limit check")

    waiter = FloodWaiter(no_sleep, lambda _: None)
    with pytest.raises(InvalidInput) as caught:
        await service.list_topics(FORUM.chat_id, limit, no_client, waiter, list_file(tmp_path))
    assert caught.value.text == "Ask for at least 1 topic."


def test_limit_above_100_is_read_as_100() -> None:
    assert service.validate_topics_limit(500) == 100
    assert service.validate_topics_limit(7.0) == 7


async def test_limit_above_100_shows_100(tmp_path: Path) -> None:
    fake = scene()
    many(fake, 130)
    result = await run(fake, tmp_path, limit=1000)
    assert len(result.topics) == 100
    assert result.more == 30


# --- Order, lines, more -----------------------------------------------------------


async def test_topics_newest_last_message_first(tmp_path: Path) -> None:
    result = await run(scene(), tmp_path)
    assert [t.number for t in result.topics] == [2, 3, 1]
    assert result.more == 0


async def test_topic_without_date_last_then_by_number(tmp_path: Path) -> None:
    fake = scene()
    fake.topics[FORUM.chat_id][5] = FakeTopic("Plans")
    fake.topics[FORUM.chat_id][4] = FakeTopic("Ideas")
    result = await run(fake, tmp_path)
    assert [t.number for t in result.topics] == [2, 3, 1, 4, 5]


async def test_service_sorts_itself_whatever_the_reader_order(tmp_path: Path) -> None:
    fake = scene()

    async def reversed_page(chat_id: int, *, cursor: object) -> object:
        page = await FakeTelegram.forum_topics(fake, chat_id, cursor=None)
        return type(page)(tuple(reversed(page.topics)), page.total, None)

    fake.forum_topics = reversed_page  # type: ignore[method-assign]
    result = await run(fake, tmp_path)
    assert [t.number for t in result.topics] == [2, 3, 1]


async def test_answer_lines_locked_and_header(tmp_path: Path) -> None:
    text = formatting.list_topics_text(await run(scene(), tmp_path))
    assert text.split("\n") == [
        formatting.HEADER,
        "2  Trips  last 2026-12-18 11:00",
        "3  Medical  last 2026-12-18 09:00  locked",
        "1  General  last 2026-12-18 07:00",
    ]


def test_last_none_without_a_date() -> None:
    result = service.TopicsResult((TopicInfo(4, "Ideas", False, None),), 0)
    assert formatting.list_topics_text(result).split("\n")[1] == "4  Ideas  last (none)"


def test_topic_name_goes_through_display_name() -> None:
    result = service.TopicsResult((TopicInfo(4, "Bad\nName", False, None),), 0)
    answer = formatting.list_topics_answer(result)
    assert answer.text.split("\n")[1] == "4  Bad Name  last (none)"
    assert answer.shown == 1


async def test_more_topics_line(tmp_path: Path) -> None:
    result = await run(scene(), tmp_path, limit=2)
    answer = formatting.list_topics_answer(result)
    assert answer.text.split("\n")[-1] == "1 more topics."
    assert answer.shown == 2
    assert errors.more_topics(1) == "1 more topics."


def test_cap_cuts_at_a_whole_line_and_counts_dropped_lines() -> None:
    name = "N" * 990
    topics = tuple(TopicInfo(n, f"{name}{n}", False, None) for n in range(1, 101))
    answer = formatting.list_topics_answer(service.TopicsResult(topics, 7))
    lines = answer.text.split("\n")
    assert len(answer.text) <= formatting.MAX_ANSWER
    assert 1 <= answer.shown < 100
    assert lines[1 : 1 + answer.shown] == [formatting.topic_line(t) for t in topics[: answer.shown]]
    assert lines[-1] == f"{100 - answer.shown + 7} more topics."


# --- Refusals ---------------------------------------------------------------


async def test_normal_group_has_no_topics(tmp_path: Path) -> None:
    fake = scene()
    with pytest.raises(NoTopics) as caught:
        await run(fake, tmp_path, chat=PLAIN.chat_id)
    assert errors.mcp_message_for(caught.value) == "This chat has no topics."
    assert not any(name == "forum_topics" for name, _ in fake.calls)


async def test_excluded_group_refused_before_topics(tmp_path: Path) -> None:
    fake = scene()
    waiter = FloodWaiter(no_sleep, lambda _: None)
    path = list_file(tmp_path, f"{FORUM.chat_id}\n")
    with pytest.raises(ChatExcluded):
        await service.list_topics(FORUM.chat_id, 20, lambda _c: fake, waiter, path)
    assert not any(name == "forum_topics" for name, _ in fake.calls)


# --- Paging -----------------------------------------------------------------


async def test_pages_until_the_end(tmp_path: Path) -> None:
    fake = scene()
    many(fake, 250)
    result = await run(fake, tmp_path, limit=5)
    assert [name for name, _ in fake.calls].count("forum_topics") == 3
    assert result.more == 245


async def test_paging_stops_after_10_pages(tmp_path: Path) -> None:
    fake = scene()
    many(fake, 1205)
    result = await run(fake, tmp_path, limit=5)
    assert [name for name, _ in fake.calls].count("forum_topics") == 10
    assert result.more == 1000 - 5


async def test_deleted_topics_are_not_listed_or_counted(tmp_path: Path) -> None:
    fake = scene()
    fake.topics[FORUM.chat_id][4] = FakeTopic("Old Plans", deleted=True, last_date=NOW)
    result = await run(fake, tmp_path, limit=1)
    assert [t.number for t in result.topics] == [2]
    assert result.more == 2


async def test_list_topics_more_ignores_excluded(tmp_path: Path) -> None:
    # Row p: "Medical" is excluded; with limit 1 only "General" is left over, not two topics.
    fake = scene()
    waiter = FloodWaiter(no_sleep, lambda _: None)
    path = list_file(tmp_path, f"topic: {FORUM.chat_id} 3 Medical\n")
    result = await service.list_topics(FORUM.chat_id, 1, lambda _c: fake, waiter, path)
    assert [t.name for t in result.topics] == ["Trips"]
    assert result.more == 1
