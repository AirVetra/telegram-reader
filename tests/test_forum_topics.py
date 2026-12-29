"""Spec 018, topic labels: `service.label_topics` in every message answer and the topic line of
`formatting.message_block` (tech spec 2.6 "Topic labels", 2.7, 2.8).

@spec: 018-forum-topics

Synthetic scene only: "Family Forum" (topics "General" 1, "Trips" 2, "Medical" 3, a deleted
topic 4) and "Plain Group". No network, no real account, the in-memory keyring.
"""

import datetime
import logging
from pathlib import Path

import pytest
from fakes import FakeTelegram, FakeTopic
from test_read_messages import utc_zone  # noqa: F401 - autouse fixture

from tg_reader import errors, formatting, secrets_store, service
from tg_reader.errors import (
    ApiKeysRejected,
    FloodWait,
    LongWait,
    Offline,
    SessionEnded,
    SignInInvalid,
    TgError,
)
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import (
    ChatInfo,
    ChatKind,
    GlobalPage,
    Hit,
    MessageInfo,
    MessagePage,
    TopicLabel,
    TopicSearchPage,
)
from tg_reader.waits import FloodWaiter

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")
WHEN = datetime.datetime(2026, 12, 18, 12, 0, tzinfo=datetime.UTC)
FORUM = ChatInfo(-1001000000018, ChatKind.SUPERGROUP, "Family Forum", None, False, forum=True)
PLAIN = ChatInfo(-1001000000019, ChatKind.SUPERGROUP, "Plain Group", None, False)


@pytest.fixture(autouse=True)
def signed_in() -> None:
    secrets_store.save(CREDS)


async def no_sleep(_: float) -> None:
    return None


def list_file(tmp_path: Path) -> Path:
    path = tmp_path / "list.txt"
    path.write_text("", encoding="utf-8")
    return path


def msg(msg_id: int, topic_id: int | None, text: str = "hello", **kw: object) -> MessageInfo:
    return MessageInfo(msg_id, WHEN, "Anna Test", None, text, topic_id=topic_id, **kw)  # type: ignore[arg-type]


def topics() -> dict[int, FakeTopic]:
    return {
        1: FakeTopic("General"),
        2: FakeTopic("Trips"),
        3: FakeTopic("Medical"),
        4: FakeTopic("Old Plans", deleted=True),
    }


def scene() -> FakeTelegram:
    fake = FakeTelegram()
    fake.dialogs = [FORUM, PLAIN]
    fake.topics[FORUM.chat_id] = topics()
    fake.messages[FORUM.chat_id] = [msg(10, 2), msg(9, None), msg(8, 4), msg(7, 2)]
    fake.messages[PLAIN.chat_id] = [msg(5, None)]
    return fake


async def read(fake: FakeTelegram, tmp_path: Path, chat: ChatInfo) -> str:
    result = await service.read_messages(
        chat.chat_id, 20, None, None, None, lambda _c: fake, FloodWaiter(no_sleep),
        list_file(tmp_path),
    )  # fmt: skip
    return formatting.read_messages_text(result)


def name_calls(fake: FakeTelegram) -> list[tuple[object, ...]]:
    return [args for name, args in fake.calls if name == "topic_titles"]


# --- texts and formatting ----------------------------------------------------------


def test_topic_label_text() -> None:
    assert errors.topic_label("Trips", 2) == "topic: Trips (2)"
    assert errors.topic_label(None, 4) == "topic: (4)"


def test_topic_line_follows_the_first_line() -> None:
    block = formatting.message_block(
        MessageInfo(3, WHEN, "Anna Test", None, "hi", reply_to=1, topic=TopicLabel(2, "Trips"))
    )
    assert block.split("\n")[1:3] == ["topic: Trips (2)", "reply to 1"]


def test_topic_name_has_single_spaces() -> None:
    block = formatting.message_block(
        MessageInfo(3, WHEN, "Anna Test", None, "hi", topic=TopicLabel(2, "Trips \n  2027"))
    )
    assert block.split("\n")[1] == "topic: Trips 2027 (2)"


def test_message_without_label_prints_as_before() -> None:
    plain = MessageInfo(3, WHEN, "Anna Test", None, "hi")
    assert "topic:" not in formatting.message_block(plain)


