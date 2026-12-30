"""Reader units for spec 024: `list_saved_tags` and `search_tagged` (technical spec 2.3).

The Telethon client is a stub that records each request and answers with Telethon objects
built offline. No network, synthetic tags only.
"""

import datetime
from typing import Any
from unittest.mock import MagicMock

import pytest
from telethon import errors
from telethon.tl import functions, types

from tg_reader.access import Access, Readable, parse
from tg_reader.errors import TagsNeedPremium
from tg_reader.telegram.models import ChatInfo, ChatKind, MessagePage, SavedTag
from tg_reader.telegram.reader import MAX_TAG_PAGES, TelethonReader, _tag_labels


class _StubClient:
    """Records every request; answers with `answer`, or raises it when it is an exception."""

    def __init__(self, answer: object) -> None:
        self.answer = answer
        self.requests: list[Any] = []

    async def __call__(self, request: Any) -> object:
        self.requests.append(request)
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


def _tags(*tags: types.SavedReactionTag) -> types.messages.SavedReactionTags:
    return types.messages.SavedReactionTags(tags=list(tags), hash=42)


async def test_tags_map_keys_titles_and_counts_in_telegram_order() -> None:
    client = _StubClient(
        _tags(
            types.SavedReactionTag(types.ReactionEmoji("⭐"), count=2, title="Read later"),
            types.SavedReactionTag(
                types.ReactionCustomEmoji(5001), count=1, title="Client Project X"
            ),
            types.SavedReactionTag(types.ReactionEmoji("🔥"), count=0),
        )
    )
    found = await TelethonReader(client).list_saved_tags()
    assert found == (
        SavedTag(key="e:⭐", emoji="⭐", title="Read later", count=2),
        SavedTag(key="c:5001", emoji=None, title="Client Project X", count=1),
        SavedTag(key="e:🔥", emoji="🔥", title=None, count=0),
    )


async def test_tags_request_is_hash_zero_without_peer_and_nothing_else() -> None:
    client = _StubClient(_tags())
    assert await TelethonReader(client).list_saved_tags() == ()
    assert len(client.requests) == 1
    request = client.requests[0]
    assert type(request) is functions.messages.GetSavedReactionTagsRequest
    assert request.hash == 0
    assert request.peer is None


async def test_tags_not_modified_gives_no_tags() -> None:
    client = _StubClient(types.messages.SavedReactionTagsNotModified())
    assert await TelethonReader(client).list_saved_tags() == ()


@pytest.mark.parametrize(
    "error",
    [
        errors.PremiumAccountRequiredError(request=None),
        errors.RPCError(request=None, message="PREMIUM_ACCOUNT_REQUIRED", code=403),
    ],
    ids=["premium-error-class", "rpc-error-message"],
)
async def test_tags_premium_refusal_becomes_tags_need_premium(error: Exception) -> None:
    client = _StubClient(error)
    with pytest.raises(TagsNeedPremium):
        await TelethonReader(client).list_saved_tags()
    assert [type(r) for r in client.requests] == [functions.messages.GetSavedReactionTagsRequest]


async def test_tags_other_rpc_error_is_not_premium() -> None:
    client = _StubClient(errors.RPCError(request=None, message="BOOM", code=500))
    with pytest.raises(Exception) as caught:
        await TelethonReader(client).list_saved_tags()
    assert not isinstance(caught.value, TagsNeedPremium)


# --- search_tagged -------------------------------------------------------------------------

NOW = datetime.datetime(2026, 12, 18, 12, 0, tzinfo=datetime.UTC)
OWNER = 777
SAVED = ChatInfo(OWNER, ChatKind.SAVED_MESSAGES, "Saved Messages", None, archived=False)
READ_LATER = SavedTag(key="e:⭐", emoji="⭐", title="Read later", count=2)
FIRE = SavedTag(key="e:🔥", emoji="🔥", title=None, count=1)
CLIENT_X = SavedTag(key="c:5001", emoji=None, title="Client Project X", count=1)
KNOWN = (READ_LATER, FIRE, CLIENT_X)
PINNED = {
    "peer",
    "q",
    "filter",
    "min_date",
    "max_date",
    "offset_id",
    "add_offset",
    "limit",
    "max_id",
    "min_id",
    "hash",
    "saved_reaction",
}


