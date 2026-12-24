"""Service of `folder_digest` (spec 034, tech spec 2.1–2.3, 4.1): the argument checks before
any connection, the chat-number order that cannot move when messages arrive, the silent-chat
shortcut, the read cap and the budget, the `after_chat` continuation and the wait answers.

Synthetic names only. Fixed now: 24 December 2026, 12:00.
"""

import datetime
from collections.abc import Callable
from pathlib import Path

import pytest
from fakes import FakeTelegram, FakeTopic

from tg_reader import digest, errors, secrets_store
from tg_reader.access import FolderRule
from tg_reader.errors import FloodWait, InvalidInput, LongWait, TgError
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import (
    ChatInfo,
    ChatKind,
    MessageInfo,
    UnreadState,
)
from tg_reader.waits import FloodWaiter

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")
NOW = datetime.datetime(2026, 12, 24, 12, 0, tzinfo=datetime.UTC)
FAMILY = FolderRule("Family", groups=True)


def at(hours: float) -> datetime.datetime:
    return NOW - datetime.timedelta(hours=hours)


def chat(
    chat_id: int,
    kind: ChatKind,
    name: str,
    *,
    hours: float = 1,
    mute: bool | None = None,
    archived: bool = False,
    contact: bool | None = None,
    forum: bool = False,
) -> ChatInfo:
    """A folder member: its last message `hours` before now (None would drop it from folders)."""
    state = UnreadState(0, 0, False, at(hours), mute)
    return ChatInfo(chat_id, kind, name, None, archived, contact=contact, unread=state, forum=forum)


def msg(chat_id: int, n: int, hours: float, text: str = "hello") -> MessageInfo:
    return MessageInfo(n, at(hours), "Anna Test", None, text, link=f"https://t.me/c/{chat_id}/{n}")


def messages(chat_id: int, count: int, hours: float = 1) -> list[MessageInfo]:
    """`count` messages `hours` apart, newest first as `FakeTelegram` stores them; the
    newest has the highest number."""
    return [msg(chat_id, n, hours + (count - n), f"text {n}") for n in range(count, 0, -1)]


def scene(
    *chats: ChatInfo,
    folders: list[FolderRule] | None = None,
    texts: dict[int, list[MessageInfo]] | None = None,
) -> FakeTelegram:
    secrets_store.save(CREDS)
    fake = FakeTelegram()
    fake.dialogs = list(chats)
    fake.folders = folders if folders is not None else [FAMILY]
    for chat_id, items in (texts or {}).items():
        fake.messages[chat_id] = list(items)
    return fake


async def no_sleep(_: float) -> None:
    return None


async def run(
    fake: FakeTelegram,
    folder: str = "Family",
    *,
    since_hours: int | None = None,
    since: str | None = None,
    per_chat: int | float = 5,
    after_chat: int | None = None,
    path: Path | None = None,
    now: datetime.datetime = NOW,
    clock: Callable[[], float] | None = None,
) -> digest.DigestResult:
    return await digest.folder_digest(
        folder,
        since_hours,
        since,
        per_chat,
        after_chat,
        lambda _c: fake,
        FloodWaiter(no_sleep),
        path,
        now=now,
        clock=clock or (lambda: 0.0),
    )


def reads(fake: FakeTelegram, chat_id: int) -> list[tuple[object, ...]]:
    return [args for name, args in fake.calls if name == "read_messages" and args[0] == chat_id]


# --- arguments, before any connection ---------------------------------------------------------


def test_per_chat_below_one_is_refused() -> None:
    with pytest.raises(InvalidInput) as caught:
        digest.validate_digest(0)
    assert caught.value.text == digest.ASK_PER_CHAT


@pytest.mark.parametrize("value", [11, 2.5, True])
def test_per_chat_above_ten_or_not_whole_is_refused(value: int | float) -> None:
    with pytest.raises(InvalidInput) as caught:
        digest.validate_digest(value)
    assert caught.value.text == digest.ASK_PER_CHAT


