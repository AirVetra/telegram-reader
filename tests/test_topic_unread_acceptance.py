"""Acceptance tests of spec 037 part B: unread counts by topic in `list_topics`.

@spec: 037-pins-and-topic-unread
@regression
"""

import datetime
from dataclasses import replace
from pathlib import Path

import pytest
from fakes import FakeTelegram, FakeTopic
from pinned_world import BOARD, BOOKS, GARDEN, NOW, call, scene, serve
from test_read_messages import utc_zone  # noqa: F401 - autouse fixture

from tg_reader import errors, formatting, secrets_store
from tg_reader.secrets_store import Credentials

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")
FORUM = GARDEN.chat_id


@pytest.fixture(autouse=True)
def signed_in() -> None:
    secrets_store.save(CREDS)


def ago(minutes: int) -> datetime.datetime:
    return NOW - datetime.timedelta(minutes=minutes)


def garden(**topics: FakeTopic) -> FakeTelegram:
    """The forum with the topics given as t<number>=FakeTopic."""
    fake = scene()
    fake.topics[FORUM] = {int(key[1:]): topic for key, topic in topics.items()}
    return fake


def many(count: int, unread: set[int]) -> FakeTelegram:
    """`count` topics, number 1 the newest; the numbers in `unread` hold 1 unread message."""
    fake = scene()
    fake.topics[FORUM] = {
        n: FakeTopic(f"Topic {n}", last_date=ago(n), unread=1 if n in unread else 0)
        for n in range(1, count + 1)
    }
    return fake


async def topics(fake: FakeTelegram, tmp_path: Path, exclusions: str = "", **args: object) -> str:
    server = serve(fake, tmp_path, exclusions)
    return await call(server, "list_topics", chat=args.pop("chat", FORUM), **args)


def lines(text: str) -> list[str]:
    return [line for line in text.split("\n") if line[:1].isdigit()]


def listed(text: str) -> list[int]:
    return [int(line.split()[0]) for line in lines(text) if "  " in line]


def topic_requests(fake: FakeTelegram) -> int:
    return [name for name, _ in fake.calls].count("forum_topics")


# --- B1: the counts ------------------------------------------------------------


async def test_ac_b1_unread_and_mentions(tmp_path: Path) -> None:
    fake = garden(t2=FakeTopic("Plants", last_date=ago(1), unread=5, mentions=1))
    [line] = lines(await topics(fake, tmp_path))
    assert line.endswith("  unread 5  mentions 1")


async def test_ac_b2_nothing_unread_looks_as_before(tmp_path: Path) -> None:
    fake = garden(t2=FakeTopic("Plants", last_date=ago(1)))
    [line] = lines(await topics(fake, tmp_path))
    assert line == f"2  Plants  last {ago(1):%Y-%m-%d %H:%M}"


@pytest.mark.parametrize(
    ("topic", "tail"),
    [
        (FakeTopic("Plants", locked=True, unread=2), "unread 2  locked"),
        (FakeTopic("General", hidden=True, unread=3), "unread 3  hidden"),
        (FakeTopic("Plants", unread=None, mentions=None), "unread unknown"),
    ],
    ids=["ac-b3-closed", "ac-b4-hidden", "ac-b5-unknown"],
)
async def test_ac_b3_b4_b5_marks(tmp_path: Path, topic: FakeTopic, tail: str) -> None:
    [line] = lines(await topics(garden(t1=topic), tmp_path))
    assert line.endswith(f"  {tail}")


# --- B2: only the unread topics ------------------------------------------------


async def test_ac_b7_only_unread_newest_first(tmp_path: Path) -> None:
    fake = garden(
        t1=FakeTopic("General", last_date=ago(1)),
        t2=FakeTopic("Plants", last_date=ago(3), unread=2),
        t3=FakeTopic("Tools", last_date=ago(2), unread=1),
    )
    text = await topics(fake, tmp_path, unread_only=True)
    assert listed(text) == [3, 2]
    assert text.startswith(formatting.HEADER)


async def test_ac_b8_a_mention_alone_and_unknown_counts_are_listed(tmp_path: Path) -> None:
    fake = garden(
        t2=FakeTopic("Plants", last_date=ago(1), mentions=1),
        t3=FakeTopic("Tools", last_date=ago(2), unread=None, mentions=None),
        t4=FakeTopic("Board", last_date=ago(3)),
    )
    assert listed(await topics(fake, tmp_path, unread_only=True)) == [2, 3]


