"""Spec 041: the unread overview with messages, through the real server over a fake Telegram.

@spec: 041-what-i-missed
"""

from pathlib import Path

import pytest
from catchup_world import (
    HEADER,
    ask,
    chat,
    history,
    in_lines,
    msg,
    person,
    reads,
    shown_numbers,
    world,
)

from tg_reader import errors
from tg_reader.access import FolderRule
from tg_reader.telegram.models import ChatKind

OLDER = "Older unread messages are not shown"


# --- AC-1: without per_chat nothing changes ---------------------------------------------------


async def test_per_chat_zero_is_the_overview_of_before(tmp_path: Path) -> None:
    def scene():
        return world(person(1, count=2, mark=1), texts={1: history(3)})

    plain, zero = scene(), scene()
    assert await ask(plain, tmp_path) == await ask(zero, tmp_path, per_chat=0)
    assert [name for name, _ in plain.calls] == [name for name, _ in zero.calls]
    assert reads(zero) == []


# --- AC-2: the range of per_chat --------------------------------------------------------------


@pytest.mark.parametrize("value", [11, -1, 2.5])
async def test_per_chat_out_of_range_is_refused_before_telegram(
    tmp_path: Path, value: float
) -> None:
    fake = world(person(1, count=1))
    answer = await ask(fake, tmp_path, per_chat=value)
    assert answer == (True, "Ask for between 0 and 10 messages per chat.")
    assert fake.calls == []


# --- AC-7, AC-8: the read mark ----------------------------------------------------------------


async def test_only_messages_after_the_read_mark_are_shown(tmp_path: Path) -> None:
    fake = world(person(1, count=3, mark=17), texts={1: history(20)})
    is_error, text = await ask(fake, tmp_path, chat="Maria", per_chat=5)
    assert not is_error
    assert text.startswith(
        f"{HEADER}\n\nIn: Maria Test (chat 1), person, unread 3, mentions 0\n#20"
    )
    assert shown_numbers(text) == [20, 19, 18]
    assert OLDER not in text


async def test_three_thousand_unread_show_the_newest_five_with_one_request(
    tmp_path: Path,
) -> None:
    fake = world(person(1, count=3000, mark=100), texts={1: history(3100)})
    _, text = await ask(fake, tmp_path, chat="Maria", per_chat=5)
    assert shown_numbers(text) == [3100, 3099, 3098, 3097, 3096]
    assert text.endswith(
        "\nOlder unread messages are not shown; read_messages of this chat with before_message "
        "3096 shows the next, older part. Unread messages are those after 100."
    )
    assert [(r[0], r[1], r[4]) for r in reads(fake)] == [(1, 5, 100)]


# --- AC-11 to AC-13 and the empty lines -------------------------------------------------------


async def test_marked_unread_by_hand_has_its_line_and_no_request(tmp_path: Path) -> None:
    fake = world(person(1, marked_unread=True))
    _, text = await ask(fake, tmp_path, chat="Maria", per_chat=3)
    assert text.endswith("mentions 0\nMarked unread by hand; no unread messages.")
    assert reads(fake) == []


async def test_a_read_chat_named_says_no_unread_messages(tmp_path: Path) -> None:
    fake = world(person(1))
    _, text = await ask(fake, tmp_path, chat="Maria", per_chat=3)
    assert text.endswith("unread 0, mentions 0\nNo unread messages.")
    assert reads(fake) == []


async def test_nothing_above_the_mark_says_nothing_to_show(tmp_path: Path) -> None:
    fake = world(person(1, count=2, mark=9), texts={1: history(5)})
    _, text = await ask(fake, tmp_path, chat="Maria", per_chat=3)
    assert text.endswith("mentions 0\nNo unread messages to show.")


async def test_every_album_item_counts_toward_per_chat(tmp_path: Path) -> None:
    album = [msg(n, text="", media_label="[photo]") for n in (13, 12, 11)]
    fake = world(person(1, count=3, mark=10), texts={1: album})
    _, text = await ask(fake, tmp_path, chat="Maria", per_chat=2)
    assert shown_numbers(text) == [13, 12]
    assert OLDER in text


async def test_a_forward_from_an_excluded_source_is_hidden(tmp_path: Path) -> None:
    source = chat(-60, ChatKind.GROUP, "Secret Source Test")
    forwarded = msg(2, forward="forwarded from Secret Source Test", forward_source=source)
    fake = world(person(1, count=1, mark=1), source, texts={1: [forwarded]})
    _, text = await ask(fake, tmp_path, excluded="-60\n", chat="Maria", per_chat=3)
    assert "forwarded from a hidden sender" in text
    assert "Secret Source Test" not in text