# --- service --------------------------------------------------------------------


async def test_read_labels_with_names_and_one_request(tmp_path: Path) -> None:
    fake = scene()
    text = await read(fake, tmp_path, FORUM)
    assert "#10  2026-12-18 12:00  Anna Test\ntopic: Trips (2)\n" in text
    assert "#9  2026-12-18 12:00  Anna Test\ntopic: General (1)\n" in text
    assert name_calls(fake) == [(FORUM.chat_id, (2, 1, 4))]


async def test_deleted_topic_shows_number_only(tmp_path: Path) -> None:
    text = await read(scene(), tmp_path, FORUM)
    assert "#8  2026-12-18 12:00  Anna Test\ntopic: (4)\n" in text


async def test_plain_group_sends_no_names_request(tmp_path: Path) -> None:
    fake = scene()
    text = await read(fake, tmp_path, PLAIN)
    assert "topic:" not in text
    assert name_calls(fake) == []


@pytest.mark.parametrize(
    "error", [TgError("TopicIdInvalid"), LongWait(600, "10 minutes")], ids=["error", "long-wait"]
)
async def test_failed_names_request_gives_number_only_labels(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, error: TgError
) -> None:
    fake = scene()
    fake.errors["topic_titles"] = error
    with caplog.at_level(logging.DEBUG):
        text = await read(fake, tmp_path, FORUM)
    assert "topic: (2)" in text and "topic: (1)" in text
    assert "Trips" not in text
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert error.error_name in logged
    for secret in (str(FORUM.chat_id), "Family Forum", "Trips", "hello"):
        assert secret not in logged
    assert "(2)" not in logged and "(4)" not in logged


@pytest.mark.parametrize("error", [ApiKeysRejected("ApiKeysRejected"), Offline("Offline")])
async def test_key_and_network_errors_propagate(tmp_path: Path, error: TgError) -> None:
    fake = scene()
    fake.errors["topic_titles"] = error
    with pytest.raises(type(error)):
        await read(fake, tmp_path, FORUM)


async def test_ended_session_is_sign_in_invalid(tmp_path: Path) -> None:
    fake = scene()
    fake.errors["topic_titles"] = SessionEnded("SessionEnded")
    with pytest.raises(SignInInvalid):
        await read(fake, tmp_path, FORUM)


async def test_search_chat_labels(tmp_path: Path) -> None:
    fake = scene()
    result = await service.search_chat(
        FORUM.chat_id, "hello", 20, lambda _c: fake, FloodWaiter(no_sleep), list_file(tmp_path),
    )  # fmt: skip
    text = formatting.search_chat_text(result)
    assert "#10  2026-12-18 12:00  Anna Test\ntopic: Trips (2)\n" in text


async def test_read_around_labels_target_and_neighbours(tmp_path: Path) -> None:
    fake = scene()
    result = await service.read_around(
        FORUM.chat_id, 9, 1, 1, lambda _c: fake, FloodWaiter(no_sleep), list_file(tmp_path)
    )
    assert result.target.topic == TopicLabel(1, "General")
    assert [m.topic for m in result.older] == [TopicLabel(4, None)]
    assert [m.topic for m in result.newer] == [TopicLabel(2, "Trips")]
    assert len(name_calls(fake)) == 1


async def test_read_replies_labels_answered_message_and_replies(tmp_path: Path) -> None:
    fake = scene()
    fake.messages[FORUM.chat_id] = [
        msg(12, 2, reply_to=10, reply_top=2),
        msg(11, 2, reply_to=10, reply_top=2),
        msg(10, 2),
    ]
    result = await service.read_replies(
        FORUM.chat_id, 10, 10, None, lambda _c: fake, FloodWaiter(no_sleep), list_file(tmp_path)
    )
    assert result.target.topic == TopicLabel(2, "Trips")
    assert [m.topic for m in result.replies] == [TopicLabel(2, "Trips")] * 2


def forums(count: int) -> list[ChatInfo]:
    return [
        ChatInfo(-1001000000100 - i, ChatKind.SUPERGROUP, f"Forum {i}", None, False, forum=True)
        for i in range(count)
    ]


