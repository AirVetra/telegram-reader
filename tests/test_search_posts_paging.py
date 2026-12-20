"""`service.search_public_posts` loop: paging, budget, next-part mark, closing lines (tech 2.6)."""

import datetime
import re
from pathlib import Path

import pytest
from fakes import FakeTelegram
from mcp.types import CallToolResult
from telethon import types

from tg_reader import errors, formatting, marks, secrets_store, service
from tg_reader.errors import InvalidInput, SessionEnded, SignInInvalid
from tg_reader.secrets_store import Credentials
from tg_reader.server import build_server
from tg_reader.telegram.models import (
    ChatInfo,
    ChatKind,
    MessageInfo,
    PostHit,
    PostsCursor,
    PostsPage,
)
from tg_reader.waits import FloodWaiter

SESSION = "s"
CREDS = Credentials(api_id=1, api_hash="h" * 32, session=SESSION)
WHEN = datetime.datetime(2026, 11, 20, 14, 5, tzinfo=datetime.UTC)
OPEN = ChatInfo(-1001000000003, ChatKind.CHANNEL, "Test Open", "test_open", False)
SECRET = ChatInfo(-1001000000004, ChatKind.CHANNEL, "Test Secret", None, False)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def ticker(self, seconds: float):  # type: ignore[no-untyped-def]
        def tick() -> None:
            self.now += seconds

        return tick


async def no_sleep(_: float) -> None:
    return None


@pytest.fixture(autouse=True)
def signed_in() -> None:
    secrets_store.save(CREDS)


def post(chat: ChatInfo, msg_id: int) -> PostHit:
    info = MessageInfo(msg_id, WHEN, chat.name, chat.username, f"#starship {msg_id}")
    return PostHit(chat, WHEN, info)


class _KeyPeer(types.InputPeerChannel):
    """A hashable peer, so a cursor can key the fake's pages (the fake compares by value)."""

    def __hash__(self) -> int:
        return hash((self.channel_id, self.access_hash))


def cur(n: int) -> PostsCursor:
    return PostsCursor(n, _KeyPeer(n, 7), n)


def script(fake: FakeTelegram, *pages: tuple[PostHit, ...], exhausted_last: bool = False) -> None:
    """Page i is asked for with `cur(i)` (the first with `None`); the last has no next page
    when `exhausted_last`."""
    for i, hits in enumerate(pages):
        last = i == len(pages) - 1
        key = None if i == 0 else cur(i)
        nxt = None if last and exhausted_last else cur(i + 1)
        fake.posts_pages[key] = PostsPage(hits, nxt, last and exhausted_last)


def fake_with() -> FakeTelegram:
    fake = FakeTelegram()
    fake.dialogs = []
    return fake


def exclude(tmp_path: Path, *chats: ChatInfo) -> Path:
    path = tmp_path / "list.txt"
    path.write_text("".join(f"{c.chat_id} x\n" for c in chats), encoding="utf-8")
    return path


async def run(
    fake: FakeTelegram,
    path: Path | None = None,
    limit: int = 20,
    clock: Clock | None = None,
    waiter: FloodWaiter | None = None,
    next_part: str | None = None,
) -> service.SearchPostsResult:
    return await service.search_public_posts(
        "#starship",
        limit,
        lambda _creds: fake,
        waiter or FloodWaiter(no_sleep),
        path,
        None,
        clock or Clock(),
        next_part,
    )


def ids(result: service.SearchPostsResult) -> list[int]:
    return [s.message.id for s in result.shown]


def page_calls(fake: FakeTelegram) -> list[tuple[object, ...]]:
    return [a for n, a in fake.calls if n == "search_posts_page"]


def mark_of(result: service.SearchPostsResult) -> str:
    assert result.continue_from is not None
    return result.seal(result.continue_from)


# --- excluded hits take no places --------------------------------------------------------


async def test_excluded_hits_at_start_middle_and_end_of_a_page_take_no_places(
    tmp_path: Path,
) -> None:
    fake = fake_with()
    script(
        fake,
        (post(SECRET, 1), post(OPEN, 2), post(SECRET, 3), post(OPEN, 4), post(SECRET, 5)),
        exhausted_last=True,
    )
    result = await run(fake, exclude(tmp_path, SECRET), limit=2)
    assert ids(result) == [2, 4]
    assert result.more is True  # hit 5 of the page was not looked at