# --- AC-20: the chat input --------------------------------------------------------------------


async def test_chat_gives_entries_to_the_matched_chats_only_muted_too(tmp_path: Path) -> None:
    club = chat(-5, ChatKind.GROUP, "Maria Club Test", count=1, mute=True)
    other = person(2, "Boris Test", count=1)
    fake = world(person(1, count=1), club, other, texts={1: [msg(1)], -5: [msg(1)], 2: [msg(1)]})
    _, text = await ask(fake, tmp_path, chat="Maria", per_chat=3)
    assert in_lines(text) == [
        "In: Maria Test (chat 1), person, unread 1, mentions 0",
        "In: Maria Club Test (chat -5), group, unread 1, mentions 0, muted",
    ]
    assert sorted(r[0] for r in reads(fake)) == [-5, 1]


async def test_more_than_twenty_matches_keep_the_more_line(tmp_path: Path) -> None:
    fake = world(*(person(n, f"Maria {n} Test") for n in range(1, 24)))
    _, text = await ask(fake, tmp_path, chat="Maria", per_chat=1)
    assert len(in_lines(text)) == 20
    assert text.endswith(f"\n\n{errors.more_chats_match(3)}")


async def test_a_name_that_matches_nothing_has_no_header(tmp_path: Path) -> None:
    answer = await ask(world(person(1, count=1)), tmp_path, chat="Zed", per_chat=3)
    assert answer == (False, errors.no_chat_matches("Zed"))


# --- chat with a period (functional 2.1) ------------------------------------------------------


async def test_the_period_limits_the_messages_and_keeps_the_older_line(tmp_path: Path) -> None:
    items = [msg(3, hours=1), msg(2, hours=40)]
    fake = world(person(1, count=2, mark=1), texts={1: items})
    _, text = await ask(fake, tmp_path, chat="Maria", per_chat=5, since_hours=24)
    assert shown_numbers(text) == [3]
    assert "before_message 3 shows" in text


@pytest.mark.parametrize(
    ("args", "refusal"),
    [
        ({"since_hours": 1, "since": "2026-12-23"}, errors.BOTH_PERIOD_ARGUMENTS),
        ({"since_hours": 0}, errors.BAD_HOURS),
        ({"since": "yesterday"}, errors.bad_since("yesterday")),
    ],
)
async def test_a_wrong_period_with_chat_is_refused_before_telegram(
    tmp_path: Path, args: dict[str, object], refusal: str
) -> None:
    fake = world(person(1, count=1))
    assert await ask(fake, tmp_path, chat="Maria", per_chat=3, **args) == (True, refusal)
    assert fake.calls == []


async def test_chat_without_per_chat_still_ignores_the_period(tmp_path: Path) -> None:
    fake = world(person(1, count=1, hours=40))
    is_error, text = await ask(fake, tmp_path, chat="Maria", since_hours=0, since="yesterday")
    assert not is_error
    assert "unread 1" in text


# --- AC-4 to AC-6: which chats, in which order ------------------------------------------------


def names(text: str) -> list[str]:
    return [line[len("In: ") :].split(" (chat ")[0] for line in in_lines(text)]


async def test_order_is_people_bots_then_groups_and_channels_mentions_first(
    tmp_path: Path,
) -> None:
    fake = world(
        chat(-4, ChatKind.CHANNEL, "News Test", count=1, hours=1),
        chat(-3, ChatKind.GROUP, "Book Circle Test", count=1, mentions=1, hours=5),
        chat(2, ChatKind.BOT, "Helper Bot Test", count=1),
        person(1, count=1, hours=9),
    )
    _, text = await ask(fake, tmp_path, per_chat=3)
    assert names(text) == ["Maria Test", "Helper Bot Test", "Book Circle Test", "News Test"]


async def test_inside_a_part_mentions_come_first_then_the_newest(tmp_path: Path) -> None:
    fake = world(
        person(1, "Anna Test", count=1, hours=3),
        person(2, "Boris Test", count=1, hours=1),
        person(3, "Clara Test", count=1, mentions=2, hours=9),
    )
    _, text = await ask(fake, tmp_path, per_chat=1)
    assert names(text) == ["Clara Test", "Boris Test", "Anna Test"]