async def test_search_all_names_at_most_ten_forum_groups(tmp_path: Path) -> None:
    fake = FakeTelegram()
    groups = forums(11)
    fake.dialogs = [*groups, PLAIN]
    for group in groups:
        fake.topics[group.chat_id] = topics()
    hits = [Hit(g.chat_id, WHEN, msg(i + 1, 2)) for i, g in enumerate(groups)]
    hits.append(Hit(PLAIN.chat_id, WHEN, msg(50, None)))
    fake.global_pages[None] = GlobalPage(tuple(hits), None, True)
    result = await service.search_all_chats(
        "hello", 50, lambda _c: fake, FloodWaiter(no_sleep), list_file(tmp_path)
    )
    labels = [item.message.topic for item in result.shown]
    assert labels[:10] == [TopicLabel(2, "Trips")] * 10
    assert labels[10] == TopicLabel(2, None)
    assert labels[11] is None  # the plain group
    assert len(name_calls(fake)) == 10
    text = formatting.search_all_text(result)
    assert "In: Forum 0 (chat -1001000000100)\n#1  2026-12-18 12:00  Anna Test\n" in text
    assert "topic: Trips (2)" in text.split("In: Forum 0")[1].split("\n")[2]


# --- slice 3: one topic in read_messages and search_chat (tech spec 2.4, 2.6) -----------

ANNA = ChatInfo(5001, ChatKind.PERSON, "Anna Test", "anna_test", False)
BORIS = ChatInfo(5002, ChatKind.PERSON, "Boris Test", "boris_test", False)


def topic_scene() -> FakeTelegram:
    fake = scene()
    fake.dialogs += [ANNA, BORIS]
    fake.topics[FORUM.chat_id][5] = FakeTopic("Summer  Trips 2027")
    fake.topics[FORUM.chat_id][6] = FakeTopic("Plans")
    fake.topics[FORUM.chat_id][7] = FakeTopic("PLANS")
    return fake


async def read_topic(
    fake: FakeTelegram, tmp_path: Path, topic: object, chat: ChatInfo = FORUM, **kw: object
) -> service.ReadResult:
    args: dict[str, object] = {"limit": 20, "before_message": None}
    args.update(kw)
    return await service.read_messages(
        chat.chat_id, args["limit"], args["before_message"], None, None,  # type: ignore[arg-type]
        lambda _c: fake, FloodWaiter(no_sleep), list_file(tmp_path), topic=topic,  # type: ignore[arg-type]
    )  # fmt: skip


def topic_calls(fake: FakeTelegram) -> list[str]:
    return [n for n, _ in fake.calls if n in ("topic_titles", "forum_topics", "read_messages")]


@pytest.mark.parametrize("topic", [2, "2", " 2 ", "Trips", "trips", "  TRIPS "])
async def test_topic_by_number_or_name_reads_that_topic(tmp_path: Path, topic: object) -> None:
    fake = topic_scene()
    result = await read_topic(fake, tmp_path, topic)
    assert [m.id for m in result.page.messages] == [10, 7]
    assert ("read_messages", (FORUM.chat_id, 20, None, None, 2)) in fake.calls


async def test_topic_name_uses_the_single_spaces_rule(tmp_path: Path) -> None:
    fake = topic_scene()
    fake.messages[FORUM.chat_id].append(msg(3, 5))
    result = await read_topic(fake, tmp_path, "summer trips\u00a02027")
    assert [m.id for m in result.page.messages] == [3]


async def test_superscript_digit_is_a_name_not_a_number(tmp_path: Path) -> None:
    fake = topic_scene()
    with pytest.raises(service.NoTopicName):
        await read_topic(fake, tmp_path, "\u00b2")
    assert "topic_titles" not in topic_calls(fake)


async def test_bool_topic_is_refused_without_a_request(tmp_path: Path) -> None:
    fake = topic_scene()
    with pytest.raises(service.NoTopicName):
        await read_topic(fake, tmp_path, True)
    assert topic_calls(fake) == []


@pytest.mark.parametrize("topic", [0, -1, "0", 2_147_483_648, "2147483648"])
async def test_topic_out_of_range_is_refused_without_a_request(
    tmp_path: Path, topic: object
) -> None:
    fake = topic_scene()
    with pytest.raises(service.NoSuchTopic):
        await read_topic(fake, tmp_path, topic)
    assert topic_calls(fake) == []