@pytest.mark.parametrize("hours", [0, 8761])
def test_since_hours_out_of_range_is_refused(hours: int) -> None:
    with pytest.raises(InvalidInput) as caught:
        digest.validate_digest(5, since_hours=hours)
    assert caught.value.text == errors.BAD_HOURS


def test_both_period_inputs_are_refused() -> None:
    with pytest.raises(InvalidInput) as caught:
        digest.validate_digest(5, since_hours=24, since="2026-12-23")
    assert caught.value.text == errors.BOTH_PERIOD_ARGUMENTS


def test_bad_since_is_refused() -> None:
    with pytest.raises(InvalidInput) as caught:
        digest.validate_digest(5, since="not a date")
    assert caught.value.text == errors.bad_since("not a date")


def test_bad_hours_beat_a_bad_per_chat() -> None:
    # Functional 2.1: since_hours 0 and per_chat 0 answer the hours text.
    with pytest.raises(InvalidInput) as caught:
        digest.validate_digest(0, since_hours=0)
    assert caught.value.text == errors.BAD_HOURS


def test_the_period_defaults_to_24_hours() -> None:
    query = digest.validate_digest(5, now=NOW)
    assert query.start == NOW - datetime.timedelta(hours=24)
    assert query.per_chat == 5


def test_since_is_read_as_iso_8601() -> None:
    query = digest.validate_digest(3, since="2026-12-23T12:00:00+01:00", now=NOW)
    assert query.start == datetime.datetime(2026, 12, 23, 11, 0, tzinfo=datetime.UTC)
    assert query.per_chat == 3


async def test_refused_inputs_make_no_request() -> None:
    fake = scene(chat(1, ChatKind.PERSON, "Anna Test"))
    with pytest.raises(InvalidInput):
        await run(fake, per_chat=0)
    assert fake.calls == []


# --- members, order and the silent shortcut ----------------------------------------------------


ANNA = chat(42, ChatKind.PERSON, "Anna Test", contact=True)
BORIS = chat(43, ChatKind.PERSON, "Boris Test", contact=False)
FAMILY_GROUP = chat(-1003, ChatKind.GROUP, "Family Group", mute=True)
TRIP = chat(-1004, ChatKind.GROUP, "Trip Group Test", archived=True)
CHANNEL = chat(-1005, ChatKind.CHANNEL, "@test_channel")
BOT = chat(44, ChatKind.BOT, "Helper Bot Test")


async def test_entries_come_in_chat_number_order_not_activity_order() -> None:
    # TRIP has the newest message and ANNA the oldest, but chat numbers decide the order.
    fake = scene(
        ANNA,
        BORIS,
        FAMILY_GROUP,
        TRIP,
        folders=[FolderRule("Family", frozenset({c.chat_id for c in (ANNA, BORIS, TRIP)}))],
        texts={
            ANNA.chat_id: messages(ANNA.chat_id, 2, hours=20),
            BORIS.chat_id: messages(BORIS.chat_id, 1, hours=2),
            TRIP.chat_id: messages(TRIP.chat_id, 1, hours=0.5),
        },
    )
    result = await run(fake)
    assert [e.chat.chat_id for e in result.entries] == [-1004, 42, 43]
    assert all(len(e.messages) == (2 if e.chat.chat_id == 42 else 1) for e in result.entries)


async def test_a_chat_without_messages_in_the_period_costs_no_request() -> None:
    # The group's last message is 30 hours old: outside the 24-hour period.
    old_group = chat(-1003, ChatKind.GROUP, "Family Group", hours=30, mute=True)
    fake = scene(
        ANNA,
        old_group,
        folders=[FolderRule("Family", frozenset({ANNA.chat_id, old_group.chat_id}))],
        texts={ANNA.chat_id: messages(ANNA.chat_id, 1), old_group.chat_id: []},
    )
    result = await run(fake)
    by_id = {e.chat.chat_id: e for e in result.entries}
    assert by_id[-1003].messages == ()
    assert by_id[42].messages != ()
    assert reads(fake, -1003) == []
    assert len(reads(fake, 42)) == 1


