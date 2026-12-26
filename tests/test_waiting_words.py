"""Acceptance tests of spec 058 for `waiting_chats` with `per_chat` and `chats`: the words of
the waiting messages, on the real server over the simulated Telegram.

@spec: 058-waiting-with-words
"""

import itertools
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from catchup_world import HEADER, ago, reads, serve, shown_numbers, world
from default_access_world import call, lists
from fakes import FakeTelegram, unread_chat
from telethon.tl import types
from telethon.tl.custom.message import Message
from test_read_messages import utc_zone  # noqa: F401 - autouse fixture

from tg_reader import catchup, errors, waiting_words
from tg_reader.errors import FloodWait, LongWait, TgError
from tg_reader.formatting import MAX_ANSWER
from tg_reader.server import build_server
from tg_reader.telegram import reader
from tg_reader.telegram.models import (
    CallInfo,
    CallResult,
    ChatInfo,
    ChatKind,
    MessageInfo,
    NotifyDefaults,
    ReactionCountFacts,
    SharedContact,
)

ANNA, BORIS, CLARA = 1001, 1002, 1003
OWNER = ChatInfo(7, ChatKind.PERSON, "", None, False)
EARLIER = (
    "Earlier waiting messages are not shown; read_messages of this chat with "
    "before_message {} shows them."
)
YOU_WROTE_SINCE = "You have written since the chat list was read."
THEY_WROTE_SINCE = "They have written since the chat list was read."
LAST_DELETED = "The last message was deleted since the chat list was read."


def for_you(chat_id: int, name: str = "Anna Test", hours: float = 2, **kw: object) -> ChatInfo:
    """A chat that waits for the owner: the other person wrote last."""
    kw.setdefault("last_out", False)
    return unread_chat(chat_id, ChatKind.PERSON, name, last=ago(hours), **kw)  # type: ignore[arg-type]


def for_them(chat_id: int, name: str = "Clara Test", hours: float = 50) -> ChatInfo:
    """A chat where the owner wrote last, and the message is read."""
    return unread_chat(
        chat_id,
        ChatKind.PERSON,
        name,
        last=ago(hours),
        last_out=True,
        last_id=97,
        outbox_read_max=97,
    )


def theirs(chat_id: int, n: int, text: str = "", hours: float = 2, **kw: object) -> MessageInfo:
    source = ChatInfo(chat_id, ChatKind.PERSON, "", None, False)
    return MessageInfo(
        n,
        ago(hours),
        "Other Test",
        None,
        text or f"text {n}",
        sender_source=source,
        **kw,  # type: ignore[arg-type]
    )


def mine(n: int, text: str = "", hours: float = 3, **kw: object) -> MessageInfo:
    kw.setdefault("sender_source", OWNER)
    kw.setdefault("out", True)
    return MessageInfo(n, ago(hours), "Owner Test", None, text or f"text {n}", **kw)  # type: ignore[arg-type]


def stamp(message: MessageInfo) -> str:
    return f"{message.date.astimezone():%Y-%m-%d %H:%M}"


async def ask(
    fake: FakeTelegram,
    tmp_path: Path,
    *,
    excluded: str | None = None,
    opened: str | None = None,
    clock: Callable[[], float] | None = None,
    **args: object,
) -> tuple[bool, str]:
    path = lists(tmp_path, excluded=excluded, opened=opened)
    return await call(serve(fake, path, clock), "waiting_chats", **args)


def anna() -> FakeTelegram:
    """Anna wrote 811 and 812 after the owner's 810."""
    texts = [theirs(ANNA, 812), theirs(ANNA, 811), mine(810), theirs(ANNA, 809)]
    return world(for_you(ANNA), texts={ANNA: texts})


# --- AC-2: a wrong input is refused before anything is sent -------------------------------------