@pytest.mark.parametrize("topic", [9, 4])  # never existed; deleted
async def test_unknown_topic_number_asks_one_names_request(tmp_path: Path, topic: int) -> None:
    fake = topic_scene()
    with pytest.raises(service.NoSuchTopic):
        await read_topic(fake, tmp_path, topic)
    assert name_calls(fake) == [(FORUM.chat_id, (topic,))]
    assert "read_messages" not in topic_calls(fake)


@pytest.mark.parametrize("topic", ["Old Plans", "Holidays", "-2"])
async def test_unknown_topic_name(tmp_path: Path, topic: str) -> None:
    with pytest.raises(service.NoTopicName):
        await read_topic(topic_scene(), tmp_path, topic)


async def test_topic_name_matching_two_topics(tmp_path: Path) -> None:
    with pytest.raises(service.TopicNameNotUnique):
        await read_topic(topic_scene(), tmp_path, "plans")


async def test_topic_for_a_normal_group(tmp_path: Path) -> None:
    fake = topic_scene()
    with pytest.raises(service.NoTopics):
        await read_topic(fake, tmp_path, 9, chat=PLAIN)
    assert topic_calls(fake) == []


async def test_excluded_chat_refusal_comes_before_the_topic(tmp_path: Path) -> None:
    fake = topic_scene()
    path = tmp_path / "list.txt"
    path.write_text(f"{PLAIN.chat_id}\n{FORUM.chat_id}\n", encoding="utf-8")
    for chat in (PLAIN, FORUM):
        with pytest.raises(errors.ChatExcluded):
            await service.read_messages(
                chat.chat_id, 20, None, None, None, lambda _c: fake, FloodWaiter(no_sleep), path,
                topic=9,
            )  # fmt: skip
    assert topic_calls(fake) == []


async def test_topic_read_pages_with_before(tmp_path: Path) -> None:
    fake = topic_scene()
    fake.messages[FORUM.chat_id] = [msg(100 - i, 2) for i in range(25)]
    first = await read_topic(fake, tmp_path, 2)
    assert first.page.more and len(first.page.messages) == 20
    rest = await read_topic(fake, tmp_path, 2, before_message=first.page.messages[-1].id)
    assert [m.id for m in rest.page.messages] == [80, 79, 78, 77, 76]
    assert not rest.page.more


def dated(msg_id: int, topic: int | None, minutes: int, sender: ChatInfo = ANNA) -> MessageInfo:
    return MessageInfo(
        msg_id, WHEN - datetime.timedelta(minutes=minutes), sender.name, None, "packing list",
        topic_id=topic, sender_source=sender,
    )  # fmt: skip


async def search_topic(
    fake: FakeTelegram, tmp_path: Path, topic: object, **kw: object
) -> service.SearchResult:
    return await service.search_chat(
        FORUM.chat_id, kw.pop("words", "packing"), kw.pop("limit", 20),  # type: ignore[arg-type]
        lambda _c: fake, FloodWaiter(no_sleep), list_file(tmp_path), now=WHEN, topic=topic,  # type: ignore[arg-type]
        **kw,  # type: ignore[arg-type]
    )  # fmt: skip


async def test_topic_search_keeps_only_that_topic(tmp_path: Path) -> None:
    fake = topic_scene()
    fake.messages[FORUM.chat_id] = [dated(9, 2, 1), dated(8, None, 2), dated(7, 2, 3)]
    result = await search_topic(fake, tmp_path, "Trips")
    assert [m.id for m in result.page.messages] == [9, 7]
    (call,) = [a for n, a in fake.calls if n == "search_topic_page"]
    assert call == (FORUM.chat_id, 2, "packing", None, 0, None)
    assert "search_messages" not in [n for n, _ in fake.calls]


async def test_topic_search_period_and_sender(tmp_path: Path) -> None:
    fake = topic_scene()
    fake.messages[FORUM.chat_id] = [
        dated(9, 2, 2), dated(8, 2, 20, BORIS), dated(7, 2, 30), dated(6, 2, 200),
    ]  # fmt: skip
    result = await search_topic(
        fake, tmp_path, 2, since_hours=2, before="2026-12-18 11:55:00", sender="@anna_test"
    )
    assert [m.id for m in result.page.messages] == [7]
    (call,) = [a for n, a in fake.calls if n == "search_topic_page"]
    assert call[3] == ANNA.chat_id
    assert call[5] == datetime.datetime(2026, 12, 18, 11, 55, tzinfo=datetime.UTC)