async def test_twenty_first_hits_excluded_and_five_later_shown(tmp_path: Path) -> None:
    fake = fake_with()
    script(
        fake,
        tuple(post(SECRET, n) for n in range(1, 21)),
        tuple(post(OPEN, n) for n in range(21, 26)),
        exhausted_last=True,
    )
    result = await run(fake, exclude(tmp_path, SECRET), limit=20)
    assert ids(result) == [21, 22, 23, 24, 25]
    assert result.more is False
    assert len(page_calls(fake)) == 2


async def test_last_five_of_25_excluded_gives_no_more_on_the_next_part(tmp_path: Path) -> None:
    fake = fake_with()
    script(
        fake,
        tuple(post(OPEN, n) for n in range(1, 21)) + tuple(post(SECRET, n) for n in range(21, 26)),
        exhausted_last=True,
    )
    path = exclude(tmp_path, SECRET)
    first = await run(fake, path, limit=20)
    assert len(first.shown) == 20
    assert first.more is True  # 5 hits follow on the page, not yet checked
    second = await run(fake, path, limit=20, next_part=mark_of(first))
    assert second.shown == ()
    assert second.more is False
    assert formatting.search_public_posts_text(second) == errors.no_more_public_posts("#starship")


async def test_limit_on_the_last_hit_of_an_exhausted_page_is_not_more() -> None:
    fake = fake_with()
    script(fake, (post(OPEN, 1), post(OPEN, 2)), exhausted_last=True)
    result = await run(fake, limit=2)
    assert result.more is False


# --- budget, waits, page cap ----------------------------------------------------------


async def test_budget_reached_with_results_gives_more_and_a_mark() -> None:
    clock = Clock()
    fake = fake_with()
    fake.on_posts_page = clock.ticker(6.0)
    script(fake, *[(post(OPEN, n),) for n in range(1, 11)])
    result = await run(fake, clock=clock)
    assert len(page_calls(fake)) == 3  # 6, 12, 18 s: checked before the fourth
    assert ids(result) == [1, 2, 3]
    assert result.more is True
    text = formatting.search_public_posts_text(result)
    assert re.search(r'\nMore results may exist; ask for the next part with "[^"]+"\.$', text)


async def test_budget_reached_without_results_gives_the_in_time_text(tmp_path: Path) -> None:
    clock = Clock()
    fake = fake_with()
    fake.on_posts_page = clock.ticker(20.0)
    script(fake, (post(SECRET, 1),), (post(OPEN, 2),))
    result = await run(fake, exclude(tmp_path, SECRET), clock=clock)
    assert len(page_calls(fake)) == 1
    assert result.shown == ()
    assert result.more is True
    text = formatting.search_public_posts_text(result)
    found = re.fullmatch(
        r'No public posts with #starship found in time; ask for the next part with "([^"]+)"\.',
        text,
    )
    assert found is not None
    data = marks.unseal(marks.parse(found.group(1), "starship"), SESSION)
    assert data.skip == 0 and data.rate == 1  # the second page, nothing of it consumed
    # the mark continues at the second page and consumes nothing of it
    fake.on_posts_page = None
    again = await run(fake, exclude(tmp_path, SECRET), next_part=mark_of(result))
    assert ids(again) == [2]


async def test_flood_waits_are_not_counted_against_the_budget() -> None:
    clock = Clock()

    async def sleep(seconds: float) -> None:
        clock.now += seconds

    fake = fake_with()
    fake.on_posts_page = clock.ticker(1.0)
    fake.sequences["search_posts_page"] = [errors.FloodWait(40), None, None]
    script(fake, (post(OPEN, 1),), (post(OPEN, 2),), (post(OPEN, 3),), exhausted_last=True)
    waiter = FloodWaiter(sleep, lambda _t: None)
    result = await run(fake, clock=clock, waiter=waiter)
    assert ids(result) == [1, 2, 3]
    assert result.more is False
    assert waiter.waited == 40


async def test_page_cap_stops_at_30_pages() -> None:
    fake = fake_with()
    script(fake, *[(post(OPEN, n),) for n in range(100)])
    result = await run(fake, limit=50)
    assert len(page_calls(fake)) == service.MAX_PAGES == 30
    assert len(result.shown) == 30
    assert result.more is True


# --- no-progress guards ----------------------------------------------------------------