@pytest.mark.parametrize("per_chat", [11, -1, 2.5])
async def test_a_wrong_per_chat_is_refused(tmp_path: Path, per_chat: float) -> None:
    fake = anna()
    is_error, text = await ask(fake, tmp_path, per_chat=per_chat)
    assert (is_error, text) == (True, "Ask for between 0 and 10 messages per chat.")
    assert fake.calls == []


@pytest.mark.parametrize(
    "args",
    [{"per_chat": True}, {"per_chat": False}, {"per_chat": 1, "chats": [True]}],
)
async def test_true_is_not_a_number(tmp_path: Path, args: dict[str, object]) -> None:
    fake = anna()
    with pytest.raises(Exception, match="Give a number here, not true or false"):
        await ask(fake, tmp_path, **args)
    assert fake.calls == []


@pytest.mark.parametrize("args", [{}, {"per_chat": 0}])
async def test_chats_need_per_chat(tmp_path: Path, args: dict[str, object]) -> None:
    fake = anna()
    is_error, text = await ask(fake, tmp_path, chats=[ANNA], **args)
    assert (is_error, text) == (True, "Give chats only with per_chat above 0.")
    assert fake.calls == []


@pytest.mark.parametrize("count", [0, 101])
async def test_too_few_or_too_many_numbers_are_refused(tmp_path: Path, count: int) -> None:
    fake = anna()
    is_error, text = await ask(fake, tmp_path, per_chat=1, chats=list(range(1, count + 1)))
    assert (is_error, text) == (True, "Ask for between 1 and 100 chat numbers.")
    assert fake.calls == []


@pytest.mark.parametrize("args", [{"limit": 51}, {"since_hours": 1, "since": "2026-06-01"}])
async def test_the_old_inputs_are_still_checked(tmp_path: Path, args: dict[str, object]) -> None:
    fake = anna()
    assert (await ask(fake, tmp_path, per_chat=1, **args))[0]
    assert fake.calls == []


# --- AC-3 to AC-6: which messages ---------------------------------------------------------------


async def test_the_whole_answer_word_for_word(tmp_path: Path) -> None:
    fake = anna()
    fake.dialogs.append(for_them(CLARA))
    fake.messages[CLARA] = [mine(97, hours=50), theirs(CLARA, 96, hours=51)]
    newest, older, before = fake.messages[ANNA][:3]
    question, answer = fake.messages[CLARA]
    _, text = await ask(fake, tmp_path, per_chat=3)
    assert text == (
        f"{HEADER}\n"
        "Waiting for you:\n"
        f"1001  Anna Test  last {stamp(newest)}  waiting 2 hours\n"
        f"#812  {stamp(newest)}  Other Test\n  text 812\nno link\n"
        f"#811  {stamp(older)}  Other Test\n  text 811\nno link\n"
        f"Before that, you wrote (#810, {stamp(before)}): text 810\n"
        "\n"
        "Waiting for them:\n"
        f"1003  Clara Test  sent {stamp(question)}  waiting 2 days  read\n"
        f"#97  {stamp(question)}  Owner Test\n  text 97\nno link\n"
        f"Before that, they wrote (#96, {stamp(answer)}): text 96"
    )
    assert reads(fake) == [(ANNA, 4, None, None), (CLARA, 4, None, None)]


async def test_more_waiting_messages_than_asked_for(tmp_path: Path) -> None:
    fake = anna()
    _, text = await ask(fake, tmp_path, per_chat=1)
    assert shown_numbers(text) == [812]
    assert EARLIER.format(812) in text
    assert "810" not in text
    assert "Before that" not in text
    assert reads(fake) == [(ANNA, 2, None, None)]


async def test_two_own_messages_after_theirs(tmp_path: Path) -> None:
    texts = [mine(98), mine(97), theirs(CLARA, 96)]
    fake = world(for_them(CLARA), texts={CLARA: texts})
    _, text = await ask(fake, tmp_path, per_chat=3)
    assert "Waiting for you:\nNone.\n\nWaiting for them:\n1003  " in text
    assert shown_numbers(text) == [98, 97]
    assert text.endswith(f"Before that, they wrote (#96, {stamp(texts[2])}): text 96")


