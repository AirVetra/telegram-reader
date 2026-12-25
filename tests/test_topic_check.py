"""The topic check of each call and the topic rules of `Access` (spec 018, tech spec 2.2, 2.3).

@spec: 018-forum-topics
"""

import datetime
import logging

import pytest
from fakes import FakeTelegram, FakeTopic

from tg_reader import access, errors, secrets_store, service
from tg_reader.access import Access, FolderRule, Gate, ListProblem, TopicState
from tg_reader.errors import (
    ChatExcluded,
    ChatNotOpen,
    ExclusionListProblem,
    FloodWait,
    LongWait,
    Offline,
    SessionEnded,
    SignInInvalid,
    TgError,
    TopicsUnchecked,
)
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import ChatInfo, ChatKind, Me, MessageInfo
from tg_reader.waits import FloodWaiter

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")
WHEN = datetime.datetime(2026, 12, 18, 12, 0, tzinfo=datetime.UTC)
FORUM = ChatInfo(-1001000000018, ChatKind.SUPERGROUP, "Family Forum", None, False, forum=True)
TRAVEL = ChatInfo(-1001000000020, ChatKind.SUPERGROUP, "Travel Forum", None, False, forum=True)
PLAIN = ChatInfo(-1001000000019, ChatKind.SUPERGROUP, "Plain Group", None, False)
ME = Me("Test", "User", "+10000001234", 1)


async def _no_sleep(_: float) -> None:
    return None


def fake_with(*chats: ChatInfo) -> FakeTelegram:
    fake = FakeTelegram()
    fake.dialogs = list(chats)
    for chat in chats:
        if chat.forum:
            fake.topics[chat.chat_id] = {
                1: FakeTopic("General"),
                2: FakeTopic("Trips"),
                3: FakeTopic("Medical"),
                4: FakeTopic("Old Plans", deleted=True),
            }
    return fake


async def build(fake: FakeTelegram, text: str, folders: list[FolderRule] | None = None) -> Access:
    fake.folders = folders or []
    ctx = await service.build_context(fake, ME, access.parse(text), FloodWaiter(_no_sleep))
    return ctx.access


def topic_requests(fake: FakeTelegram) -> list[tuple[object, ...]]:
    return [args for name, args in fake.calls if name == "topic_titles"]


def msg(topic_id: int | None) -> MessageInfo:
    return MessageInfo(1, WHEN, "Anna Test", None, "hello", topic_id=topic_id)


# --- the check in build_context ------------------------------------------------


async def test_checked_group_skips_its_excluded_topic() -> None:
    fake = fake_with(FORUM)
    checker = await build(fake, f"topic: {FORUM.chat_id} 3 Medical\n")
    assert topic_requests(fake) == [(FORUM.chat_id, (3,))]
    assert checker.problem is None
    assert not checker.is_unchecked(FORUM)
    assert checker.excluded_topics(FORUM) == {3}
    readable = checker.check(FORUM)
    assert readable.skip_topics == {3}
    assert not readable.allows(msg(3))
    assert readable.allows(msg(2))
    assert readable.allows(msg(None))  # General


async def test_excluded_general_topic_skips_messages_without_header() -> None:
    readable = (await build(fake_with(FORUM), f"topic: {FORUM.chat_id} 1\n")).check(FORUM)
    assert not readable.allows(msg(None))
    assert not readable.allows(msg(1))


async def test_no_topic_lines_sends_no_request() -> None:
    fake = fake_with(FORUM)
    checker = await build(fake, f"{PLAIN.chat_id}\n")
    assert topic_requests(fake) == []
    assert checker.check(FORUM).skip_topics == frozenset()


async def test_wholly_excluded_group_by_number_is_skipped_without_request() -> None:
    fake = fake_with(FORUM)
    checker = await build(fake, f"topic: {FORUM.chat_id} 9\n{FORUM.chat_id}\n")
    assert topic_requests(fake) == []
    assert checker.problem is None  # topic 9 is never asked about
    with pytest.raises(ChatExcluded):
        checker.check(FORUM)


async def test_wholly_excluded_group_by_folder_is_skipped_without_request() -> None:
    fake = fake_with(FORUM)
    folder = FolderRule("Family", included_ids=frozenset({FORUM.chat_id}))
    checker = await build(fake, f"topic: {FORUM.chat_id} 3\nfolder: Family\n", [folder])
    assert topic_requests(fake) == []
    with pytest.raises(ChatExcluded):
        checker.check(FORUM)