async def test_a_page_without_a_next_cursor_ends_the_search_and_never_asks_page_one_again() -> None:
    fake = fake_with()
    fake.posts_pages[None] = PostsPage((post(OPEN, 1),), cur(1), False)
    fake.posts_pages[cur(1)] = PostsPage((post(OPEN, 2),), None, False)  # no cursor, not exhausted
    result = await run(fake)
    assert ids(result) == [1, 2]
    assert result.more is False
    assert len(page_calls(fake)) == 2


async def test_a_page_of_only_seen_hits_ends_the_search() -> None:
    fake = fake_with()
    same = (post(OPEN, 1), post(OPEN, 2))
    script(fake, *[same for _ in range(40)])
    result = await run(fake)
    assert ids(result) == [1, 2]
    assert len(page_calls(fake)) == 2


async def test_an_unchanged_cursor_ends_the_search() -> None:
    fake = fake_with()
    fake.posts_pages[None] = PostsPage((post(OPEN, 1),), cur(1), False)
    fake.posts_pages[cur(1)] = PostsPage((post(OPEN, 2),), cur(1), False)
    result = await run(fake)
    assert ids(result) == [1, 2]
    assert len(page_calls(fake)) == 2


async def test_session_ended_clears_the_session() -> None:
    fake = fake_with()
    fake.errors["search_posts_page"] = SessionEnded("SessionEnded")
    with pytest.raises(SignInInvalid):
        await run(fake)
    assert secrets_store.load() is None or secrets_store.load().session is None  # type: ignore[union-attr]


# --- next part -------------------------------------------------------------------------


async def test_the_next_part_repeats_no_shown_result_and_asks_the_page_start() -> None:
    fake = fake_with()
    script(
        fake,
        tuple(post(OPEN, n) for n in range(1, 6)),
        tuple(post(OPEN, n) for n in range(6, 11)),
        exhausted_last=True,
    )
    first = await run(fake, limit=3)
    assert ids(first) == [1, 2, 3]
    assert first.more is True
    second = await run(fake, limit=3, next_part=mark_of(first))
    assert ids(second) == [4, 5, 6]  # skip of 3 applied on the re-requested first page
    assert page_calls(fake)[-2][1] is None  # re-requested the page start, not cursor 1
    third = await run(fake, limit=10, next_part=mark_of(second))
    assert ids(third) == [7, 8, 9, 10]
    assert third.more is False
    assert set(ids(first)).isdisjoint(ids(second))


async def test_a_mark_after_a_full_page_resumes_at_the_next_page() -> None:
    fake = fake_with()
    script(fake, (post(OPEN, 1), post(OPEN, 2)), (post(OPEN, 3),), exhausted_last=True)
    first = await run(fake, limit=2)
    assert ids(first) == [1, 2]
    assert first.more is True  # the page has a next cursor
    second = await run(fake, next_part=mark_of(first))
    assert ids(second) == [3]


async def test_the_cap_case_puts_the_mark_after_the_last_shown_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(formatting, "MAX_ANSWER", 700)
    fake = fake_with()
    script(fake, tuple(post(OPEN, n) for n in range(1, 8)), exhausted_last=True)
    result = await run(fake, limit=7)
    assert result.more is False
    text = formatting.search_public_posts_text(result)
    shown = len(re.findall(r"^In: ", text, flags=re.MULTILINE))
    assert 0 < shown < 7
    mark = re.search(r'with "([^"]+)"\.$', text)
    assert mark is not None
    cont = await run(fake, limit=7, next_part=mark.group(1))
    assert ids(cont)[0] == shown + 1


# --- mark texts ---------------------------------------------------------------------------


async def test_a_mark_for_another_hashtag_is_refused_before_sign_in() -> None:
    secrets_store.clear_session()
    other = marks.seal(marks.MarkData("other", 0, 0, 0), SESSION)
    with pytest.raises(InvalidInput) as info:
        await run(fake_with(), next_part=other)
    assert info.value.text == errors.MARK_OTHER_SEARCH


async def test_a_garbage_mark_is_refused_before_sign_in() -> None:
    secrets_store.clear_session()
    with pytest.raises(InvalidInput) as info:
        await run(fake_with(), next_part="!!not a mark!!")
    assert info.value.text == errors.MARK_INVALID