async def test_exactly_per_chat_messages_and_then_the_other_side(tmp_path: Path) -> None:
    _, text = await ask(anna(), tmp_path, per_chat=2)
    assert shown_numbers(text) == [812, 811]
    assert "Before that, you wrote (#810, " in text
    assert "Earlier" not in text


@pytest.mark.parametrize("per_chat", [2, 3])
async def test_a_chat_with_only_their_messages(tmp_path: Path, per_chat: int) -> None:
    fake = world(for_you(ANNA), texts={ANNA: [theirs(ANNA, 2), theirs(ANNA, 1)]})
    _, text = await ask(fake, tmp_path, per_chat=per_chat)
    assert shown_numbers(text) == [2, 1]
    assert "Before that" not in text
    assert "Earlier" not in text


async def test_a_message_with_no_known_sender_is_the_owners(tmp_path: Path) -> None:
    """The message's own outgoing mark decides the side, not the sender."""
    texts = [theirs(ANNA, 3), mine(2, sender_source=None), theirs(ANNA, 1)]
    _, text = await ask(world(for_you(ANNA), texts={ANNA: texts}), tmp_path, per_chat=3)
    assert shown_numbers(text) == [3]
    assert "Before that, you wrote (#2, " in text


@pytest.mark.parametrize("loaded", [False, True])
@pytest.mark.parametrize("owner_named", [False, True])
def test_the_side_of_real_telethon_messages(owner_named: bool, loaded: bool) -> None:
    """Telegram leaves the sender out of private messages, and Telethon may not have loaded it."""
    client = MagicMock(_self_id=7)
    client._mb_entity_cache.get.return_value = None
    known = (7, ANNA) if loaded else ()
    people = {n: types.User(id=n, first_name="Test", access_hash=1) for n in known}
    now = ago(1)

    def info(out: bool, sender: types.PeerUser | None) -> MessageInfo:
        raw = Message(1, types.PeerUser(ANNA), now, message="x", out=out, from_id=sender)
        raw._finish_init(client, people, None)
        return reader._message_info(raw, for_you(ANNA))

    assert not info(False, None).out
    own = types.PeerUser(7) if owner_named else None
    assert info(True, own).out


async def test_a_message_of_theirs_with_no_loaded_sender_is_theirs(tmp_path: Path) -> None:
    texts = [replace(theirs(ANNA, 3), sender_source=None), mine(2)]
    _, text = await ask(world(for_you(ANNA), texts={ANNA: texts}), tmp_path, per_chat=3)
    assert shown_numbers(text) == [3]
    assert YOU_WROTE_SINCE not in text


async def test_a_forward_belongs_to_the_side_that_sent_it(tmp_path: Path) -> None:
    source = ChatInfo(ANNA, ChatKind.PERSON, "", None, False)
    forwarded = mine(2, forward="forwarded from Anna Test", forward_source=source)
    fake = world(for_you(ANNA), texts={ANNA: [theirs(ANNA, 3), forwarded]})
    _, text = await ask(fake, tmp_path, per_chat=3)
    assert f"Before that, you wrote (#2, {stamp(forwarded)}, forwarded from Anna Test): " in text


async def test_a_period_chooses_chats_and_does_not_cut_messages(tmp_path: Path) -> None:
    texts = [theirs(ANNA, 3, hours=2), theirs(ANNA, 2, hours=40), mine(1, hours=41)]
    fake = world(for_you(ANNA), for_you(BORIS, hours=30), texts={ANNA: texts})
    _, text = await ask(fake, tmp_path, per_chat=5, since_hours=24)
    assert shown_numbers(text) == [3, 2]
    assert reads(fake) == [(ANNA, 6, None, None)]


