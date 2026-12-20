"""The `topic:` line of the exclusion list (spec 018, tech spec 2.1).

@spec: 018-forum-topics
"""

import pytest

from tg_reader import access, errors
from tg_reader.access import Access, ListProblem
from tg_reader.telegram.models import ChatInfo, ChatKind

FORUM_ID = -1001000000018
FORUM = ChatInfo(FORUM_ID, ChatKind.SUPERGROUP, "Family Forum", None, False, forum=True)
PLAIN = ChatInfo(-1001000000019, ChatKind.SUPERGROUP, "Plain Group", None, False)


def test_topic_line_names_one_topic_and_ignores_the_note() -> None:
    result = access.parse(f"# list\ntopic: {FORUM_ID} 3 Medical notes here\n")
    assert result.problem is None
    assert result.topics == {FORUM_ID: {3: 2}}
    assert result.notes == {}
    assert not result.is_empty


def test_topic_line_without_note() -> None:
    assert access.parse(f"topic: {FORUM_ID} 2").topics == {FORUM_ID: {2: 1}}


def test_duplicate_topic_line_counts_once_with_first_line() -> None:
    text = f"topic: {FORUM_ID} 3 Medical\ntopic: {FORUM_ID} 2\ntopic: {FORUM_ID} 3 again\n"
    assert access.parse(text).topics == {FORUM_ID: {3: 1, 2: 2}}


def test_topic_numbers_at_the_bounds() -> None:
    text = f"topic: {FORUM_ID} 1\ntopic: {FORUM_ID} 2147483647\n"
    assert access.parse(text).topics == {FORUM_ID: {1: 1, 2147483647: 2}}


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        ("topic:", errors.EXCLUSION_NO_CHAT_NUMBER),
        ("topic: Family 3", errors.EXCLUSION_NO_CHAT_NUMBER),
        ("topic: 0 3", errors.EXCLUSION_ZERO),
        ("topic: 1000000018 3", errors.EXCLUSION_NOT_A_GROUP),
        (f"topic: {FORUM_ID}", errors.EXCLUSION_NO_TOPIC_NUMBER),
        (f"topic: {FORUM_ID} Medical", errors.EXCLUSION_NO_TOPIC_NUMBER),
        (f"topic: {FORUM_ID} 0", errors.EXCLUSION_NO_TOPIC_NUMBER),
        (f"topic: {FORUM_ID} -3", errors.EXCLUSION_NO_TOPIC_NUMBER),
        (f"topic: {FORUM_ID} 2147483648", errors.EXCLUSION_NO_TOPIC_NUMBER),
        (f"topic: {FORUM_ID} 2.5", errors.EXCLUSION_NO_TOPIC_NUMBER),
    ],
)
def test_topic_line_mistake_names_its_line(line: str, reason: str) -> None:
    result = access.parse(f"# list\n{FORUM_ID - 1} other\n{line}\n")
    assert result.problem == ListProblem(3, reason)
    assert result.topics == {} and result.notes == {}


def test_mistake_texts_word_for_word() -> None:
    assert errors.EXCLUSION_NO_TOPIC_NUMBER == "no topic number after the chat number"
    assert errors.EXCLUSION_NOT_A_GROUP == "a topic line must name a group by its chat number"
    assert errors.exclusion_unknown_topic(FORUM_ID, 9) == f"chat {FORUM_ID} has no topic 9"


def test_old_form_still_closes_the_whole_group() -> None:
    result = access.parse(f"{FORUM_ID} topic 3 Medical\n")
    assert result.topics == {}
    assert result.notes == {FORUM_ID: "topic 3 Medical"}
    assert Access(result).is_excluded(FORUM)


def test_topic_line_in_opened_list_is_a_mistake() -> None:
    result = access.parse_opened(f"mode: review\ntopic: {FORUM_ID} 3\n")
    assert result.problem == access.OpenedProblem(2, errors.OPENED_NO_ENTRY)


def test_counts_and_status_line_ignore_topic_lines() -> None:
    result = access.parse(f"topic: {FORUM_ID} 3\n{PLAIN.chat_id}\n")
    counts = Access(result).counts([FORUM, PLAIN])
    assert counts == (1, 1, 0)
    assert errors.excluded_chats_line(*counts) == "Excluded chats: 1 (by number: 1, by folder: 0)"


def test_topic_line_does_not_exclude_or_hide_the_group() -> None:
    checker = Access(access.parse(f"topic: {FORUM_ID} 3\n"))
    assert not checker.is_excluded(FORUM)
    assert not checker.hides_name(FORUM)