async def test_topic_search_limit_gives_the_next_part_line(tmp_path: Path) -> None:
    fake = topic_scene()
    fake.messages[FORUM.chat_id] = [dated(100 - i, 2, i) for i in range(30)]
    result = await search_topic(fake, tmp_path, 2, limit=20)
    assert len(result.page.messages) == 20 and result.page.more
    assert formatting.search_chat_text(result).endswith(
        "More results may exist; ask for results before 2026-12-18 11:41:00."
    )


async def test_topic_search_with_excluded_topics_passes_the_budget_stop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = topic_scene()
    captured: list[object] = []

    async def fake_search_topic(*args: object, **kwargs: object) -> MessagePage:
        captured.append(args[-1])
        return MessagePage((), False)

    monkeypatch.setattr(service, "_search_topic", fake_search_topic)
    exclusion_path = list_file(tmp_path)
    exclusion_path.write_text(MEDICAL_LINE, encoding="utf-8")
    await service.search_chat(
        FORUM.chat_id,
        "packing",
        20,
        lambda _c: fake,
        FloodWaiter(no_sleep),
        exclusion_path,
        topic=2,
    )
    assert callable(captured[0])


class PagedFake(FakeTelegram):
    """Telegram treats `max_date` as a hint: every page holds 100 messages newer than it."""

    async def search_topic_page(self, chat, *, topic, words, sender, offset_id, max_date):  # type: ignore[no-untyped-def, override]
        self._record("search_topic_page", offset_id)
        start = 10_000 if offset_id == 0 else offset_id
        page = tuple(dated(start - 1 - i, 2, 0) for i in range(100))
        return TopicSearchPage(page, page[-1].id)


async def test_topic_search_pages_until_the_cap(tmp_path: Path) -> None:
    fake = PagedFake()
    fake.dialogs = [FORUM]
    fake.topics[FORUM.chat_id] = topics()
    result = await search_topic(fake, tmp_path, 2, before="2026-12-18 11:00:00")
    offsets = [a[0] for n, a in fake.calls if n == "search_topic_page"]
    assert offsets == [0, *range(9_900, 7_000, -100)]  # 30 pages, 3,000 messages
    assert result.page.messages == ()
    assert result.page.more
    # Nothing older than `before` was read, so the next part leaves that second.
    assert result.page.scanned_until == datetime.datetime(
        2026, 12, 18, 10, 59, 59, tzinfo=datetime.UTC
    )
    assert formatting.search_chat_text(result) == (
        f"{errors.not_looked_at('2026-12-18 10:59:59')}\n"
        f"{errors.no_messages_found_in_time('2026-12-18 10:59:59')}"
    )


async def test_topic_search_long_wait_repeats_one_page(tmp_path: Path) -> None:
    fake = topic_scene()
    fake.messages[FORUM.chat_id] = [dated(9, 2, 1)]
    fake.errors["search_topic_page"] = FloodWait(5)
    result = await search_topic(fake, tmp_path, 2)
    assert [m.id for m in result.page.messages] == [9]
    assert [n for n, _ in fake.calls].count("search_topic_page") == 2


# --- Excluded topics in every path (spec 018, tech spec 2.4, 2.6; rows d, n) -------------

MEDICAL_LINE = f"topic: {FORUM.chat_id} 3 Medical\n"


def excluded_list(tmp_path: Path) -> Path:
    path = tmp_path / "list.txt"
    path.write_text(MEDICAL_LINE, encoding="utf-8")
    return path


async def around(
    fake: FakeTelegram, tmp_path: Path, message: int, before: int = 1, after: int = 1
) -> service.AroundResult:
    return await service.read_around(
        FORUM.chat_id, message, before, after, lambda _c: fake, FloodWaiter(no_sleep),
        excluded_list(tmp_path),
    )  # fmt: skip