async def test_an_empty_chat_says_so(tmp_path: Path) -> None:
    _, text = await ask(world(for_you(ANNA)), tmp_path, per_chat=1)
    you = text.split("\n\nWaiting for them:")[0].splitlines()
    assert you[2].startswith("1001  Anna Test")
    assert you[3:] == ["No messages."]


@pytest.mark.parametrize("args", [{}, {"since_hours": 1}])
async def test_nobody_waits(tmp_path: Path, args: dict[str, object]) -> None:
    fake = world(for_you(ANNA)) if args else world()
    _, text = await ask(fake, tmp_path, per_chat=1, **args)
    assert text == (errors.NO_WAITING_WITH_LIMITS if args else errors.NO_WAITING)


async def test_chats_beyond_the_limit_are_counted_in_their_part(tmp_path: Path) -> None:
    fake = world(*(for_you(n, hours=n) for n in range(1, 5)), for_them(50), for_them(51))
    _, text = await ask(fake, tmp_path, per_chat=1, limit=1)
    you, them = text.split("Waiting for them:")
    assert you.rstrip().endswith("\n3 more chats.")
    assert them.endswith("\n1 more chat.")
    assert "Ask again" not in text


# --- AC-7, AC-8: reactions and cuts -------------------------------------------------------------


async def test_the_owners_reaction_on_their_message_is_named(tmp_path: Path) -> None:
    heart = (ReactionCountFacts("e:❤", 1, chosen=True),)
    fake = world(for_you(BORIS), texts={BORIS: [theirs(BORIS, 2, reactions=heart), mine(1)]})
    _, text = await ask(fake, tmp_path, per_chat=3)
    lines = text.splitlines()
    at = lines.index("You reacted to this message.")
    assert lines[at - 1] == "no link"
    assert lines[at + 1].startswith("Before that, you wrote (#1, ")


async def test_their_reaction_on_the_owners_message_is_the_usual_line(tmp_path: Path) -> None:
    thumb = (ReactionCountFacts("e:👍", 1),)
    fake = world(for_them(CLARA), texts={CLARA: [mine(2, reactions=thumb), theirs(CLARA, 1)]})
    _, text = await ask(fake, tmp_path, per_chat=3)
    assert "👍 1" in text
    assert "You reacted" not in text


async def test_an_own_reaction_on_an_own_message_is_not_named(tmp_path: Path) -> None:
    own = (ReactionCountFacts("e:👍", 1, chosen=True),)
    fake = world(for_them(CLARA), texts={CLARA: [mine(2, reactions=own)]})
    assert "You reacted" not in (await ask(fake, tmp_path, per_chat=3))[1]


async def test_long_texts_are_cut(tmp_path: Path) -> None:
    texts = [theirs(ANNA, 3, "a" * 501), theirs(ANNA, 2, "b" * 500), mine(1, "c" * 201)]
    _, text = await ask(world(for_you(ANNA), texts={ANNA: texts}), tmp_path, per_chat=3)
    assert "\n  " + "a" * 500 + "… [shortened]\n" in text
    assert "\n  " + "b" * 500 + "\n" in text
    assert "): " + "c" * 200 + "… [shortened]\n" in text


async def test_the_message_before_is_one_line_with_its_label(tmp_path: Path) -> None:
    before = mine(1, "first\n\nsecond\tthird", media_label="[photo]")
    fake = world(for_you(ANNA), texts={ANNA: [theirs(ANNA, 2), before]})
    _, text = await ask(fake, tmp_path, per_chat=1)
    assert "): [photo] first second third\n\nWaiting for them:" in text


async def test_the_message_before_without_a_text_shows_its_label(tmp_path: Path) -> None:
    before = replace(mine(1, media_label="[voice message, 0:05]"), text="")
    fake = world(for_you(ANNA), texts={ANNA: [theirs(ANNA, 2), before]})
    _, text = await ask(fake, tmp_path, per_chat=1)
    assert "): [voice message, 0:05]\n" in text


