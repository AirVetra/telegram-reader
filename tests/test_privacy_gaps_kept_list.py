"""Spec 056, gap 1: the chat list is kept for a minute; an upgrade in that minute is learned by
asking Telegram again about the excluded basic groups. Synthetic names only."""

import asyncio
from typing import Any

import pytest
from readable_world import NOW
from telethon import errors as telethon_errors
from telethon.tl import functions, types
from telethon.tl.custom import Message as CustomMessage
from test_upgraded_groups import NEW, NEW_NUMBER, OLD, ask, asked_numbers, server_for
from whole_review_world import (
    Telegram,
    exclude,
    group,
    marked,
    supergroup,
    text_message,
    upgraded_group,
)

from tg_reader import access, errors

OTHER, NEWS = 30, 40
OTHER_NUMBER, NEWS_NUMBER = marked(OTHER), marked(NEWS)
LINE = f"-{OLD}\n"
REFUSED = "This chat is excluded by the owner"


class World:
    """An excluded basic group "Family Test" and two chats around it. `upgrade()` makes the
    group a supergroup, as Telegram does while the reader still keeps its chat list."""

    def __init__(self, *, old_listed: bool = True, member: bool = False) -> None:
        self.old_listed = old_listed
        self.member = member
        self.new = supergroup(NEW, username="familytest")
        news = supergroup(NEWS, "News Test", megagroup=False, broadcast=True)
        other = supergroup(OTHER, "Garden Test")
        self.around = [news, other]
        hit = text_message(2, self.new, "private text #garden")
        post = CustomMessage(
            id=5,
            peer_id=types.PeerChannel(NEWS),
            date=NOW,
            message="post text",
            post=True,
            replies=types.MessageReplies(replies=1, replies_pts=1, comments=True, channel_id=NEW),
        )
        said = CustomMessage(
            id=1,
            peer_id=types.PeerChannel(OTHER),
            date=NOW,
            message="said as the group",
            from_id=types.PeerChannel(NEW),
            entities=[
                types.MessageEntityTextUrl(0, 4, "https://t.me/c/20/2"),
                types.MessageEntityTextUrl(5, 2, "https://t.me/familytest/2"),
            ],
        )
        forwarded = text_message(2, other, "passed on")
        forwarded.fwd_from = types.MessageFwdHeader(date=NOW, from_id=types.PeerChannel(NEW))
        self.telegram = Telegram(
            ([group(OLD)] if old_listed else []) + self.around,
            {OTHER_NUMBER: [forwarded, said], NEWS_NUMBER: [post], NEW_NUMBER: [hit]},
        )
        self.telegram.groups[OLD] = group(OLD)
        comment = text_message(2, self.new, "private comment")

        def answer(request: Any) -> Any:
            new = self.new
            if isinstance(request, functions.contacts.ResolveUsernameRequest):
                return types.contacts.ResolvedPeer(types.PeerChannel(NEW), [new], [])
            if isinstance(request, functions.channels.SearchPostsRequest):
                return types.messages.Messages(messages=[hit], chats=[new], users=[], topics=[])
            if isinstance(request, functions.messages.GetRepliesRequest):
                left = supergroup(NEW, left=not self.member)
                return types.messages.Messages(
                    messages=[comment], chats=[left, news], users=[], topics=[]
                )
            if isinstance(request, functions.messages.SearchGlobalRequest):
                return types.messages.Messages(
                    messages=[said], chats=[other, new], users=[], topics=[]
                )
            return None

        self.telegram.answer = answer
        self.server = server_for(self.telegram)

    def upgrade(self) -> None:
        listed = [self.new] if self.member else []
        self.telegram.chats[:] = [*listed, *self.around]
        self.telegram.groups[OLD] = upgraded_group(OLD, NEW)

    async def ask(self, tool: str, **arguments: Any) -> str:
        return await ask(self.server, tool, **arguments)

    async def prime(self) -> None:
        """One call, so that the list is kept."""
        await self.ask("find_chats", text="Garden")
        self.telegram.requests.clear()
        self.telegram.client.iter_dialogs.reset_mock()

    def list_reads(self) -> int:
        """How many times the chat list was read since `prime` (one read is two passes)."""
        return int(self.telegram.client.iter_dialogs.call_count) // 2


def review_mode() -> None:
    path = access.opened_path(access.default_path())
    assert path is not None
    path.write_text("mode: review\n", encoding="utf-8")


@pytest.fixture(params=["open", "review"])
def mode(request: pytest.FixtureRequest) -> str:
    if request.param == "review":
        review_mode()
    return str(request.param)