async def test_per_chat_limits_the_messages_and_more_marks_the_rest() -> None:
    fake = scene(
        ANNA,
        folders=[FolderRule("Family", frozenset({ANNA.chat_id}))],
        texts={ANNA.chat_id: messages(ANNA.chat_id, 7)},
    )
    result = await run(fake, per_chat=3)
    (entry,) = result.entries
    assert len(entry.messages) == 3
    assert entry.messages[0].id == 7  # newest first
    assert entry.more is True
    # The read asked for 3 messages inside the period (limit, before=None, since=start).
    (_, limit, before, since), *_ = reads(fake, ANNA.chat_id)
    assert (limit, before, since) == (3, None, NOW - datetime.timedelta(hours=24))


async def test_a_chat_with_no_more_messages_in_the_period_has_more_false() -> None:
    fake = scene(
        ANNA,
        folders=[FolderRule("Family", frozenset({ANNA.chat_id}))],
        texts={ANNA.chat_id: messages(ANNA.chat_id, 2)},
    )
    result = await run(fake)
    assert result.entries[0].more is False


async def test_the_folder_member_rule_is_the_one_of_folder_chats() -> None:
    # Groups by type minus muted: the muted group stays out, the plain one is a member.
    muted = chat(-1007, ChatKind.GROUP, "Muted Group", mute=True)
    plain = chat(-1008, ChatKind.GROUP, "Plain Group")
    rule = FolderRule("Family", groups=True, exclude_muted=True)
    fake = scene(muted, plain, folders=[rule])
    result = await run(fake)
    assert [e.chat.chat_id for e in result.entries] == [-1008]


async def test_a_chat_without_a_last_message_is_not_a_member() -> None:
    silent = ChatInfo(45, ChatKind.PERSON, "Silent Test", None, False, unread=None)
    fake = scene(ANNA, silent, folders=[FolderRule("Family", frozenset({45, 42}))])
    result = await run(fake)
    assert [e.chat.chat_id for e in result.entries] == [42]


# --- after_chat -------------------------------------------------------------------------------


async def test_after_chat_covers_only_greater_chat_numbers() -> None:
    chats = [chat(10 + i, ChatKind.PERSON, f"Person {i} Test") for i in range(5)]
    fake = scene(
        *chats,
        folders=[FolderRule("Family", frozenset(c.chat_id for c in chats))],
        texts={c.chat_id: messages(c.chat_id, 1) for c in chats},
    )
    result = await run(fake, after_chat=12)
    assert [e.chat.chat_id for e in result.entries] == [13, 14]


async def test_after_chat_that_is_not_a_member_is_refused() -> None:
    fake = scene(ANNA, folders=[FolderRule("Family", frozenset({ANNA.chat_id}))])
    with pytest.raises(InvalidInput) as caught:
        await run(fake, after_chat=99)
    assert caught.value.text == "Chat not in this folder: 99."


async def test_after_chat_of_an_excluded_chat_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "excluded-chats.txt"
    path.write_text(f"{BORIS.chat_id}\n", encoding="utf-8")
    fake = scene(
        ANNA,
        BORIS,
        folders=[FolderRule("Family", frozenset({ANNA.chat_id, BORIS.chat_id}))],
    )
    with pytest.raises(InvalidInput) as caught:
        await run(fake, after_chat=BORIS.chat_id, path=path)
    assert caught.value.text == f"Chat not in this folder: {BORIS.chat_id}."