async def test_failed_request_makes_group_unchecked(caplog: pytest.LogCaptureFixture) -> None:
    fake = fake_with(FORUM, PLAIN)
    fake.errors["topic_titles"] = TgError("ChannelPrivate")
    with caplog.at_level(logging.DEBUG):
        checker = await build(fake, f"topic: {FORUM.chat_id} 3\n")
    assert checker.problem is None
    assert checker.is_unchecked(FORUM)
    assert checker.is_unavailable(FORUM)
    assert checker.filter([FORUM, PLAIN]) == [PLAIN]
    assert checker.try_check(FORUM) is None
    with pytest.raises(TopicsUnchecked):
        checker.check(FORUM)
    assert checker.check(PLAIN).skip_topics == frozenset()
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert "ChannelPrivate" in logged
    assert str(FORUM.chat_id) not in logged and "Medical" not in logged


async def test_group_no_longer_a_forum_is_unchecked_without_request() -> None:
    stale = ChatInfo(FORUM.chat_id, ChatKind.SUPERGROUP, "Family Forum", None, False)
    fake = fake_with(stale)
    checker = await build(fake, f"topic: {FORUM.chat_id} 3\n")
    assert topic_requests(fake) == []
    with pytest.raises(TopicsUnchecked):
        checker.check(stale)


async def test_basic_group_named_by_topic_line_is_unchecked() -> None:
    group = ChatInfo(-4, ChatKind.GROUP, "Small Group", None, False)
    fake = fake_with(group)
    checker = await build(fake, "topic: -4 3\n")
    assert topic_requests(fake) == []
    assert checker.is_unchecked(group)


async def test_group_outside_chat_list_is_unchecked_without_request() -> None:
    fake = fake_with(PLAIN)
    checker = await build(fake, f"topic: {FORUM.chat_id} 3\n")
    assert topic_requests(fake) == []
    assert checker.problem is None
    with pytest.raises(TopicsUnchecked):
        checker.check(FORUM)  # e.g. a public forum found by @name


async def test_unknown_topic_is_list_problem_with_its_line() -> None:
    fake = fake_with(FORUM, PLAIN)
    checker = await build(fake, f"# list\ntopic: {FORUM.chat_id} 3\ntopic: {FORUM.chat_id} 9\n")
    assert checker.problem == ListProblem(3, errors.exclusion_unknown_topic(FORUM.chat_id, 9))
    with pytest.raises(ExclusionListProblem):
        checker.check(PLAIN)  # closes every chat
    assert checker.filter([FORUM, PLAIN]) == []


async def test_deleted_excluded_topic_is_list_mistake() -> None:
    fake = fake_with(FORUM, PLAIN)
    checker = await build(fake, f"topic: {FORUM.chat_id} 4 Old Plans\n")
    assert checker.problem == ListProblem(1, errors.exclusion_unknown_topic(FORUM.chat_id, 4))
    with pytest.raises(ExclusionListProblem) as caught:
        checker.check(PLAIN)
    assert errors.mcp_message_for(caught.value) == errors.exclusion_problem(
        1, f"chat {FORUM.chat_id} has no topic 4"
    )


async def test_lowest_line_wins_across_groups() -> None:
    fake = fake_with(FORUM, TRAVEL)
    text = (
        f"topic: {FORUM.chat_id} 2\n"  # FORUM is checked first (first line)
        f"topic: {TRAVEL.chat_id} 9\n"
        f"topic: {FORUM.chat_id} 8\n"
    )
    checker = await build(fake, text)
    assert [args[0] for args in topic_requests(fake)] == [FORUM.chat_id, TRAVEL.chat_id]
    assert checker.problem == ListProblem(2, errors.exclusion_unknown_topic(TRAVEL.chat_id, 9))


async def test_long_wait_is_raised() -> None:
    fake = fake_with(FORUM)
    fake.errors["topic_titles"] = FloodWait(3600)
    with pytest.raises(LongWait):
        await build(fake, f"topic: {FORUM.chat_id} 3\n")


async def test_offline_is_raised() -> None:
    fake = fake_with(FORUM)
    fake.errors["topic_titles"] = Offline("Offline")
    with pytest.raises(Offline):
        await build(fake, f"topic: {FORUM.chat_id} 3\n")


