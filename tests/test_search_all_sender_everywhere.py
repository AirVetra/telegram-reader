"""`search_all_chats` with a sender and no words (spec 014, slice 1): the shared chats, the
merge, the continue point, the refusals and the two no-match texts. Fake Telegram only.

Rules of functional spec 2.1. The limits of 2.2 (30 groups, 15 seconds, "Not searched") are
slice 2.
"""

import datetime
from pathlib import Path

import pytest
from fakes import FakeTelegram, unread_chat
from test_read_messages import utc_zone  # noqa: F401 - autouse fixture

from tg_reader import errors, formatting, secrets_store, service
from tg_reader.access import FolderRule
from tg_reader.errors import InvalidInput, SenderHidden, SenderNotFound, SenderNotPerson
from tg_reader.telegram.models import ChatInfo, ChatKind, MessageInfo
from tg_reader.waits import FloodWaiter

UTC = datetime.UTC
BASE = datetime.datetime(2026, 11, 20, 14, 0, 0, tzinfo=UTC)
GIVE_A_WORD = "Give at least one word to search for."

ANNA = ChatInfo(101, ChatKind.PERSON, "Anna Test", "anna_test", False, contact=True)
BORIS = ChatInfo(102, ChatKind.PERSON, "Boris Test", "boris_test", False, contact=True)
HIDDEN = ChatInfo(103, ChatKind.PERSON, "Hidden Test", "hidden_test", False, contact=True)
OWNER = ChatInfo(104, ChatKind.SAVED_MESSAGES, "Saved Messages", "owner_test", False)
CHANNEL = ChatInfo(-1001, ChatKind.CHANNEL, "News Channel", "test_channel", False)


def at(minutes: int) -> datetime.datetime:
    """A moment `minutes` after BASE, with seconds that differ from message to message."""
    return BASE + datetime.timedelta(minutes=minutes, seconds=minutes % 59)


def group(number: int, name: str, last: int) -> ChatInfo:
    return unread_chat(number, ChatKind.GROUP, name, last=at(last))


def peer(chat: ChatInfo) -> ChatInfo:
    return unread_chat(chat.chat_id, chat.kind, chat.name, username=chat.username)


TRIP = group(-1, "Trip Group", 50)
WORK = group(-2, "Work Group", 10)
OLD = group(-3, "Old Group", 30)  # the owner has left it: not in the dialog pass


def msg(msg_id: int, sender: ChatInfo, text: str, minutes: int) -> MessageInfo:
    return MessageInfo(
        msg_id, at(minutes), sender.name, sender.username, text, sender_source=sender
    )


def scene() -> FakeTelegram:
    """Anna wrote "hello" (one-to-one, 40), "plan" (Trip, 30), "notes" (Work, 20); Boris "hi"."""
    fake = FakeTelegram()
    fake.dialogs = [peer(ANNA), peer(BORIS), peer(HIDDEN), peer(OWNER), CHANNEL, TRIP, WORK]
    fake.messages = {
        ANNA.chat_id: [msg(1, ANNA, "hello", 40)],
        TRIP.chat_id: [msg(3, BORIS, "hi", 45), msg(2, ANNA, "plan", 30)],
        WORK.chat_id: [msg(4, ANNA, "notes", 20)],
        OLD.chat_id: [msg(5, ANNA, "old", 35)],
    }
    fake.common_chats = {
        ANNA.chat_id: [WORK.chat_id, OLD.chat_id, CHANNEL.chat_id, TRIP.chat_id],
    }
    return fake


@pytest.fixture(autouse=True)
def signed_in() -> None:
    secrets_store.save(secrets_store.Credentials(api_id=1, api_hash="h" * 32, session="s"))


async def no_sleep(_: float) -> None:
    return None