async def test_ac_b9_old_unread_topics_are_found(tmp_path: Path) -> None:
    unread = set(range(1, 11)) | set(range(271, 301))
    all_of_them = await topics(many(300, unread), tmp_path, unread_only=True, limit=100)
    assert listed(all_of_them) == sorted(unread)
    default = await topics(many(300, unread), tmp_path, unread_only=True)
    assert len(listed(default)) == 20
    assert default.split("\n")[-1] == "20 more topics have unread messages."


@pytest.mark.parametrize("unread_only", [False, True])
async def test_ac_b10_more_than_1000_topics(tmp_path: Path, unread_only: bool) -> None:
    text = await topics(many(1001, {1}), tmp_path, unread_only=unread_only)
    assert text.split("\n")[-1] == "Only the first 1,000 topics were checked."


@pytest.mark.parametrize("count", [999, 1000])
@pytest.mark.parametrize("unread_only", [False, True])
async def test_up_to_1000_topics_has_no_cap_line(
    tmp_path: Path, count: int, unread_only: bool
) -> None:
    text = await topics(many(count, {1}), tmp_path, unread_only=unread_only)
    assert "were checked" not in text


async def test_capped_and_nothing_unread(tmp_path: Path) -> None:
    text = await topics(many(1001, set()), tmp_path, unread_only=True)
    assert text == ("No topics with unread messages.\nOnly the first 1,000 topics were checked.")


async def test_ac_b11_nothing_unread(tmp_path: Path) -> None:
    text = await topics(many(3, set()), tmp_path, unread_only=True)
    assert text == "No topics with unread messages."


async def test_ac_b12_a_group_that_is_not_joined(tmp_path: Path) -> None:
    fake = many(3, {1})
    fake.dialogs = [BOOKS]
    fake.public["garden_club_test"] = replace(GARDEN, username="garden_club_test", joined=False)
    answer = await topics(fake, tmp_path, chat="@garden_club_test", unread_only=True)
    assert answer == "Unread counts are available only for groups you are in."
    assert topic_requests(fake) == 0
    plain = await topics(fake, tmp_path, chat="@garden_club_test")
    assert listed(plain) == [1, 2, 3]
    assert "unread" not in plain.removeprefix(formatting.HEADER)


async def test_ac_b13_a_group_without_topics(tmp_path: Path) -> None:
    text = await topics(scene(), tmp_path, chat=BOOKS.chat_id, unread_only=True)
    assert text == "This chat has no topics."


# --- B3: safety ----------------------------------------------------------------


async def test_ac_b14_an_excluded_topic_is_nowhere(tmp_path: Path) -> None:
    fake = many(25, set(range(1, 26)))
    fake.topics[FORUM][BOARD] = FakeTopic("canary", last_date=ago(0), unread=99, mentions=9)
    text = await topics(fake, tmp_path, f"topic: {FORUM} {BOARD}\n", unread_only=True)
    assert "canary" not in text
    assert "99" not in text
    assert BOARD not in listed(text)
    assert text.split("\n")[-1] == "4 more topics have unread messages."


@pytest.mark.parametrize(
    ("exclusions", "expected"),
    [(f"{FORUM}\n", "This chat is excluded by the owner, so it cannot be read.")],
)
async def test_ac_b15_an_excluded_group(tmp_path: Path, exclusions: str, expected: str) -> None:
    fake = many(3, {1})
    assert await topics(fake, tmp_path, exclusions, unread_only=True) == expected
    assert topic_requests(fake) == 0


async def test_ac_b15_a_closed_group(tmp_path: Path) -> None:
    fake = many(3, {1})
    fake.dialogs = [BOOKS]
    (tmp_path / "opened-chats.txt").write_text("mode: review\n", encoding="utf-8")
    await call(serve(fake, tmp_path), "find_chats", text="Book")  # writes the known chats
    fake.add_chat(GARDEN)
    text = await topics(fake, tmp_path, unread_only=True)
    assert text == "This chat is not open yet. The owner has not opened it."
    assert topic_requests(fake) == 0


async def test_ac_b15_an_unchecked_group(tmp_path: Path) -> None:
    fake = many(3, {1})
    fake.dialogs = [BOOKS]  # the forum is public, outside the chat list, so it cannot be checked
    fake.public["garden_club_test"] = GARDEN
    text = await topics(
        fake, tmp_path, f"topic: {FORUM} {BOARD}\n", chat="@garden_club_test", unread_only=True
    )
    assert text == errors.TOPICS_UNCHECKED
    assert topic_requests(fake) == 0


async def test_ac_b16_no_other_requests(tmp_path: Path) -> None:
    before = many(3, set())
    await topics(before, tmp_path)
    after = many(3, {1})
    await topics(after, tmp_path, unread_only=True)
    assert [name for name, _ in after.calls] == [name for name, _ in before.calls]
    assert after.write_requests == []