class _PagedClient:
    """Records every request; answers the scripted pages in order, then empty pages."""

    _self_id = OWNER  # read by Telethon's `_finish_init`

    def __init__(self, *pages: list[types.Message]) -> None:
        self.pages = list(pages)
        self.requests: list[Any] = []
        self.total = sum(len(page) for page in pages)

    def __getattr__(self, name: str) -> Any:
        # Other client attributes Telethon's `_finish_init` reads (the entity cache).
        return MagicMock()

    async def __call__(self, request: Any) -> object:
        self.requests.append(request)
        page = self.pages.pop(0) if self.pages else []
        if self.total > len(page):  # a part of a longer result, with Telegram's count
            return types.messages.MessagesSlice(
                count=self.total, messages=page, topics=[], chats=[], users=[]
            )
        return types.messages.Messages(messages=page, topics=[], chats=[], users=[])


def _readable() -> Readable:
    return Access(parse("")).check(SAVED)


def _msg(msg_id: int, minutes_ago: int, *reactions: object, text: str = "Note") -> types.Message:
    counts = [types.ReactionCount(reaction=r, count=1) for r in reactions]
    return types.Message(
        id=msg_id,
        peer_id=types.PeerUser(OWNER),
        date=NOW - datetime.timedelta(minutes=minutes_ago),
        message=text,
        reactions=types.MessageReactions(results=counts) if counts else None,
    )


def _star() -> types.ReactionEmoji:
    return types.ReactionEmoji("⭐")


def _reader(client: object) -> TelethonReader:
    reader = TelethonReader(client)  # type: ignore[arg-type]
    reader.load_peers({OWNER: types.InputPeerSelf()})
    return reader


async def _search(
    client: object,
    tag: SavedTag = READ_LATER,
    *,
    words: str | None = None,
    limit: int = 20,
    before: datetime.datetime | None = None,
) -> MessagePage:
    return await _reader(client).search_tagged(
        _readable(), tag, KNOWN, words=words, limit=limit, before=before
    )


def _full_page(first_id: int, first_minutes: int) -> list[types.Message]:
    return [_msg(first_id - i, first_minutes + i, _star()) for i in range(100)]


@pytest.mark.parametrize(
    ("tag", "expected"),
    [
        (READ_LATER, types.ReactionEmoji("⭐")),
        (CLIENT_X, types.ReactionCustomEmoji(5001)),
    ],
    ids=["emoji", "custom-emoji"],
)
async def test_search_request_carries_the_tag(tag: SavedTag, expected: object) -> None:
    client = _PagedClient([_msg(10, 5, _star())])
    await _search(client, tag, words="Pasta")
    assert len(client.requests) == 1
    request = client.requests[0]
    assert type(request) is functions.messages.SearchRequest
    assert request.saved_reaction == [expected]
    assert isinstance(request.peer, types.InputPeerSelf)
    assert request.q == "Pasta"
    assert isinstance(request.filter, types.InputMessagesFilterEmpty)
    assert (request.limit, request.offset_id, request.hash) == (100, 0, 0)
    assert request.from_id is None
    assert request.saved_peer_id is None


async def test_search_request_has_exactly_the_pinned_keywords() -> None:
    client = _PagedClient([])
    await _search(client)
    request = client.requests[0]
    assert {k for k, v in request.to_dict().items() if v is not None} - {"_"} <= PINNED
    assert request.q == ""
    assert request.max_date is None


async def test_paging_goes_by_offset_id_of_the_last_message() -> None:
    client = _PagedClient(_full_page(500, 1), [_msg(300, 200, _star())])
    page = await _search(client, limit=200)
    assert [r.offset_id for r in client.requests] == [0, 401]
    assert len(page.messages) == 101
    assert page.more is False
    assert page.scanned_until is None


async def test_before_skips_newer_messages_exactly() -> None:
    before = NOW - datetime.timedelta(minutes=10)
    client = _PagedClient([_msg(12, 5, _star()), _msg(11, 10, _star()), _msg(10, 11, _star())])
    page = await _search(client, before=before)
    assert [m.id for m in page.messages] == [10]
    assert client.requests[0].max_date == before