async def test_read_around_skips_excluded_neighbour(tmp_path: Path) -> None:
    fake = scene()
    fake.messages[FORUM.chat_id] = [
        msg(14, 2), msg(13, 3), msg(12, None), msg(11, 3), msg(10, 2), msg(9, 3), msg(8, None)
    ]  # fmt: skip
    result = await around(fake, tmp_path, 12)
    assert result.target.id == 12
    assert [m.id for m in result.older] == [10]
    assert [m.id for m in result.newer] == [14]
    assert not result.at_start and result.at_newest


async def test_read_around_window_reads_on_in_steps_of_100(tmp_path: Path) -> None:
    # 250 "Medical" messages below the target and one open message at the bottom.
    fake = scene()
    fake.messages[FORUM.chat_id] = [msg(300, None)] + [msg(n, 3) for n in range(299, 49, -1)]
    fake.messages[FORUM.chat_id] += [msg(49, 2)]
    result = await around(fake, tmp_path, 300, before=1, after=0)
    assert [m.id for m in result.older] == [49]
    assert result.at_start
    asks = [args for name, args in fake.calls if name == "messages_up_to"]
    assert all(args[-1] <= 100 for args in asks[1:])


async def test_read_around_window_stops_at_3000(tmp_path: Path) -> None:
    fake = scene()
    fake.messages[FORUM.chat_id] = [msg(5000, None)] + [msg(n, 3) for n in range(4999, 0, -1)]
    result = await around(fake, tmp_path, 5000, before=1, after=0)
    assert result.older == () and not result.at_start
    asks = [args for name, args in fake.calls if name == "messages_up_to"]
    assert sum(args[-1] for args in asks[1:]) + 2 <= 3001


async def test_read_replies_refuses_an_excluded_message(tmp_path: Path) -> None:
    fake = scene()
    fake.messages[FORUM.chat_id] = [msg(12, 3, reply_to=11), msg(11, 3), msg(10, 2)]
    with pytest.raises(errors.TopicExcluded):
        await service.read_replies(
            FORUM.chat_id, 11, 20, None, lambda _c: fake, FloodWaiter(no_sleep),
            excluded_list(tmp_path),
        )  # fmt: skip


async def test_read_cap_names_oldest_looked_at(tmp_path: Path) -> None:
    # Row n: the real reader; two "Trips" messages, then 3,008 of "Medical".
    from test_forum_topics_privacy import ReaderBacked

    fake = ReaderBacked()
    fake.dialogs = [FORUM]
    fake.topics[FORUM.chat_id] = topics()
    fake.messages[FORUM.chat_id] = [msg(3010, 2), msg(3009, 2)]
    fake.messages[FORUM.chat_id] += [msg(n, 3) for n in range(3008, 0, -1)]
    result = await service.read_messages(
        FORUM.chat_id, 5, None, None, None, lambda _c: fake, FloodWaiter(no_sleep),
        excluded_list(tmp_path),
    )  # fmt: skip
    assert [m.id for m in result.page.messages] == [3010, 3009]
    assert result.page.scanned_to == 11  # the 3,000th message looked at
    text = formatting.read_messages_text(result)
    assert text.endswith("More messages exist; ask for messages before 11.")


async def test_search_skipping_topics_keeps_the_sender_filter() -> None:
    # A group sender with excluded topics: Telethon still gets `from_user`, limit is the cap.
    from unittest.mock import MagicMock

    from telethon.tl import types

    from tg_reader import access
    from tg_reader.access import Readable
    from tg_reader.telegram.reader import TelethonReader

    seen: dict[str, object] = {}

    async def empty() -> object:
        return
        yield

    def iter_messages(peer: object, **kwargs: object) -> object:
        seen.update(kwargs)
        return empty()

    client = MagicMock()
    client.iter_messages = MagicMock(side_effect=iter_messages)
    reader = TelethonReader(client)
    reader._peers[FORUM.chat_id] = types.InputPeerChannel(1000000018, 1)  # type: ignore[attr-defined]
    reader._peers[-1001000000077] = types.InputPeerChannel(1000000077, 1)  # type: ignore[attr-defined]
    readable = Readable(FORUM, access._TOKEN, frozenset({3}))
    await reader.search_messages(
        readable, words="x", limit=5, sender=-1001000000077, scan_limit=3000
    )
    assert seen["limit"] == 3000
    assert seen["from_user"] == types.InputPeerChannel(1000000077, 1)