# --- AC-11: the chat list is older than the messages ----------------------------------------------


async def test_the_owner_answered_after_the_list_was_read(tmp_path: Path) -> None:
    fake = anna()
    fake.messages[ANNA].insert(0, mine(813, "I will be there"))
    _, text = await ask(fake, tmp_path, per_chat=3)
    you = text.split("\n\nWaiting for them:")[0].splitlines()
    assert you[2].startswith("1001  Anna Test")
    assert you[3:] == [YOU_WROTE_SINCE]
    assert "I will be there" not in text


async def test_they_answered_after_the_list_was_read(tmp_path: Path) -> None:
    fake = world(for_them(CLARA), texts={CLARA: [theirs(CLARA, 98), mine(97)]})
    _, text = await ask(fake, tmp_path, per_chat=3)
    assert text.splitlines()[-1] == THEY_WROTE_SINCE
    assert shown_numbers(text) == []


async def test_a_deleted_last_message_is_not_called_a_new_one(tmp_path: Path) -> None:
    """The message before the deleted one is from the other side: nobody wrote since."""
    fake = world(
        for_you(ANNA, last_id=812),
        for_them(CLARA),
        texts={ANNA: [mine(811)], CLARA: [theirs(CLARA, 96)]},
    )
    _, text = await ask(fake, tmp_path, per_chat=3)
    assert text.count(LAST_DELETED) == 2
    assert YOU_WROTE_SINCE not in text
    assert THEY_WROTE_SINCE not in text
    assert shown_numbers(text) == []


async def test_the_first_line_is_about_the_newest_own_message(tmp_path: Path) -> None:
    """The owner wrote again after the list was read: the time is the new one, and nobody knows
    whether that message is read."""
    texts = [mine(98, hours=0), mine(97, hours=50), theirs(CLARA, 96, hours=51)]
    _, text = await ask(world(for_them(CLARA), texts={CLARA: texts}), tmp_path, per_chat=3)
    head = (
        f"1003  Clara Test  sent {stamp(texts[0])}  waiting less than 1 hour  read state not known"
    )
    assert head in text.splitlines()
    assert shown_numbers(text) == [98, 97]


async def test_the_first_line_after_the_newest_own_message_was_deleted(tmp_path: Path) -> None:
    texts = [mine(95, hours=60), theirs(CLARA, 94, hours=61)]
    _, text = await ask(world(for_them(CLARA), texts={CLARA: texts}), tmp_path, per_chat=3)
    assert f"1003  Clara Test  sent {stamp(texts[0])}  waiting 2 days  read" in text.splitlines()


async def test_the_first_line_is_about_their_newest_message(tmp_path: Path) -> None:
    missed = CallInfo(video=False, outgoing=False, result=CallResult.MISSED, duration=None)
    chat = for_you(ANNA, hours=30, last_id=811, last_call=missed)
    texts = [theirs(ANNA, 812, hours=0), theirs(ANNA, 811, hours=30), mine(810, hours=31)]
    _, text = await ask(world(chat, texts={ANNA: texts}), tmp_path, per_chat=1)
    head = f"1001  Anna Test  last {stamp(texts[0])}  waiting less than 1 hour"
    assert head in text.splitlines()  # and no ", missed call": that is the older message
    _, text = await ask(world(chat, texts={ANNA: texts[1:]}), tmp_path, per_chat=1)
    assert ", missed call" in text