async def test_a_mark_sealed_under_another_session_is_not_valid_after_sign_in() -> None:
    forged = marks.seal(marks.MarkData("starship", 0, 0, 0), "another-session")
    fake = fake_with()
    with pytest.raises(InvalidInput) as info:
        await run(fake, next_part=forged)
    assert info.value.text == errors.MARK_INVALID
    assert page_calls(fake) == []


async def test_offset_peer_expired_gives_the_no_longer_valid_text() -> None:
    fake = fake_with()
    script(fake, (post(OPEN, 1), post(OPEN, 2)), (post(OPEN, 3),), exhausted_last=True)
    first = await run(fake, limit=1)
    fake.errors["search_posts_page"] = errors.NextPartExpired("OffsetPeerIdInvalid")
    with pytest.raises(errors.NextPartExpired) as info:
        await run(fake, next_part=mark_of(first))
    assert errors.mcp_message_for(info.value) == errors.MARK_NO_LONGER_VALID


class RejectsCursorTelegram(FakeTelegram):
    """Telegram refuses every page that starts from a cursor (the first page is fine)."""

    async def search_posts_page(
        self, hashtag: str, *, cursor: PostsCursor | None, limit: int
    ) -> PostsPage:
        if cursor is not None:
            self._record("search_posts_page", hashtag, cursor, limit)
            raise errors.NextPartExpired("OffsetPeerIdInvalid")
        return await super().search_posts_page(hashtag, cursor=cursor, limit=limit)


async def test_a_later_page_refused_without_a_mark_keeps_the_first_pages_results() -> None:
    fake = RejectsCursorTelegram()
    fake.dialogs = []
    script(fake, (post(OPEN, 1),), (post(OPEN, 2),), exhausted_last=True)
    result = await run(fake)
    assert [s.message.id for s in result.shown] == [1]
    assert result.more is False
    text = formatting.search_public_posts_text(result)
    assert "no longer valid" not in text and "ask for the next part" not in text


async def test_the_first_page_refused_with_a_mark_gives_the_no_longer_valid_text() -> None:
    fake = fake_with()
    script(fake, (post(OPEN, 1),), (post(OPEN, 2), post(OPEN, 3)), exhausted_last=True)
    first = await run(fake, limit=2)  # the mark starts at page 2 (a cursor)
    rejecting = RejectsCursorTelegram()
    rejecting.dialogs = []
    with pytest.raises(errors.NextPartExpired) as info:
        await run(rejecting, next_part=mark_of(first))
    assert errors.mcp_message_for(info.value) == errors.MARK_NO_LONGER_VALID


def test_the_texts_are_word_for_word() -> None:
    assert (
        errors.more_public_posts("M") == 'More results may exist; ask for the next part with "M".'
    )
    assert (
        errors.no_public_posts_in_time("#x", "M")
        == 'No public posts with #x found in time; ask for the next part with "M".'
    )
    assert errors.no_more_public_posts("#x") == "No more public posts with #x were found."
    assert (
        errors.MARK_OTHER_SEARCH
        == "This next-part mark belongs to another search; start the search again without it."
    )
    assert (
        errors.MARK_INVALID
        == "This next-part mark is not valid; start the search again without it."
    )


async def test_the_first_search_with_nothing_keeps_the_plain_no_match_text() -> None:
    result = await run(fake_with())
    assert formatting.search_public_posts_text(result) == errors.no_public_posts("#starship")


# --- the tool --------------------------------------------------------------------------------


async def test_the_tool_takes_next_part_and_the_mark_hides_the_chat_number() -> None:
    fake = fake_with()
    script(fake, (post(SECRET, 1), post(OPEN, 2)), (post(OPEN, 3),), exhausted_last=True)
    server = build_server(lambda _creds: fake, no_sleep)
    first = await server.call_tool("search_public_posts", {"hashtag": "starship", "limit": 1})
    text = _text(first)
    found = re.search(r'with "([^"]+)"\.$', text)
    assert found is not None
    assert str(abs(SECRET.chat_id)) not in found.group(1)
    nxt = await server.call_tool(
        "search_public_posts", {"hashtag": "starship", "next_part": found.group(1)}
    )
    assert "#3" in _text(nxt)


def _text(result: object) -> str:
    if isinstance(result, CallToolResult):
        return "".join(getattr(c, "text", "") for c in result.content)
    if isinstance(result, str):
        return result
    return str(result)