async def run(
    fake: FakeTelegram,
    sender: str | int | None = "@anna_test",
    words: str | None = None,
    limit: int = 20,
    path: Path | None = None,
    **kw: object,
) -> service.SearchAllResult:
    return await service.search_all_chats(
        words,
        limit,
        lambda _creds: fake,
        FloodWaiter(no_sleep),
        path,
        sender=sender,
        **kw,  # type: ignore[arg-type]
    )


def texts(result: service.SearchAllResult) -> list[str]:
    return [s.message.text for s in result.shown]


def common_calls(fake: FakeTelegram) -> list[tuple[object, ...]]:
    return [args for name, args in fake.calls if name == "common_chats_page"]


# --- the answer ------------------------------------------------------------------------------


async def test_a_sender_without_words_finds_their_messages_newest_first_not_boris() -> None:
    result = await run(scene())
    assert texts(result) == ["hello", "plan", "notes"]
    assert [s.readable.chat.name for s in result.shown] == [
        "Anna Test",
        "Trip Group",
        "Work Group",
    ]
    assert result.words is None and result.has_sender is True


async def test_the_chat_number_of_the_one_to_one_chat_names_the_sender() -> None:
    assert texts(await run(scene(), str(ANNA.chat_id))) == ["hello", "plan", "notes"]


async def test_people_means_the_one_to_one_chat_and_sends_no_shared_list_request() -> None:
    fake = scene()
    assert texts(await run(fake, chat_type="people")) == ["hello"]
    assert common_calls(fake) == []


async def test_groups_means_the_shared_groups() -> None:
    assert texts(await run(scene(), chat_type="groups")) == ["plan", "notes"]


async def test_channels_find_nothing_and_send_no_shared_list_request() -> None:
    fake = scene()
    result = await run(fake, chat_type="channels")
    assert result.shown == ()
    assert formatting.search_all_text(result) == "No messages from this sender in your chats."
    assert common_calls(fake) == []


async def test_a_person_with_no_one_to_one_chat_still_has_shared_groups() -> None:
    fake = scene()
    fake.dialogs = [c for c in fake.dialogs if c.chat_id != ANNA.chat_id]
    fake.senders["anna_test"] = ANNA
    assert texts(await run(fake)) == ["plan", "notes"]
    assert texts(await run(fake, chat_type="people")) == []


async def test_a_sender_of_only_spaces_words_is_a_sender_with_no_words() -> None:
    result = await run(scene(), words="   ")
    assert result.words is None
    assert texts(result) == ["hello", "plan", "notes"]


async def test_the_period_and_before_limit_every_chat() -> None:
    fake = scene()
    since = (at(25)).isoformat()
    assert texts(await run(fake, since=since)) == ["hello", "plan"]
    result = await run(fake, before=at(30).isoformat())
    assert texts(result) == ["notes"]
    assert result.limited is True


async def test_the_limits_change_the_no_match_text() -> None:
    fake = scene()
    fake.messages = {}
    plain = await run(fake)
    limited = await run(fake, before=at(30).isoformat())
    assert formatting.search_all_text(plain) == errors.NO_MESSAGES_FROM_SENDER_IN_CHATS
    assert formatting.search_all_text(limited) == (
        errors.NO_MESSAGES_FROM_SENDER_IN_CHATS_WITH_LIMITS
    )
    assert errors.NO_MESSAGES_FROM_SENDER_IN_CHATS == "No messages from this sender in your chats."
    assert errors.NO_MESSAGES_FROM_SENDER_IN_CHATS_WITH_LIMITS == (
        "No messages from this sender in your chats with these limits."
    )


async def test_the_type_does_not_make_the_no_match_text_say_with_these_limits() -> None:
    result = await run(scene(), chat_type="channels")
    assert result.limited is False


# --- the merge, the closing line and the continue point --------------------------------------


def many(count: int) -> FakeTelegram:
    """Anna wrote `count` messages, spread over the three shared chats, all different moments."""
    fake = scene()
    fake.messages = {ANNA.chat_id: [], TRIP.chat_id: [], WORK.chat_id: []}
    homes = [ANNA.chat_id, TRIP.chat_id, WORK.chat_id]
    for n in range(count):
        minute = 100 + n
        fake.messages[homes[n % 3]].insert(0, msg(1000 + n, ANNA, f"m{n}", minute))
    return fake