async def test_a_continuation_loses_no_chat_when_a_message_arrives_between_calls() -> None:
    """The reorder case of functional 2.4: the first call stops after chat 12; chat 14 then
    gets a new message — under the folder's activity order it would jump, but the
    chat-number order does not move, so the second call still covers 13 and 14."""
    chats = [chat(10 + i, ChatKind.PERSON, f"Person {i} Test") for i in range(5)]
    texts = {c.chat_id: messages(c.chat_id, 1, hours=10 - i) for i, c in enumerate(chats)}
    fake = scene(
        *chats,
        folders=[FolderRule("Family", frozenset(c.chat_id for c in chats))],
        texts=texts,
    )
    # A clock that runs out of budget at the third check: two chats covered, three left.
    ticks = iter([0.0] * 3 + [61.0] * 100)
    first = await run(fake, clock=lambda: next(ticks))
    assert [e.chat.chat_id for e in first.entries] == [10, 11]
    assert first.not_covered == 3
    # Between the calls chat 14 gets a new message: the activity order would move it up.
    fake.messages[14] = [msg(14, 99, 0.1, "breaking news"), *fake.messages[14]]
    second = await run(fake, after_chat=11)
    assert [e.chat.chat_id for e in second.entries] == [12, 13, 14]
    covered = {e.chat.chat_id for e in (*first.entries, *second.entries)}
    assert covered == {10, 11, 12, 13, 14}


async def test_the_continuation_keeps_the_period_start() -> None:
    """`since_hours` 24 on the first call; the echoed `since` of the second call starts at
    the same moment, so a message that ages out between the calls is not lost."""
    chats = [chat(10 + i, ChatKind.PERSON, f"Person {i} Test") for i in range(3)]
    fake = scene(
        *chats,
        folders=[FolderRule("Family", frozenset(c.chat_id for c in chats))],
        texts={c.chat_id: messages(c.chat_id, 1) for c in chats},
    )
    ticks = iter([0.0] * 3 + [61.0] * 100)
    first = await run(fake, since_hours=24, clock=lambda: next(ticks))
    assert first.start == NOW - datetime.timedelta(hours=24)
    second = await run(
        fake, after_chat=first.entries[-1].chat.chat_id, since=first.start.isoformat()
    )
    assert second.start == first.start


# --- the read loop: cap, budget, waits, gone chats ----------------------------------------------


async def test_at_most_30_chats_are_read_per_call() -> None:
    chats = [chat(100 + i, ChatKind.PERSON, f"Person {i:02d} Test") for i in range(35)]
    fake = scene(
        *chats,
        folders=[FolderRule("Family", frozenset(c.chat_id for c in chats))],
        texts={c.chat_id: messages(c.chat_id, 1) for c in chats},
    )
    result = await run(fake)
    assert len(result.entries) == 30
    assert result.not_covered == 5
    assert sum(1 for name, _ in fake.calls if name == "read_messages") == 30


async def test_the_budget_stops_the_reads_and_counts_the_rest() -> None:
    chats = [chat(10 + i, ChatKind.PERSON, f"Person {i} Test") for i in range(4)]
    fake = scene(
        *chats,
        folders=[FolderRule("Family", frozenset(c.chat_id for c in chats))],
        texts={c.chat_id: messages(c.chat_id, 1) for c in chats},
    )

    def clock() -> float:
        # Every recorded request costs 30 seconds of the 60-second budget.
        return 30.0 * len(fake.calls)

    result = await run(fake, clock=clock)
    assert [e.chat.chat_id for e in result.entries] == [10, 11]
    assert result.not_covered == 2


async def test_telegram_waits_do_not_count_against_the_budget() -> None:
    chats = [chat(10 + i, ChatKind.PERSON, f"Person {i} Test") for i in range(3)]
    fake = scene(
        *chats,
        folders=[FolderRule("Family", frozenset(c.chat_id for c in chats))],
        texts={c.chat_id: messages(c.chat_id, 1) for c in chats},
    )
    fake.sequences["read_messages"] = [FloodWait(30), None]

    def clock() -> float:
        return 40.0 * sum(1 for name, _ in fake.calls if name == "read_messages")

    result = await run(fake, clock=clock)
    # 40 s of work minus the 30 s waited out leaves 10 s for the first chat and 50 s for the
    # second; without the subtraction the second chat would already be over budget.
    assert [e.chat.chat_id for e in result.entries] == [10, 11]
    assert result.not_covered == 1