async def test_stops_at_the_page_cap_with_more_and_scanned_until() -> None:
    pages = [_full_page(10_000 - 100 * n, 1 + 100 * n) for n in range(MAX_TAG_PAGES + 2)]
    # Every message is newer than `before`: nothing is kept, the cap stops the scan.
    before = NOW - datetime.timedelta(days=30)
    client = _PagedClient(*pages)
    page = await _search(client, before=before)
    assert len(client.requests) == MAX_TAG_PAGES
    assert page == MessagePage((), True, pages[MAX_TAG_PAGES - 1][-1].date)


async def test_more_needs_the_extra_message() -> None:
    client = _PagedClient([_msg(12, 5, _star()), _msg(11, 6, _star())])
    page = await _search(client, limit=2)
    assert [m.id for m in page.messages] == [12, 11]
    assert page.more is False


async def test_reads_no_more_than_limit_plus_one() -> None:
    client = _PagedClient(_full_page(500, 1), _full_page(400, 101))
    page = await _search(client, limit=3)
    assert [m.id for m in page.messages] == [500, 499, 498]
    assert page.more is True
    assert page.scanned_until is None
    assert len(client.requests) == 1


async def test_messages_carry_their_tag_labels() -> None:
    client = _PagedClient([_msg(11, 5, types.ReactionEmoji("🔥"), _star(), text="Flight times")])
    page = await _search(client)
    assert page.messages[0].tags == ("⭐ Read later", "🔥")
    assert page.messages[0].text == "Flight times"


def test_tag_labels_known_unknown_and_several() -> None:
    msg = _msg(
        1,
        1,
        types.ReactionEmoji("🎉"),
        types.ReactionCustomEmoji(5001),
        types.ReactionCustomEmoji(9999),
        _star(),
    )
    assert _tag_labels(msg, KNOWN) == (
        "⭐ Read later",
        "[custom emoji] Client Project X",
        "🎉",
        "[custom emoji]",
    )
    assert _tag_labels(_msg(2, 1, _star()), KNOWN) == ("⭐ Read later",)
    assert _tag_labels(_msg(3, 1), KNOWN) == ()


@pytest.mark.parametrize(
    "error",
    [
        errors.PremiumAccountRequiredError(request=None),
        errors.RPCError(request=None, message="PREMIUM_ACCOUNT_REQUIRED", code=403),
    ],
    ids=["premium-error-class", "rpc-error-message"],
)
async def test_search_premium_refusal_becomes_tags_need_premium(error: Exception) -> None:
    client = _StubClient(error)
    with pytest.raises(TagsNeedPremium):
        await _search(client)
    assert [type(r) for r in client.requests] == [functions.messages.SearchRequest]


async def test_search_sends_no_other_request_class() -> None:
    client = _PagedClient(_full_page(500, 1), [_msg(300, 200, _star())])
    await _search(client, words="Pasta", limit=50)
    assert {type(r) for r in client.requests} == {functions.messages.SearchRequest}


@pytest.mark.parametrize(("minutes", "cut"), [((5, 6, 6), True), ((5, 6, 7), False)])
async def test_search_tagged_says_when_the_limit_cuts_a_second(
    minutes: tuple[int, int, int], cut: bool
) -> None:
    client = _PagedClient([_msg(30 - n, m, _star()) for n, m in enumerate(minutes)])

    page = await _search(client, limit=2)

    assert page.more
    assert page.not_shown_at == (NOW - datetime.timedelta(minutes=6) if cut else None)


async def test_the_page_cap_names_a_moment_when_its_last_message_is_empty() -> None:
    pages = [_full_page(10_000 - 100 * n, 1 + 100 * n) for n in range(MAX_TAG_PAGES + 1)]
    dated = pages[MAX_TAG_PAGES - 1][-2].date
    pages[MAX_TAG_PAGES - 1][-1] = types.MessageEmpty(
        id=pages[MAX_TAG_PAGES - 1][-1].id, peer_id=types.PeerUser(OWNER)
    )

    page = await _search(_PagedClient(*pages), words="Note", limit=2000)

    assert page.more
    assert page.scanned_until == dated