@pytest.mark.parametrize("own", [True, False])
@pytest.mark.parametrize("side", [for_you, for_them])
async def test_a_muted_chat_says_so(tmp_path: Path, side: object, own: bool) -> None:
    """The chat's own setting, or Telegram's default for people."""
    chat = side(ANNA)  # type: ignore[operator]
    chat = replace(chat, unread=replace(chat.unread, mute=True if own else None))
    first = theirs(ANNA, 1) if side is for_you else mine(97)
    fake = world(chat, texts={ANNA: [first]})
    fake.notify_defaults_value = NotifyDefaults(not own, False, False)
    _, text = await ask(fake, tmp_path, per_chat=1)
    assert next(ln for ln in text.splitlines() if ln.startswith("1001  ")).endswith(", muted")


# --- AC-9, AC-10: limits and the next part ------------------------------------------------------


def forty(length: int = 6) -> FakeTelegram:
    you = [for_you(n, f"You Test {n}", hours=n) for n in range(1, 21)]
    them = [for_them(n, f"Them Test {n}", hours=n) for n in range(101, 121)]
    texts = {c.chat_id: [theirs(c.chat_id, 5, "x" * length)] for c in you}
    texts |= {c.chat_id: [mine(5, "y" * length)] for c in them}
    return world(*you, *them, texts=texts)


async def test_thirty_reads_and_the_next_part_has_the_rest(tmp_path: Path) -> None:
    fake = forty()
    _, text = await ask(fake, tmp_path, per_chat=1, limit=20)
    left = list(range(111, 121))
    assert [args[0] for args in reads(fake)] == [*range(1, 21), *range(101, 111)]
    assert text.splitlines()[-2:] == [
        "Not covered: 10 chats.",
        catchup.next_part_line(1, left, None),
    ]
    assert "more chats." not in text

    fake.calls.clear()
    fake.messages[3].insert(0, theirs(3, 6, "a new message"))  # in one of the first 20
    _, text = await ask(fake, tmp_path, per_chat=1, chats=left)
    assert [args[0] for args in reads(fake)] == left
    assert [int(ln.split()[0]) for ln in text.splitlines() if "Them Test" in ln] == left
    assert text.splitlines()[1] == "Waiting for them:"  # the empty part is not called "None."
    assert "None." not in text
    assert "Not covered" not in text


async def test_the_working_time_ends_the_reads(tmp_path: Path) -> None:
    ticks = itertools.count(0, 25)
    _, text = await ask(forty(), tmp_path, per_chat=1, limit=3, clock=lambda: float(next(ticks)))
    assert 1 <= len(shown_numbers(text)) < 6
    assert "Ask again with per_chat 1 and chats [" in text


async def test_a_wait_of_telegram_is_not_working_time(tmp_path: Path) -> None:
    fake = forty()
    now = [0.0]
    waits = [FloodWait(50), FloodWait(50)]
    real = fake.read_messages

    async def read_messages(chat: object, **kw: object) -> object:
        now[0] += 1
        if waits:
            raise waits.pop()
        return await real(chat, **kw)  # type: ignore[arg-type]

    async def sleep(seconds: float) -> None:
        now[0] += seconds

    fake.read_messages = read_messages  # type: ignore[method-assign, assignment]
    server = build_server(lambda _creds: fake, sleep, lists(tmp_path), lambda: now[0])
    _, text = await call(server, "waiting_chats", per_chat=1, limit=3)
    assert now[0] > 100
    assert len(shown_numbers(text)) == 6
    assert "Ask again" not in text


async def test_the_first_chat_is_read_when_the_time_is_over(tmp_path: Path) -> None:
    ticks = itertools.count(0, 1000)
    fake = forty()
    _, text = await ask(fake, tmp_path, per_chat=1, limit=2, clock=lambda: float(next(ticks)))
    assert [args[0] for args in reads(fake)] == [1]
    assert text.endswith(catchup.next_part_line(1, [2, 101, 102], None))


async def test_more_than_thirty_given_chats_of_one_side(tmp_path: Path) -> None:
    chats = [for_you(n, hours=n) for n in range(1, 36)]
    fake = world(*chats, texts={n: [theirs(n, 5)] for n in range(1, 36)})
    _, text = await ask(fake, tmp_path, per_chat=1, chats=list(range(1, 36)))
    assert [args[0] for args in reads(fake)] == list(range(1, 31))
    assert text.endswith(catchup.next_part_line(1, list(range(31, 36)), None))
    assert "more chats." not in text