async def test_a_muted_chat_is_shown_only_with_a_mention(tmp_path: Path) -> None:
    fake = world(
        chat(-1, ChatKind.GROUP, "Quiet Test", count=4, mute=True),
        chat(-2, ChatKind.GROUP, "Calls Me Test", count=4, mentions=1, mute=True),
    )
    _, text = await ask(fake, tmp_path, per_chat=3)
    assert names(text) == ["Calls Me Test"]
    assert text.splitlines()[-1] == (
        "1 muted chats with unread messages were left out; ask to include muted chats."
    )


async def test_include_muted_shows_every_muted_chat(tmp_path: Path) -> None:
    fake = world(chat(-1, ChatKind.GROUP, "Quiet Test", count=4, mute=True))
    _, text = await ask(fake, tmp_path, per_chat=3, include_muted=True)
    assert names(text) == ["Quiet Test"]
    assert "left out" not in text


async def test_an_archived_chat_is_listed_with_the_word(tmp_path: Path) -> None:
    fake = world(person(1, count=1, archived=True), texts={1: [msg(1)]})
    _, text = await ask(fake, tmp_path, per_chat=3)
    assert in_lines(text) == ["In: Maria Test (chat 1), person, unread 1, mentions 0, archived"]


# --- AC-9, AC-10, AC-21 and the other inputs --------------------------------------------------


async def test_the_period_shows_only_newer_messages(tmp_path: Path) -> None:
    items = [msg(3, hours=1), msg(2, hours=40)]
    old = person(2, "Boris Test", count=1, hours=50)
    fake = world(person(1, count=2, mark=1), old, texts={1: items})
    _, text = await ask(fake, tmp_path, per_chat=5, since_hours=24)
    assert names(text) == ["Maria Test"]
    assert shown_numbers(text) == [3]
    assert "before_message 3 shows" in text
    assert [r[0] for r in reads(fake)] == [1]


async def test_a_listed_chat_with_only_older_messages_says_so(tmp_path: Path) -> None:
    fake = world(person(1, count=2, hours=1), texts={1: [msg(2, hours=40), msg(1, hours=41)]})
    _, text = await ask(fake, tmp_path, per_chat=5, since_hours=24)
    assert text.endswith("mentions 0\nNo unread messages to show in this period.")


async def test_a_forum_group_has_its_line_and_reads_no_messages(tmp_path: Path) -> None:
    forum = chat(-7, ChatKind.SUPERGROUP, "Garden Club Test", count=203, forum=True)
    fake = world(forum, texts={-7: [msg(1, text="roses")]})
    _, text = await ask(fake, tmp_path, per_chat=3)
    assert text.endswith(
        "unread 203 (Telegram's counter for the whole group; topic counts not available), "
        "mentions 0\nThis is a forum group, so its messages are not shown here; "
        "list_topics with unread_only shows the unread topics."
    )
    called = {name for name, _ in fake.calls}
    assert called.isdisjoint({"read_messages", "topic_titles"})


async def test_nothing_unread_is_the_overview_text_without_a_header(tmp_path: Path) -> None:
    assert await ask(world(person(1)), tmp_path, per_chat=3) == (False, errors.NO_UNREAD)


async def test_only_muted_unread_is_the_overview_text_with_the_muted_line(
    tmp_path: Path,
) -> None:
    fake = world(chat(-1, ChatKind.GROUP, "Quiet Test", count=4, mute=True))
    answer = await ask(fake, tmp_path, per_chat=3)
    assert answer == (False, f"{errors.NO_UNREAD}\n{errors.muted_left_out(1)}")


async def test_chat_type_and_folder_limit_the_chats(tmp_path: Path) -> None:
    fake = world(person(1, count=1), person(2, "Boris Test", count=1))
    fake.folders = [FolderRule("Family", frozenset({2}))]
    _, text = await ask(fake, tmp_path, per_chat=1, folder="family")
    assert names(text) == ["Boris Test"]
    nothing = await ask(fake, tmp_path, per_chat=1, chat_type="channels")
    assert nothing == (False, errors.NO_UNREAD_WITH_LIMITS)


@pytest.mark.parametrize(
    ("args", "refusal"),
    [
        ({"limit": 0}, errors.ASK_FOR_ONE_CHAT),
        ({"chat_type": "robots"}, errors.BAD_CHAT_TYPE),
        ({"since_hours": 0}, errors.BAD_HOURS),
    ],
)
async def test_the_overview_inputs_are_checked_before_telegram(
    tmp_path: Path, args: dict[str, object], refusal: str
) -> None:
    fake = world(person(1, count=1))
    assert await ask(fake, tmp_path, per_chat=3, **args) == (True, refusal)
    assert fake.calls == []
