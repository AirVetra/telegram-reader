"""`search_all_chats` with a `sender` (spec 011, slice 1): the local sender filter, the refusals,
the check order and the two no-match texts. Fake Telegram, in-memory keyring, fake clock.

Criteria of functional spec 2.1 (not the two owner ones), 2.2, 2.3, 2.4 (mark as read), 2.5.
The owner as sender (slice 2): by own @name and by the Saved Messages number; search in one
chat still refuses the owner.
"""

import datetime
from pathlib import Path

import pytest
from fakes import FakeTelegram
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from test_read_messages import text_of, utc_zone  # noqa: F401 - autouse fixture

from tg_reader import errors, formatting, secrets_store, service
from tg_reader.access import FolderRule
from tg_reader.errors import (
    ExclusionListProblem,
    InvalidInput,
    NotSignedIn,
    SenderHidden,
    SenderNotFound,
    SenderNotPerson,
)
from tg_reader.server import build_server
from tg_reader.telegram.models import (
    ChatInfo,
    ChatKind,
    GlobalPage,
    Hit,
    MessageInfo,
    SearchCursor,
)
from tg_reader.waits import FloodWaiter

CREDS = secrets_store.Credentials(api_id=1, api_hash="h" * 32, session="s")
UTC = datetime.UTC
WHEN = datetime.datetime(2026, 11, 20, 14, 5, tzinfo=UTC)
NOT_PERSON = "The sender must be a person or a bot."
HIDDEN_TEXT = "This person is excluded by the owner, so their messages cannot be searched."
GIVE_A_WORD = "Give at least one word to search for."
NO_SENDER_MATCH = 'No messages from this sender in your chats contain "flat".'
NO_SENDER_MATCH_LIMITS = (
    'No messages from this sender in your chats contain "flat" with these limits.'
)

GROUP_1 = ChatInfo(-1, ChatKind.GROUP, "Test Group 1", None, False)
GROUP_2 = ChatInfo(-2, ChatKind.GROUP, "Test Group 2", None, False)
CLIENT_X = ChatInfo(-3, ChatKind.GROUP, "Client Project X", None, False)
SUPERGROUP = ChatInfo(-1002, ChatKind.SUPERGROUP, "Test Supergroup", "test_super", False)
CHANNEL = ChatInfo(-1001, ChatKind.CHANNEL, "Test Channel", "test_channel", False)
ANNA = ChatInfo(101, ChatKind.PERSON, "Anna Test", "anna_test", False, contact=True)
BORIS = ChatInfo(102, ChatKind.PERSON, "Boris Test", "boris_test", False, contact=True)
HIDDEN = ChatInfo(103, ChatKind.PERSON, "Hidden Test", "hidden_test", False, contact=True)
OWNER = ChatInfo(104, ChatKind.SAVED_MESSAGES, "Saved Messages", "owner_test", False)
DIALOGS = (GROUP_1, GROUP_2, CLIENT_X, SUPERGROUP, CHANNEL, ANNA, BORIS, HIDDEN, OWNER)


async def no_sleep(_: float) -> None:
    return None


@pytest.fixture(autouse=True)
def signed_in() -> None:
    secrets_store.save(CREDS)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def ticker(self, seconds: float):  # type: ignore[no-untyped-def]
        def tick() -> None:
            self.now += seconds

        return tick


def hit_from(
    chat: ChatInfo,
    msg_id: int,
    sender: ChatInfo | None,
    text: str = "flat",
    when: datetime.datetime = WHEN,
    **kw: object,
) -> Hit:
    info = MessageInfo(
        msg_id,
        when,
        sender.name if sender else "(unknown)",
        sender.username if sender else None,
        f"{text} {msg_id}",
        sender_source=sender,
        **kw,  # type: ignore[arg-type]
    )
    return Hit(chat.chat_id, when, info)


def minutes_before(minutes: int, base: datetime.datetime = WHEN) -> datetime.datetime:
    return base - datetime.timedelta(minutes=minutes)