async def test_the_given_order_is_kept_in_each_part(tmp_path: Path) -> None:
    fake = forty()  # the overview lists the lower numbers first
    _, text = await ask(fake, tmp_path, per_chat=1, chats=[103, 9, 101, 3, 102, 5])
    order = [9, 3, 5, 103, 101, 102]
    assert [args[0] for args in reads(fake)] == order
    assert [int(ln.split()[0]) for ln in text.splitlines() if " Test " in ln and ln[0] != "#"] == [
        *order
    ]


async def test_a_full_answer_names_every_chat_it_does_not_show(tmp_path: Path) -> None:
    fake = forty()
    for n in range(1, 21):
        fake.messages[n] = [theirs(n, m, "x" * 500) for m in range(9, 4, -1)]
    _, text = await ask(fake, tmp_path, per_chat=5, limit=20)
    assert len(text) <= MAX_ANSWER
    assert len(text) > MAX_ANSWER - 4000
    shown = [int(ln.split()[0]) for ln in text.splitlines() if " Test " in ln and ln[0].isdigit()]
    left = [n for n in (*range(1, 21), *range(101, 121)) if n not in shown]
    assert shown == list(range(1, len(shown) + 1))
    assert len(shown_numbers(text)) == 5 * len(shown)  # whole entries only
    assert "\n\nWaiting for them:\nNot shown yet.\n\nNot covered: " in text
    assert "None." not in text
    assert text.endswith(catchup.next_part_line(5, left, None))


async def test_the_first_chat_alone_is_cut_at_a_whole_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(waiting_words, "MAX_ANSWER", 3000)
    fake = world(
        for_you(ANNA),
        texts={ANNA: [*(theirs(ANNA, n, "x" * 400) for n in range(9, 1, -1)), mine(1)]},
    )
    _, text = await ask(fake, tmp_path, per_chat=10)
    assert len(text) <= 3000
    shown = shown_numbers(text)
    assert 1 < len(shown) < 8
    assert EARLIER.format(shown[-1]) in text
    assert "Before that" not in text
    assert "Ask again" not in text


# --- AC-12: numbers that give no entry ----------------------------------------------------------


async def test_numbers_that_give_no_entry_are_only_counted(tmp_path: Path) -> None:
    answered = CallInfo(video=False, outgoing=False, result=CallResult.ANSWERED, duration=60)
    fake = world(for_you(1, "Excluded Test"), for_you(3, last_call=answered))
    closed: dict[str, str] = {"excluded": "1\n", "opened": "mode: review\n"}
    await ask(fake, tmp_path, per_chat=1, **closed)  # the known chats; a later one is closed
    fake.add_chat(for_you(2, "Closed Test"))
    _, text = await ask(fake, tmp_path, per_chat=1, chats=[1, 2, 3, 999, 999], **closed)
    assert text == "Not listed: 4 of the given chats (no longer waiting, or not found)."
    assert reads(fake) == []


async def test_the_other_inputs_do_not_apply_to_given_chats(tmp_path: Path) -> None:
    fake = anna()
    fake.dialogs.append(for_you(BORIS))
    _, text = await ask(
        fake, tmp_path, per_chat=1, chats=[BORIS, ANNA, 5], limit=99, since_hours=0, since="x"
    )
    assert [args[0] for args in reads(fake)] == [BORIS, ANNA]  # the given order
    assert text.endswith("Not listed: 1 of the given chats (no longer waiting, or not found).")


# --- AC-13: a long wait and a refused chat ------------------------------------------------------