async def test_a_long_wait_before_any_read_is_the_usual_error() -> None:
    fake = scene(
        ANNA,
        folders=[FolderRule("Family", frozenset({ANNA.chat_id}))],
        texts={ANNA.chat_id: messages(ANNA.chat_id, 1)},
    )
    fake.sequences["read_messages"] = [FloodWait(120)]
    with pytest.raises(LongWait) as caught:
        await run(fake)
    assert caught.value.time_text == "2 minutes"


async def test_a_long_wait_after_a_read_gives_the_partial_answer() -> None:
    chats = [chat(10 + i, ChatKind.PERSON, f"Person {i} Test") for i in range(3)]
    fake = scene(
        *chats,
        folders=[FolderRule("Family", frozenset(c.chat_id for c in chats))],
        texts={c.chat_id: messages(c.chat_id, 1) for c in chats},
    )
    fake.sequences["read_messages"] = [None, FloodWait(120)]
    result = await run(fake)
    assert [e.chat.chat_id for e in result.entries] == [10]
    assert result.not_covered == 2
    assert result.wait_stop == "2 minutes"


async def test_a_chat_gone_between_the_pass_and_the_read_is_not_covered() -> None:
    chats = [chat(10 + i, ChatKind.PERSON, f"Person {i} Test") for i in range(3)]
    fake = scene(
        *chats,
        folders=[FolderRule("Family", frozenset(c.chat_id for c in chats))],
        texts={c.chat_id: messages(c.chat_id, 1) for c in chats},
    )
    fake.sequences["read_messages"] = [None, TgError("ChatNotFound"), None]
    result = await run(fake)
    assert [e.chat.chat_id for e in result.entries] == [10, 12]
    assert result.gone == 1
    assert result.not_covered == 0


@pytest.mark.parametrize(
    "error_name",
    ["ChannelPrivate", "ChannelInvalid", "ChatForbidden", "PeerIdInvalid"],
)
async def test_a_chat_telegram_refuses_is_skipped_like_a_gone_one(error_name: str) -> None:
    """A chat the owner was removed from comes back as a per-chat refusal (spec 034 review):
    it must not end the whole digest — the next chats still get their entries."""
    chats = [chat(10 + i, ChatKind.PERSON, f"Person {i} Test") for i in range(3)]
    fake = scene(
        *chats,
        folders=[FolderRule("Family", frozenset(c.chat_id for c in chats))],
        texts={c.chat_id: messages(c.chat_id, 1) for c in chats},
    )
    fake.sequences["read_messages"] = [None, TgError(error_name), None]
    result = await run(fake)
    assert [e.chat.chat_id for e in result.entries] == [10, 12]
    assert result.gone == 1


async def test_another_telegram_error_still_ends_the_digest() -> None:
    chats = [chat(10 + i, ChatKind.PERSON, f"Person {i} Test") for i in range(3)]
    fake = scene(
        *chats,
        folders=[FolderRule("Family", frozenset(c.chat_id for c in chats))],
        texts={c.chat_id: messages(c.chat_id, 1) for c in chats},
    )
    fake.sequences["read_messages"] = [None, TgError("SomeOtherError"), None]
    with pytest.raises(TgError):
        await run(fake)


# --- access ------------------------------------------------------------------------------------


async def test_an_excluded_chat_gets_no_entry_and_no_request(tmp_path: Path) -> None:
    path = tmp_path / "excluded-chats.txt"
    path.write_text(f"{BORIS.chat_id}\n", encoding="utf-8")
    # Boris is silent (last message 30 h ago): without the access filter his name would
    # still reach the answer through the silent-chat shortcut.
    silent_boris = chat(43, ChatKind.PERSON, "Boris Test", contact=False, hours=30)
    fake = scene(
        ANNA,
        silent_boris,
        folders=[FolderRule("Family", frozenset({ANNA.chat_id, silent_boris.chat_id}))],
        texts={ANNA.chat_id: messages(ANNA.chat_id, 1)},
    )
    result = await run(fake, path=path)
    assert [e.chat.chat_id for e in result.entries] == [42]
    assert result.not_covered == 0
    assert reads(fake, silent_boris.chat_id) == []