async def test_session_ended_clears_session_and_raises_sign_in_invalid() -> None:
    secrets_store.save(CREDS)
    fake = fake_with(FORUM)
    fake.errors["topic_titles"] = SessionEnded("SessionEnded")
    with pytest.raises(SignInInvalid), service.clearing_ended_session(CREDS.session):
        await build(fake, f"topic: {FORUM.chat_id} 3\n")
    assert secrets_store.load() == CREDS.without_session()


async def test_cached_chat_list_still_checks_topics() -> None:
    fake = fake_with(FORUM)
    cached = service.CachedChats(chats=[FORUM], peers={})
    ctx = await service.build_context(
        fake, ME, access.parse(f"topic: {FORUM.chat_id} 3\n"), FloodWaiter(_no_sleep), cached=cached
    )
    assert topic_requests(fake) == [(FORUM.chat_id, (3,))]
    assert ctx.access.check(FORUM).skip_topics == {3}


# --- Access rules -----------------------------------------------------------


def test_unchecked_group_is_closed() -> None:
    checker = Access(access.parse(f"topic: {FORUM.chat_id} 3\n")).with_topics(
        TopicState(unchecked=frozenset({FORUM.chat_id}))
    )
    assert checker.try_check(FORUM) is None
    with pytest.raises(TopicsUnchecked) as caught:
        checker.check(FORUM)
    assert errors.mcp_message_for(caught.value) == (
        "This chat cannot be checked for excluded topics right now, so it cannot be read."
    )


def test_group_without_recorded_check_is_closed_by_default() -> None:
    checker = Access(access.parse(f"topic: {FORUM.chat_id} 3\n"))  # no with_topics
    assert checker.is_unchecked(FORUM)
    assert not checker.is_unchecked(PLAIN)
    with pytest.raises(TopicsUnchecked):
        checker.check(FORUM)


def test_stale_forum_flag_keeps_topic_closed() -> None:
    stale = ChatInfo(FORUM.chat_id, ChatKind.SUPERGROUP, "Family Forum", None, False)
    checker = Access(access.parse(f"topic: {FORUM.chat_id} 3\n")).with_topics(
        TopicState(checked={FORUM.chat_id: frozenset({3})})
    )
    readable = checker.check(stale)
    assert readable.skip_topics == {3}
    assert not readable.allows(msg(3))


def test_topic_problem_is_folded_into_problem() -> None:
    problem = ListProblem(2, errors.exclusion_unknown_topic(FORUM.chat_id, 9))
    checker = Access(access.parse(f"topic: {FORUM.chat_id} 9\n")).with_topics(
        TopicState(problem=problem)
    )
    assert checker.problem == problem


def test_whole_group_exclusion_wins_over_unchecked() -> None:
    checker = Access(access.parse(f"topic: {FORUM.chat_id} 3\n{FORUM.chat_id}\n"))
    with pytest.raises(ChatExcluded):
        checker.check(FORUM)


def test_topics_unchecked_comes_after_chat_not_open() -> None:
    gate = Gate(mode="review", account_ids=frozenset({FORUM.chat_id}))
    checker = Access(access.parse(f"topic: {FORUM.chat_id} 3\n")).with_gate(gate)
    with pytest.raises(ChatNotOpen):
        checker.check(FORUM)
    opened = Gate(
        mode="review",
        account_ids=frozenset({FORUM.chat_id}),
        opened_numbers=frozenset({FORUM.chat_id}),
    )
    with pytest.raises(TopicsUnchecked):
        Access(access.parse(f"topic: {FORUM.chat_id} 3\n")).with_gate(opened).check(FORUM)


def test_list_problem_comes_first() -> None:
    checker = Access(access.parse(f"topic: {FORUM.chat_id}\n"))
    with pytest.raises(ExclusionListProblem):
        checker.check(FORUM)


def test_names_of_a_topic_group_stay_visible() -> None:
    checker = Access(access.parse(f"topic: {FORUM.chat_id} 3\n"))
    assert not checker.hides_name(FORUM)
    assert not checker.hides_name_by_exclusion(FORUM)


def test_new_error_texts_word_for_word() -> None:
    assert errors.mcp_message_for(errors.TopicExcluded("TopicExcluded")) == (
        "This topic is excluded by the owner, so it cannot be read."
    )
    assert errors.message_for(errors.TopicsUnchecked("TopicsUnchecked")) == errors.TOPICS_UNCHECKED
    assert errors.TOPIC_COUNT_NOTE == "(a topic is excluded; the count may include it)"