BY_NAME = [
    ("read_messages", {"chat": "@familytest"}, "private text", REFUSED),
    ("search_chat", {"chat": "@familytest", "words": "private"}, "private text", REFUSED),
    ("find_chats", {"text": "@familytest"}, "Family Test", "No chat matches"),
    (
        "search_public_posts",
        {"hashtag": "#garden"},
        "private text",
        "No public posts with #garden",
    ),
    (
        "read_replies",
        {"chat": NEWS_NUMBER, "message": 5},
        "private comment",
        "are in a chat that is excluded or not open",
    ),
    ("read_messages", {"chat": OTHER_NUMBER}, "Family Test", "forwarded from a hidden sender"),
    ("people_counts", {"chat": OTHER_NUMBER, "since_hours": 8760}, "Family Test", "hidden"),
    ("search_all_chats", {"words": "said"}, "Family Test", "a hidden sender"),
]


@pytest.mark.parametrize("old_listed", [True, False], ids=["old_listed", "old_not_listed"])
@pytest.mark.parametrize(("tool", "arguments", "secret", "expected"), BY_NAME)
async def test_the_next_call_after_an_upgrade_hides_the_new_group(
    mode: str,
    old_listed: bool,
    tool: str,
    arguments: dict[str, Any],
    secret: str,
    expected: str,
) -> None:
    """AC-1, AC-2."""
    exclude(LINE)
    world = World(old_listed=old_listed)
    await world.prime()
    world.upgrade()

    answer = await world.ask(tool, **arguments)

    assert secret not in answer
    assert expected in answer


async def test_the_number_links_and_sender_lines_are_hidden(mode: str) -> None:
    """AC-1."""
    exclude(LINE)
    world = World()
    await world.prime()
    world.upgrade()

    answer = await world.ask("read_messages", chat=OTHER_NUMBER)

    assert "Hidden link: a hidden chat (under: said)" in answer
    assert "t.me/c/20" not in answer
    assert "a hidden sender" in answer and "Family Test" not in answer


# --- what a call on a kept list sends (AC-4) ---


@pytest.mark.parametrize("line", ["", "-30\n", "-1000000000099\n", "7\n"])
async def test_without_an_excluded_basic_group_a_kept_list_call_sends_nothing_more(
    line: str,
) -> None:
    exclude(line)
    world = World()
    await world.prime()

    await world.ask("read_messages", chat=NEWS_NUMBER)

    assert [type(r).__name__ for r in world.telegram.requests] == ["GetHistoryRequest"]
    assert world.list_reads() == 0


async def test_with_one_each_kept_list_call_sends_one_request_more() -> None:
    exclude(LINE)
    world = World()
    await world.prime()

    await world.ask("read_messages", chat=NEWS_NUMBER)
    await world.ask("read_messages", chat=NEWS_NUMBER)

    assert [type(r).__name__ for r in world.telegram.requests] == [
        "GetChatsRequest",
        "GetHistoryRequest",
    ] * 2
    assert asked_numbers(world.telegram) == [[OLD], [OLD]]
    assert world.list_reads() == 0


async def test_an_unexplained_number_is_not_asked_again() -> None:
    exclude("-12\n")
    world = World()
    await world.prime()  # -12 was asked here: no such group

    await world.ask("read_messages", chat=NEWS_NUMBER)

    assert asked_numbers(world.telegram) == []


async def test_a_learned_upgrade_is_not_asked_again() -> None:
    exclude(LINE)
    world = World()
    await world.prime()
    world.upgrade()
    await world.ask("read_messages", chat=NEWS_NUMBER)
    world.telegram.requests.clear()

    await world.ask("read_messages", chat=NEWS_NUMBER)

    assert asked_numbers(world.telegram) == []


async def test_an_upgrade_that_the_chat_list_showed_is_not_asked() -> None:
    exclude(LINE)
    world = World(member=True)
    world.upgrade()
    world.telegram.chats.insert(0, upgraded_group(OLD, NEW))
    await world.prime()

    await world.ask("read_messages", chat=NEWS_NUMBER)

    assert asked_numbers(world.telegram) == []


# --- a failed request on a kept list (AC-5) ---


@pytest.mark.parametrize(
    ("failure", "text"),
    [
        (telethon_errors.ChatForbiddenError(None), errors.UPGRADE_CHECK_FAILED),
        (
            ConnectionError(),
            "Could not reach Telegram. Check the internet connection and try again.",
        ),
    ],
    ids=["refused", "offline"],
)
async def test_a_failed_request_on_a_kept_list_reads_nothing(
    failure: BaseException, text: str
) -> None:
    exclude(LINE)
    world = World()
    await world.prime()
    world.telegram.groups[OLD] = failure

    first = await world.ask("read_messages", chat=NEWS_NUMBER)
    world.telegram.groups[OLD] = group(OLD)
    second = await world.ask("read_messages", chat=NEWS_NUMBER)

    assert first == text
    assert "post text" in second
    assert asked_numbers(world.telegram) == [[OLD], [OLD]]


# --- the list is read again after a newly learned upgrade (AC-3) ---

LINK_HIDDEN = "Hidden link: a hidden chat (under: as)"