def fake_with(*hits: Hit) -> FakeTelegram:
    fake = FakeTelegram()
    fake.dialogs = list(DIALOGS)
    fake.global_pages[None] = GlobalPage(hits, SearchCursor(1, None, 1), True)
    return fake


def script(fake: FakeTelegram, *pages: tuple[Hit, ...]) -> None:
    fake.global_pages = {}
    for i, hits in enumerate(pages):
        cursor = None if i == 0 else SearchCursor(i, None, i)
        fake.global_pages[cursor] = GlobalPage(hits, SearchCursor(i + 1, None, i + 1), False)


async def run(
    fake: FakeTelegram,
    sender: str | int | None = "@anna_test",
    path: Path | None = None,
    words: str = "flat",
    limit: int = 20,
    clock=None,  # type: ignore[no-untyped-def]
    **kw: object,
) -> service.SearchAllResult:
    extra = {} if clock is None else {"clock": clock}
    return await service.search_all_chats(
        words,
        limit,
        lambda _creds: fake,
        FloodWaiter(no_sleep),
        path,
        sender=sender,
        **extra,
        **kw,  # type: ignore[arg-type]
    )


def page_calls(fake: FakeTelegram) -> list[tuple[object, ...]]:
    return [args for name, args in fake.calls if name == "search_global_page"]


def ids(result: service.SearchAllResult) -> list[tuple[int, int]]:
    return [(s.readable.chat.chat_id, s.message.id) for s in result.shown]