async def test_the_asked_number_ends_with_the_closing_line_and_paging_has_no_repeats() -> None:
    fake = many(30)
    first = await run(fake, limit=20)
    assert [s.message.text for s in first.shown] == [f"m{n}" for n in range(29, 9, -1)]
    assert first.more is True
    assert first.continue_before == first.shown[-1].message.date
    closing = formatting.search_all_text(first).splitlines()[-1]
    assert closing == errors.more_results_before(formatting.moment_text(first.continue_before))
    second = await run(fake, limit=20, before=first.continue_before.isoformat())
    assert [s.message.text for s in second.shown] == [f"m{n}" for n in range(9, -1, -1)]
    assert second.more is False


async def test_paging_over_finished_chats_gives_every_message_once() -> None:
    fake = many(11)
    seen: list[str] = []
    before: str | None = None
    for _ in range(10):
        page = await run(fake, limit=3, before=before)
        seen += texts(page)
        if not page.more:
            break
        assert page.continue_before is not None
        before = page.continue_before.isoformat()
    assert seen == [f"m{n}" for n in range(10, -1, -1)]


async def test_each_chat_is_asked_for_the_asked_number_not_fewer() -> None:
    fake = many(30)
    await run(fake, limit=7)
    limits = [args[2] for name, args in fake.calls if name == "search_messages"]
    assert limits == [7, 7, 7]


async def test_the_shared_chats_are_searched_one_to_one_first_then_newest_group_first() -> None:
    fake = scene()
    await run(fake)
    searched = [args[0] for name, args in fake.calls if name == "search_messages"]
    assert searched == [ANNA.chat_id, TRIP.chat_id, WORK.chat_id]


async def test_a_group_with_no_date_comes_last_and_equal_dates_go_by_chat_number() -> None:
    fake = scene()
    quiet = unread_chat(-9, ChatKind.GROUP, "Quiet Group")
    twin = unread_chat(-4, ChatKind.GROUP, "Twin Group", last=TRIP.unread.last_date)  # type: ignore[union-attr]
    fake.dialogs += [quiet, twin]
    fake.common_chats[ANNA.chat_id] += [quiet.chat_id, twin.chat_id]
    await run(fake)
    searched = [args[0] for name, args in fake.calls if name == "search_messages"]
    assert searched == [ANNA.chat_id, -4, TRIP.chat_id, WORK.chat_id, -9]


# --- the shared list -------------------------------------------------------------------------


async def test_a_group_the_owner_left_is_not_searched() -> None:
    fake = scene()
    result = await run(fake)
    assert "old" not in texts(result)
    assert OLD.chat_id not in [args[0] for name, args in fake.calls if name == "search_messages"]


async def test_an_excluded_group_is_left_out_before_anything_is_searched(tmp_path: Path) -> None:
    fake = scene()
    path = tmp_path / "list.txt"
    path.write_text(f"{WORK.chat_id}\n", encoding="utf-8")
    result = await run(fake, path=path)
    assert texts(result) == ["hello", "plan"]
    assert WORK.chat_id not in [args[0] for name, args in fake.calls if name == "search_messages"]


async def test_an_excluded_one_to_one_chat_is_left_out(tmp_path: Path) -> None:
    fake = scene()
    path = tmp_path / "list.txt"
    path.write_text(f"{ANNA.chat_id}\n", encoding="utf-8")
    with pytest.raises(SenderHidden):  # a hidden person cannot be a sender (spec 010)
        await run(fake, path=path)
    assert common_calls(fake) == []