def yielding(world: World) -> None:
    """Telegram takes a moment for each request and list pass, so parallel calls interleave."""
    telegram = world.telegram

    async def request(sent: Any) -> Any:
        await asyncio.sleep(0)
        return await telegram._request(sent)

    async def passes(**kwargs: Any) -> Any:
        await asyncio.sleep(0.01)
        async for dialog in telegram._iter_dialogs(**kwargs):
            yield dialog

    telegram.client.side_effect = request
    telegram.client.iter_dialogs.side_effect = passes


async def test_a_link_by_the_name_of_the_new_group_is_hidden_in_the_same_call(mode: str) -> None:
    """AC-3: the owner is a member, so the new list holds the @name."""
    exclude(LINE)
    world = World(member=True)
    await world.prime()
    world.upgrade()

    answer = await world.ask("read_messages", chat=OTHER_NUMBER)

    assert LINK_HIDDEN in answer and "familytest" not in answer
    assert world.list_reads() == 1


@pytest.mark.parametrize("member", [True, False], ids=["member", "not_member"])
async def test_one_upgrade_costs_one_list_read(member: bool) -> None:
    exclude(LINE)
    world = World(member=member)
    await world.prime()
    world.upgrade()

    for _ in range(3):
        await world.ask("read_messages", chat=NEWS_NUMBER)

    assert world.list_reads() == 1
    # the kept list asked once; the new list asked no more: the upgrade is carried over
    assert asked_numbers(world.telegram) == [[OLD]]


async def test_an_old_group_that_the_new_list_still_shows_as_live_stays_excluded() -> None:
    """Telegram's list may be late: the upgrade learned before is not forgotten, and the
    list is not read again and again."""
    exclude(LINE)
    world = World()
    await world.prime()
    world.telegram.groups[OLD] = upgraded_group(OLD, NEW)  # the list does not change

    first = await world.ask("read_messages", chat="@familytest")
    second = await world.ask("read_messages", chat="@familytest")

    assert REFUSED in first and REFUSED in second
    assert world.list_reads() == 1


async def test_a_new_group_that_the_kept_list_shows_costs_no_list_read() -> None:
    exclude(LINE)
    world = World(member=True)
    world.telegram.chats[:] = [group(OLD), world.new, *world.around]
    await world.prime()
    world.telegram.groups[OLD] = upgraded_group(OLD, NEW)

    answer = await world.ask("read_messages", chat=NEW_NUMBER)

    assert REFUSED in answer
    assert world.list_reads() == 0


@pytest.mark.parametrize("member", [True, False], ids=["member", "not_member"])
async def test_parallel_calls_read_the_list_once(mode: str, member: bool) -> None:
    exclude(LINE)
    world = World(member=member)
    await world.prime()
    world.upgrade()
    yielding(world)

    answers = await asyncio.gather(
        *(world.ask("read_messages", chat=OTHER_NUMBER) for _ in range(6))
    )

    assert world.list_reads() == 1
    for answer in answers:
        assert "Family Test" not in answer and "a hidden sender" in answer
        assert (LINK_HIDDEN in answer) is member


async def test_a_failed_second_read_reads_nothing_and_the_next_call_reads_again() -> None:
    exclude(LINE)
    world = World(member=True)
    await world.prime()
    world.upgrade()

    def refused(**_: Any) -> Any:
        raise ConnectionError

    world.telegram.client.iter_dialogs.side_effect = refused
    first = await world.ask("read_messages", chat=OTHER_NUMBER)
    history = world.telegram.asked("GetHistoryRequest")
    world.telegram.client.iter_dialogs.side_effect = world.telegram._iter_dialogs
    second = await world.ask("read_messages", chat=OTHER_NUMBER)

    assert first == "Could not reach Telegram. Check the internet connection and try again."
    assert history == 0
    assert LINK_HIDDEN in second and "familytest" not in second


async def test_parallel_calls_with_a_failed_second_read_read_nothing() -> None:
    exclude(LINE)
    world = World(member=True)
    await world.prime()
    world.upgrade()
    yielding(world)

    def refused(**_: Any) -> Any:
        raise ConnectionError

    world.telegram.client.iter_dialogs.side_effect = refused

    answers = await asyncio.gather(
        *(world.ask("read_messages", chat=OTHER_NUMBER) for _ in range(4))
    )

    assert all("Could not reach Telegram" in answer for answer in answers)
    assert world.telegram.asked("GetHistoryRequest") == 0


async def test_the_list_read_of_review_mode_keeps_the_learned_upgrade() -> None:
    """Review mode reads the list again for an unknown @name; that entry must know the upgrade
    too, or the next call would ask and read once more."""
    review_mode()
    exclude(LINE)
    world = World()
    await world.prime()
    world.upgrade()

    await world.ask("read_messages", chat=NEWS_NUMBER)  # learns the upgrade: one list read
    named = await world.ask("read_messages", chat="@familytest")  # review mode reads it again
    await world.ask("read_messages", chat=NEWS_NUMBER)

    assert REFUSED in named
    assert world.list_reads() == 2
    assert asked_numbers(world.telegram) == [[OLD]]