def failing(fake: FakeTelegram, at: int, exc: Exception) -> None:
    """The read of chat `at` fails."""
    real = fake.read_messages

    async def read_messages(chat: object, **kw: object) -> object:
        if chat.chat.chat_id == at:  # type: ignore[attr-defined]
            raise exc
        return await real(chat, **kw)  # type: ignore[arg-type]

    fake.read_messages = read_messages  # type: ignore[method-assign, assignment]


async def test_a_long_wait_keeps_what_was_read(tmp_path: Path) -> None:
    fake = forty()
    failing(fake, 3, FloodWait(3600))
    _, text = await ask(fake, tmp_path, per_chat=1, limit=4)
    assert shown_numbers(text) == [5, 5]
    assert text.splitlines()[-3:] == [
        catchup.wait_stop_line("1 hour"),
        "Not covered: 6 chats.",
        catchup.next_part_line(1, [3, 4, 101, 102, 103, 104], None),
    ]


async def test_a_long_wait_at_the_first_chat_is_the_usual_text(tmp_path: Path) -> None:
    fake = forty()
    failing(fake, 1, FloodWait(3600))
    is_error, text = await ask(fake, tmp_path, per_chat=1)
    assert (is_error, text) == (True, errors.mcp_message_for(LongWait(3600, "1 hour")))


async def test_a_refused_chat_is_counted(tmp_path: Path) -> None:
    fake = forty()
    failing(fake, 2, TgError("ChannelPrivate"))
    _, text = await ask(fake, tmp_path, per_chat=1, limit=3)
    assert "You Test 2" not in text
    assert len(shown_numbers(text)) == 5
    assert "Could not be read: 1 chat." in text
    assert "Ask again" not in text


async def test_a_part_with_only_a_refused_chat_is_not_empty(tmp_path: Path) -> None:
    fake = world(for_you(ANNA), for_them(CLARA), texts={CLARA: [mine(1)]})
    failing(fake, ANNA, TgError("PeerIdInvalid"))
    _, text = await ask(fake, tmp_path, per_chat=1)
    assert "None." not in text
    assert "Could not be read: 1 chat." in text


# --- Privacy --------------------------------------------------------------------------------------


async def test_an_excluded_chat_takes_no_place_and_gets_no_request(tmp_path: Path) -> None:
    fake = world(for_you(ANNA, hours=5), for_you(BORIS, "Hidden Test", hours=1), for_them(CLARA))
    fake.messages[ANNA] = [theirs(ANNA, 1)]
    _, text = await ask(fake, tmp_path, excluded=f"{BORIS}\n", per_chat=1, limit=1)
    assert [args[0] for args in reads(fake)] == [ANNA, CLARA]
    assert "Hidden Test" not in text
    assert "more chat" not in text


@pytest.mark.parametrize("excluded", [False, True])
async def test_the_message_before_hides_an_excluded_contact(tmp_path: Path, excluded: bool) -> None:
    """A contact is closed until the hiding step opens it, and a forward is open until that step
    closes it: so without the step both cases fail."""
    source = ChatInfo(BORIS, ChatKind.PERSON, "", None, False)
    card = mine(
        1,
        contact=SharedContact("Hidden Test", source),
        forward="forwarded from Hidden Test",
        forward_source=source,
    )
    fake = world(for_you(ANNA), for_you(BORIS, "Hidden Test"))
    fake.messages[ANNA] = [theirs(ANNA, 2), card]
    fake.messages[BORIS] = [theirs(BORIS, 1)]
    _, text = await ask(
        fake, tmp_path, excluded=f"{BORIS}\n" if excluded else None, per_chat=1, chats=[ANNA]
    )
    name = "a hidden sender" if excluded else "Hidden Test"
    line = next(ln for ln in text.splitlines() if ln.startswith("Before that"))
    assert line.startswith(f"Before that, you wrote (#1, {stamp(card)}, forwarded from {name}): ")
    assert f"[contact: {name}, " in line
    assert ("Hidden Test" in text) is not excluded