def listing(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "list.txt"
    path.write_text(text, encoding="utf-8")
    return path


def serve(fake: FakeTelegram, path: Path | None = None) -> MCPServer:
    return build_server(lambda _creds: fake, no_sleep, path)


async def call(server: MCPServer, **args: object) -> CallToolResult:
    result = await server.call_tool("search_all_chats", args)
    assert isinstance(result, CallToolResult)
    return result


# --- 2.1 the filter --------------------------------------------------------------------------


async def test_only_the_senders_messages_are_kept_in_two_groups() -> None:
    fake = fake_with(
        hit_from(GROUP_1, 5, BORIS, when=minutes_before(1)),
        hit_from(GROUP_2, 4, ANNA, when=minutes_before(2)),
        hit_from(GROUP_1, 3, BORIS, when=minutes_before(3)),
        hit_from(GROUP_1, 2, ANNA, when=minutes_before(4)),
    )
    result = await run(fake, "@anna_test")
    assert ids(result) == [(-2, 4), (-1, 2)]
    text = formatting.search_all_text(result)
    assert "In: Test Group 2 (chat -2)" in text
    assert "Boris" not in text


async def test_chat_number_as_int_or_text_finds_the_one_to_one_chat_and_the_group() -> None:
    hits = (
        hit_from(GROUP_1, 7, ANNA, when=minutes_before(1)),
        hit_from(ANNA, 6, ANNA, "flat keys", when=minutes_before(2)),
    )
    for given in (101, "101"):
        assert ids(await run(fake_with(*hits), given)) == [(-1, 7), (101, 6)]


@pytest.mark.parametrize("given", ["anna_test", "@anna_test", "@Anna_Test", " @anna_test "])
async def test_the_at_sign_and_the_case_do_not_matter(given: str) -> None:
    fake = fake_with(hit_from(GROUP_1, 1, ANNA))
    assert ids(await run(fake, given)) == [(-1, 1)]


async def test_a_person_found_only_through_telegram_by_at_name_is_the_sender() -> None:
    far = ChatInfo(500, ChatKind.PERSON, "Far Test", "far_test", False)
    fake = fake_with(hit_from(GROUP_1, 1, far), hit_from(GROUP_1, 2, ANNA))
    fake.senders["far_test"] = far
    assert ids(await run(fake, "@far_test")) == [(-1, 1)]
    assert ("resolve_sender", ("far_test",)) in fake.calls


async def test_a_forward_counts_as_the_forwarders_and_not_the_original_authors() -> None:
    forwarded = hit_from(
        GROUP_1, 1, ANNA, forward="forwarded from Boris Test", forward_source=BORIS
    )
    assert ids(await run(fake_with(forwarded), "anna_test")) == [(-1, 1)]
    result = await run(fake_with(forwarded), "@boris_test")
    assert result.shown == ()
    assert formatting.search_all_text(result) == NO_SENDER_MATCH


async def test_channel_posts_anonymous_admins_and_hits_without_a_sender_never_match() -> None:
    fake = fake_with(
        hit_from(CHANNEL, 4, CHANNEL),
        hit_from(GROUP_1, 3, GROUP_1),
        hit_from(GROUP_1, 2, None),
        hit_from(GROUP_1, 1, ANNA),
    )
    assert ids(await run(fake, "@anna_test")) == [(-1, 1)]


async def test_words_are_still_sent_to_telegram_and_no_sender_goes_with_them() -> None:
    fake = fake_with()
    await run(fake, "@anna_test", words="flat keys")
    assert page_calls(fake) == [("flat keys", None, None, None, None, service.PAGE_SIZE, None)]


@pytest.mark.parametrize("words", ["", "   "])
async def test_no_words_with_no_sender_is_refused_before_any_connection(words: str) -> None:
    # changed on purpose by spec 014: a sender now makes no words valid, so the same inputs
    # are refused with no sender (a sender of only spaces is no sender).
    fake = fake_with()
    with pytest.raises(InvalidInput) as caught:
        await run(fake, None, words=words)
    assert errors.mcp_message_for(caught.value) == GIVE_A_WORD
    assert fake.calls == []


async def test_a_sender_of_only_spaces_is_no_sender() -> None:
    fake = fake_with(hit_from(GROUP_1, 2, BORIS), hit_from(GROUP_1, 1, ANNA))
    result = await run(fake, "   ")
    assert len(result.shown) == 2
    assert result.has_sender is False


async def test_the_period_applies_with_a_sender() -> None:
    now = datetime.datetime.now(UTC)
    fake = fake_with(
        hit_from(GROUP_1, 2, ANNA, when=now - datetime.timedelta(hours=10)),
        hit_from(GROUP_1, 1, ANNA, when=now - datetime.timedelta(days=14)),
    )
    assert ids(await run(fake, "@anna_test", since_hours=48)) == [(-1, 2)]


async def test_the_type_of_chat_applies_with_a_sender() -> None:
    fake = fake_with(
        hit_from(GROUP_1, 2, ANNA, when=minutes_before(1)),
        hit_from(ANNA, 1, ANNA, when=minutes_before(2)),
    )
    assert ids(await run(fake, "@anna_test", chat_type="groups")) == [(-1, 2)]


# --- 2.1 the refusals ------------------------------------------------------------------------


@pytest.mark.parametrize("given", ["@test_channel", "@test_super", "-1", "-1001", -1002])
async def test_a_group_or_a_channel_is_not_a_person_or_bot(given: str | int) -> None:
    fake = fake_with(hit_from(GROUP_1, 1, ANNA))
    with pytest.raises(SenderNotPerson):
        await run(fake, given)
    assert page_calls(fake) == []
    assert errors.mcp_message_for(SenderNotPerson("SenderNotPerson")) == NOT_PERSON


@pytest.mark.parametrize("given", ["@nobody_test_404", "nobody_test_404", "999", 999, "Anna Test"])
async def test_an_unknown_name_an_unknown_number_or_a_display_name_is_not_found(
    given: str | int,
) -> None:
    fake = fake_with(hit_from(GROUP_1, 1, ANNA))
    with pytest.raises(SenderNotFound) as caught:
        await run(fake, given)
    assert errors.mcp_message_for(caught.value) == f"Sender not found: {given}."
    assert page_calls(fake) == []


@pytest.mark.parametrize("given", ["@hidden_test", "103", 103])
async def test_a_hidden_person_is_refused_by_name_and_by_number(
    tmp_path: Path, given: str | int
) -> None:
    fake = fake_with(hit_from(GROUP_1, 1, HIDDEN))
    with pytest.raises(SenderHidden):
        await run(fake, given, listing(tmp_path, "103\n"))
    assert page_calls(fake) == []
    assert errors.mcp_message_for(SenderHidden("SenderHidden")) == HIDDEN_TEXT


async def test_a_person_named_one_by_one_in_an_excluded_folder_is_hidden(tmp_path: Path) -> None:
    fake = fake_with(hit_from(GROUP_1, 1, HIDDEN))
    fake.folders = [FolderRule("Work", included_ids=frozenset({103}))]
    with pytest.raises(SenderHidden):
        await run(fake, "@hidden_test", listing(tmp_path, "folder: Work\n"))
    assert page_calls(fake) == []


async def test_a_folder_type_contacts_does_not_hide_the_person(tmp_path: Path) -> None:
    fake = fake_with(
        hit_from(GROUP_1, 2, ANNA, when=minutes_before(1)),
        hit_from(ANNA, 1, ANNA, when=minutes_before(2)),
    )
    fake.folders = [FolderRule("Work", contacts=True)]
    result = await run(fake, "@anna_test", listing(tmp_path, "folder: Work\n"))
    assert ids(result) == [(-1, 2)]
    assert "Anna Test" in formatting.search_all_text(result)


# --- 2.2 excluded chats ----------------------------------------------------------------------


async def test_an_excluded_chat_is_left_out_without_a_trace(tmp_path: Path) -> None:
    fake = fake_with(
        hit_from(CLIENT_X, 2, ANNA, when=minutes_before(1)),
        hit_from(GROUP_1, 1, ANNA, when=minutes_before(2)),
    )
    result = await run(fake, "@anna_test", listing(tmp_path, "-3\n"))
    assert ids(result) == [(-1, 1)]
    text = formatting.search_all_text(result)
    assert "Client Project X" not in text
    assert "-3" not in text


# --- 2.3 no match, more results, limits ------------------------------------------------------


async def test_no_match_texts_with_a_sender() -> None:
    plain = await run(fake_with(hit_from(GROUP_1, 1, ANNA)), "@boris_test")
    assert formatting.search_all_text(plain) == NO_SENDER_MATCH
    for extra in ({"since_hours": 48}, {"before": "2026-11-21 00:00:00"}, {"chat_type": "groups"}):
        result = await run(fake_with(hit_from(GROUP_1, 1, ANNA)), "@boris_test", **extra)
        assert formatting.search_all_text(result) == NO_SENDER_MATCH_LIMITS


async def test_no_match_texts_without_a_sender_are_unchanged() -> None:
    plain = await run(fake_with(), None)
    assert formatting.search_all_text(plain) == 'No messages in your chats contain "flat".'
    limited = await run(fake_with(), None, chat_type="groups")
    assert (
        formatting.search_all_text(limited)
        == 'No messages in your chats contain "flat" with these limits.'
    )


async def test_the_next_part_with_before_shows_no_repeat_and_no_more_line() -> None:
    hits = tuple(hit_from(GROUP_1, n, ANNA, when=minutes_before(n)) for n in range(1, 31))
    first = await run(fake_with(*hits), "@anna_test", limit=20)
    first_text = formatting.search_all_text(first)
    assert len(first.shown) == 20
    assert "More results may exist; ask for results before " in first_text
    assert first.continue_before is not None
    second = await run(
        fake_with(*hits),
        "@anna_test",
        limit=20,
        before=formatting.moment_text(first.continue_before),
    )
    assert [m for _, m in ids(second)] == list(range(21, 31))
    assert second.more is False
    assert "More results may exist" not in formatting.search_all_text(second)


async def test_a_dropped_hit_of_another_sender_still_counts_as_checked() -> None:
    clock = Clock()
    fake = fake_with()
    fake.on_global_page = clock.ticker(20.0)
    script(
        fake,
        (
            hit_from(GROUP_1, 2, BORIS, when=minutes_before(3)),
            hit_from(GROUP_1, 1, BORIS, when=minutes_before(9)),
        ),
        (hit_from(GROUP_1, 3, BORIS, when=minutes_before(12)),),
    )
    result = await run(fake, "@anna_test", clock=clock)
    assert result.shown == ()
    assert result.more is True
    assert result.earliest_checked == minutes_before(9)
    assert result.continue_before == minutes_before(9)
    text = formatting.search_all_text(result)
    assert text.startswith("No messages found in time; ask for results before ")


async def test_the_15_second_budget_with_a_sender_ends_with_the_sender_results_and_more() -> None:
    clock = Clock()
    fake = fake_with()
    fake.on_global_page = clock.ticker(6.0)
    script(fake, *[(hit_from(GROUP_1, n, ANNA, when=minutes_before(n)),) for n in range(1, 10)])
    result = await run(fake, "@anna_test", clock=clock)
    assert len(page_calls(fake)) == 3  # 6 s, 12 s, 18 s: checked before the fourth page
    assert len(result.shown) == 3
    assert result.more is True
    assert "More results may exist; ask for results before " in formatting.search_all_text(result)


async def test_the_15_second_budget_with_a_sender_and_no_match_asks_to_continue() -> None:
    clock = Clock()
    fake = fake_with()
    fake.on_global_page = clock.ticker(20.0)
    script(fake, (hit_from(GROUP_1, 1, BORIS),), (hit_from(GROUP_1, 2, BORIS),))
    result = await run(fake, "@anna_test", clock=clock)
    assert len(page_calls(fake)) == 1  # the first page is always asked for, then 20 s > 15 s
    assert formatting.search_all_text(result).startswith(
        "No messages found in time; ask for results before "
    )


async def test_more_than_3000_hits_none_from_the_sender_stop_after_30_pages() -> None:
    fake = fake_with()
    pages = tuple(
        tuple(
            hit_from(GROUP_1, p * 100 + i, BORIS, when=minutes_before(p * 100 + i))
            for i in range(100)
        )
        for p in range(40)
    )
    script(fake, *pages)
    result = await run(fake, "@anna_test", clock=Clock())
    assert len(page_calls(fake)) == service.MAX_PAGES
    assert formatting.search_all_text(result).startswith(
        "No messages found in time; ask for results before "
    )


async def test_the_budget_clock_starts_after_the_sender_is_resolved() -> None:
    clock = Clock()
    far = ChatInfo(500, ChatKind.PERSON, "Far Test", "far_test", False)

    class SlowResolve(FakeTelegram):
        async def resolve_sender(self, username: str) -> ChatInfo | None:
            clock.now += 100.0
            return await super().resolve_sender(username)

    fake = SlowResolve()
    fake.dialogs = list(DIALOGS)
    fake.senders["far_test"] = far
    fake.on_global_page = clock.ticker(1.0)
    script(fake, (hit_from(GROUP_1, 1, far),), (hit_from(GROUP_1, 2, far),))
    fake.global_pages[SearchCursor(2, None, 2)] = GlobalPage((), None, True)
    result = await run(fake, "@far_test", clock=clock)
    assert len(result.shown) == 2
    assert len(page_calls(fake)) == 3


# --- 2.4 read-only ---------------------------------------------------------------------------


async def test_a_search_with_a_sender_marks_nothing_as_read() -> None:
    fake = fake_with(hit_from(GROUP_1, 1, ANNA))
    await run(fake, "@anna_test")
    allowed = {
        "connect",
        "disconnect",
        "get_me",
        "list_dialogs",
        "list_folders",
        "search_global_page",
    }
    assert {name for name, _ in fake.calls} <= allowed


# --- 2.5 order of the checks -----------------------------------------------------------------


async def test_no_words_and_no_sender_win_over_a_missing_sign_in() -> None:
    # changed on purpose by spec 014: the old claim, kept for no sender.
    secrets_store.delete()
    fake = fake_with()
    result = await call(serve(fake), words="")
    assert text_of(result) == GIVE_A_WORD
    assert fake.calls == []


async def test_a_sender_with_no_words_meets_the_missing_sign_in_first() -> None:
    # changed on purpose by spec 014: the owner check needs a connection, so no words with a
    # sender gives the not-signed-in error, not "Give at least one word".
    secrets_store.delete()
    fake = fake_with()
    result = await call(serve(fake), words="", sender="@anna_test")
    assert GIVE_A_WORD not in text_of(result)
    assert "not signed in" in text_of(result)
    assert fake.calls == []


async def test_a_missing_sign_in_wins_over_an_unknown_sender() -> None:
    secrets_store.delete()
    with pytest.raises(NotSignedIn):
        await run(fake_with(), "@nobody_test_404")


async def test_a_broken_exclusion_list_wins_over_a_hidden_sender(tmp_path: Path) -> None:
    with pytest.raises(ExclusionListProblem):
        await run(fake_with(), "@hidden_test", listing(tmp_path, "103\nnot a valid line\n"))


async def test_the_number_of_hours_wins_over_a_hidden_sender(tmp_path: Path) -> None:
    # The hours range is checked by the tool's schema, before the service runs.
    fake = fake_with()
    server = serve(fake, listing(tmp_path, "103\n"))
    with pytest.raises(Exception, match="8760") as caught:
        await call(server, words="flat", sender="@hidden_test", since_hours=9000)
    assert HIDDEN_TEXT not in str(caught.value)
    assert fake.calls == []


# --- the tool ---------------------------------------------------------------------------------


async def test_the_tool_takes_a_sender_as_text_or_number_and_answers_with_the_texts(
    tmp_path: Path,
) -> None:
    fake = fake_with(
        hit_from(GROUP_1, 2, BORIS, when=minutes_before(1)), hit_from(GROUP_1, 1, ANNA)
    )
    path = listing(tmp_path, "103\n")
    server = serve(fake, path)
    anna = text_of(await call(server, words="flat", sender="@anna_test"))
    assert anna.startswith(formatting.HEADER) and "Anna Test" in anna
    assert "Boris Test" not in anna
    assert "Anna Test" in text_of(await call(server, words="flat", sender=101))
    assert "Boris Test" in text_of(await call(server, words="flat", sender="@boris_test"))
    assert text_of(await call(server, words="flat", sender="@test_channel")) == NOT_PERSON
    assert text_of(await call(server, words="flat", sender="@hidden_test")) == HIDDEN_TEXT
    assert (
        text_of(await call(server, words="flat", sender="@nobody_test_404"))
        == "Sender not found: @nobody_test_404."
    )


# --- 2.1 the owner as sender (decision 2) -----------------------------------------------------


def owner_fake() -> FakeTelegram:
    return fake_with(
        hit_from(GROUP_1, 3, ANNA, when=minutes_before(1)),
        hit_from(OWNER, 2, OWNER, when=minutes_before(2)),
        hit_from(GROUP_1, 1, OWNER, when=minutes_before(3)),
    )


@pytest.mark.parametrize("given", ["@owner_test", "owner_test", 104, "104"])
async def test_the_owner_is_a_sender_by_own_name_or_saved_messages_number(
    given: str | int,
) -> None:
    result = await run(owner_fake(), given)
    assert ids(result) == [(104, 2), (-1, 1)]  # Saved Messages and the group, not Anna's


async def test_the_owner_own_name_from_telegram_is_a_sender_when_not_in_the_dialog_pass() -> None:
    fake = owner_fake()
    fake.dialogs = [c for c in DIALOGS if c is not OWNER]
    fake.senders["owner_test"] = OWNER  # Telethon: User.is_self gives SAVED_MESSAGES
    result = await run(fake, "@owner_test")
    assert ids(result) == [(-1, 1)]
    assert ("resolve_sender", ("owner_test",)) in fake.calls


async def test_the_owner_is_never_a_hidden_person(tmp_path: Path) -> None:
    result = await run(owner_fake(), "@owner_test", listing(tmp_path, "104\n"))
    assert ids(result) == [(-1, 1)]  # Saved Messages itself is excluded; the group stays


async def test_both_search_tools_accept_the_owner() -> None:
    """Changed on purpose by spec 012: search in one chat accepts the owner as sender too."""
    fake = fake_with()
    fake.senders["owner_test"] = OWNER
    for given in ("@owner_test", 104):
        page = await service.search_chat(
            -1, "x", 20, lambda _c: fake, FloodWaiter(no_sleep), None, sender=given
        )
        assert page.page.messages == ()
        assert ids(await run(owner_fake(), given)) == [(104, 2), (-1, 1)]