async def test_a_folder_of_contacts_excludes_the_one_to_one_chat_but_keeps_the_groups(
    tmp_path: Path,
) -> None:
    fake = scene()
    fake.folders = [FolderRule("Work", contacts=True)]
    path = tmp_path / "list.txt"
    path.write_text("folder: Work\n", encoding="utf-8")
    assert texts(await run(fake, path=path)) == ["plan", "notes"]


async def test_a_folder_of_groups_excludes_the_shared_groups(tmp_path: Path) -> None:
    fake = scene()
    fake.folders = [FolderRule("Work", groups=True)]
    path = tmp_path / "list.txt"
    path.write_text("folder: Work\n", encoding="utf-8")
    assert texts(await run(fake, path=path)) == ["hello"]


async def test_the_shared_list_is_paged_and_a_repeated_number_is_kept_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "COMMON_PAGE_SIZE", 2)
    fake = scene()
    fake.common_chats[ANNA.chat_id] = [WORK.chat_id, TRIP.chat_id, WORK.chat_id, TRIP.chat_id]
    result = await run(fake)
    assert texts(result) == ["hello", "plan", "notes"]
    assert [(a[1], a[2]) for a in common_calls(fake)] == [(0, 2), (2, 2)]


async def test_the_shared_list_stops_after_five_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "COMMON_PAGE_SIZE", 1)
    fake = scene()
    fake.common_chats[ANNA.chat_id] = [WORK.chat_id] * 9
    await run(fake)
    assert len(common_calls(fake)) == service.MAX_COMMON_PAGES


# --- the refusals ----------------------------------------------------------------------------


async def test_no_sender_and_no_words_is_refused_before_any_connection() -> None:
    fake = scene()
    with pytest.raises(InvalidInput) as caught:
        await run(fake, None, words=None)
    assert errors.mcp_message_for(caught.value) == GIVE_A_WORD
    assert fake.calls == []


@pytest.mark.parametrize("given", ["@owner_test", "104"])
async def test_the_owner_as_sender_without_words_is_refused_and_asks_for_no_shared_list(
    given: str,
) -> None:
    fake = scene()
    with pytest.raises(InvalidInput) as caught:
        await run(fake, given)
    assert errors.mcp_message_for(caught.value) == GIVE_A_WORD
    assert common_calls(fake) == []
    assert not [name for name, _ in fake.calls if name == "search_messages"]


async def test_the_owner_as_sender_with_words_works_as_since_spec_011() -> None:
    fake = scene()
    result = await run(fake, "@owner_test", words="flat")
    assert result.words == "flat"
    assert common_calls(fake) == []
    assert [name for name, _ in fake.calls if name == "search_global_page"]


@pytest.mark.parametrize(
    ("given", "error"),
    [
        ("@test_channel", SenderNotPerson),
        ("@nobody_test_404", SenderNotFound),
        ("@hidden_test", SenderHidden),
    ],
)
async def test_the_spec_010_refusals_stay(
    given: str, error: type[Exception], tmp_path: Path
) -> None:
    fake = scene()
    path = tmp_path / "list.txt"
    path.write_text(f"{HIDDEN.chat_id}\n", encoding="utf-8")
    with pytest.raises(error):
        await run(fake, given, path=path)
    assert common_calls(fake) == []


async def test_a_sender_with_words_keeps_the_global_path() -> None:
    fake = scene()
    result = await run(fake, words="flat")
    assert result.words == "flat"
    assert common_calls(fake) == []
    assert not [name for name, _ in fake.calls if name == "search_messages"]


# --- nothing is changed ----------------------------------------------------------------------


async def test_only_reads_are_made() -> None:
    fake = scene()
    await run(fake)
    allowed = {
        "connect",
        "disconnect",
        "get_me",
        "list_dialogs",
        "list_folders",
        "search_messages",
        "common_chats_page",
    }
    assert {name for name, _ in fake.calls} <= allowed


async def test_a_person_with_no_shared_groups_still_has_the_one_to_one_chat() -> None:
    fake = scene()
    fake.common_chats = {}
    assert texts(await run(fake)) == ["hello"]