async def test_a_folder_on_the_exclusion_list_is_not_found(tmp_path: Path) -> None:
    path = tmp_path / "excluded-chats.txt"
    path.write_text("folder: Family\n", encoding="utf-8")
    fake = scene(ANNA, folders=[FolderRule("Family", frozenset({ANNA.chat_id}))])
    with pytest.raises(InvalidInput) as caught:
        await run(fake, path=path)
    assert caught.value.text == "Folder not found: Family."


async def test_an_excluded_topic_of_a_forum_is_not_shown(tmp_path: Path) -> None:
    forum = chat(-1006, ChatKind.SUPERGROUP, "Work Forum", forum=True)
    path = tmp_path / "excluded-chats.txt"
    path.write_text(f"topic: {forum.chat_id} 2 Secret\n", encoding="utf-8")
    kept = MessageInfo(5, at(1), "Boris Test", None, "general talk", topic_id=1)
    secret = MessageInfo(6, at(2), "Anna Test", None, "secret topic words", topic_id=2)
    fake = scene(
        forum,
        folders=[FolderRule("Family", frozenset({forum.chat_id}))],
        texts={forum.chat_id: [secret, kept]},
    )
    fake.topics[forum.chat_id] = {1: FakeTopic("General"), 2: FakeTopic("Secret")}
    result = await run(fake, path=path)
    (entry,) = result.entries
    assert [m.id for m in entry.messages] == [5]
    assert "secret topic words" not in "\n".join(m.text for m in entry.messages)
    # The kept message of topic 1 carries its topic label (spec 018 line of the block).
    (shown,) = entry.messages
    assert shown.topic is not None and shown.topic.name == "General"


async def test_a_forum_read_stopped_at_the_scan_cap_keeps_scanned_to(tmp_path: Path) -> None:
    """Review fix: a forum group whose allowed messages are all beyond the 3,000-message
    scan cap returns no message but `more` and `scanned_to`; the entry keeps `scanned_to`
    so the answer can say "More messages exist" instead of a false "No messages"."""
    forum = chat(-1006, ChatKind.SUPERGROUP, "Work Forum", forum=True)
    path = tmp_path / "excluded-chats.txt"
    path.write_text(f"topic: {forum.chat_id} 2 Secret\n", encoding="utf-8")
    secret = [
        MessageInfo(n, at(1), "Anna Test", None, "secret topic words", topic_id=2)
        for n in range(3001, 0, -1)
    ]
    fake = scene(
        forum,
        folders=[FolderRule("Family", frozenset({forum.chat_id}))],
        texts={forum.chat_id: secret},
    )
    fake.topics[forum.chat_id] = {1: FakeTopic("General"), 2: FakeTopic("Secret")}
    result = await run(fake, path=path)
    (entry,) = result.entries
    assert entry.messages == ()
    assert entry.more is True
    assert entry.scanned_to == 2  # the 3,000th message looked at (ids 3001 down to 2)


async def test_after_chat_of_the_last_member_marks_no_more() -> None:
    fake = scene(
        ANNA,
        folders=[FolderRule("Family", frozenset({ANNA.chat_id}))],
        texts={ANNA.chat_id: messages(ANNA.chat_id, 1)},
    )
    result = await run(fake, after_chat=ANNA.chat_id)
    assert result.no_more is True
    assert result.entries == ()


async def test_a_folder_with_no_chat_to_see_is_empty_not_finished() -> None:
    fake = scene(ANNA, folders=[FolderRule("Family", frozenset({999}))])
    result = await run(fake)
    assert result.no_more is False
    assert digest.folder_digest_answer(result).text == "No chats in this folder."


async def test_folder_name_ignores_case_and_end_spaces() -> None:
    fake = scene(
        ANNA,
        folders=[FolderRule("Family", frozenset({ANNA.chat_id}))],
        texts={ANNA.chat_id: messages(ANNA.chat_id, 1)},
    )
    result = await run(fake, "  fAMILY ")
    assert [e.chat.chat_id for e in result.entries] == [42]
