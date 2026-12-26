"""Telethon contract of spec 042: the requests of the search by type, against a real
`TelegramClient` whose `__call__` records and answers. Nothing connects.

@spec: 042-search-by-type
@regression
"""

import ast
import datetime
from pathlib import Path
from typing import Any

import pytest
from telethon import TelegramClient, errors
from telethon.sessions import StringSession
from telethon.tl import functions, types

from tg_reader.access import Access, parse
from tg_reader.errors import ContentRefused
from tg_reader.telegram import reader as reader_module
from tg_reader.telegram.models import ChatInfo, ChatKind, Content
from tg_reader.telegram.reader import TelethonReader

T0 = datetime.datetime(2026, 12, 24, 12, 0, tzinfo=datetime.UTC)
GROUP = ChatInfo(-1000000000037, ChatKind.SUPERGROUP, "Book Circle Test", None, False)
PERSON = ChatInfo(3701, ChatKind.PERSON, "Maria Test", None, False)
GROUP_PEER = types.InputPeerChannel(37, 1)
PERSON_PEER = types.InputPeerUser(3701, 2)
FILTERS = {
    Content.LINKS: types.InputMessagesFilterUrl,
    Content.FILES: types.InputMessagesFilterDocument,
    Content.PHOTOS: types.InputMessagesFilterPhotos,
    Content.VOICE: types.InputMessagesFilterRoundVoice,  # spec 057
}


class Stub(TelegramClient):  # type: ignore[misc]
    def __init__(self, answer: list[Any], refuse: Any = None) -> None:
        super().__init__(StringSession(), 1, "0" * 32)
        self.answer = answer
        self.refuse = refuse
        self.requests: list[Any] = []

    async def __call__(
        self, request: Any, ordered: bool = False, flood_sleep_threshold: Any = None
    ) -> Any:
        self.requests.append(request)
        if self.refuse is not None:
            raise self.refuse(request=request)
        return types.messages.ChannelMessages(
            pts=1, count=len(self.answer), messages=self.answer, topics=[], chats=[], users=[]
        )


def _in_group(number: int, sender: int) -> types.Message:
    return types.Message(
        id=number,
        peer_id=types.PeerChannel(37),
        from_id=types.PeerUser(sender),
        date=_message(number).date,
        message=f"text {number}",
    )


def _message(number: int, sender: int | None = None) -> types.Message:
    return types.Message(
        id=number,
        peer_id=types.PeerUser(3701) if sender else types.PeerChannel(37),
        from_id=types.PeerUser(sender) if sender else None,
        date=T0 - datetime.timedelta(minutes=200 - number),
        message=f"text {number}",
    )


def _reader(client: Stub) -> TelethonReader:
    reader = TelethonReader(client)
    reader._peers.update(
        {GROUP.chat_id: GROUP_PEER, PERSON.chat_id: PERSON_PEER, 5: types.InputPeerUser(5, 3)}
    )
    return reader


async def _page(
    client: Stub, chat: ChatInfo = GROUP, content: Content = Content.FILES, **kwargs: Any
) -> Any:
    args: dict[str, Any] = {
        "words": None, "sender": None, "offset_id": 0, "min_date": None, "max_date": None
    } | kwargs  # fmt: skip
    readable = Access(parse("")).check(chat)
    return await _reader(client).content_page(readable, content=content, **args)


@pytest.mark.parametrize("content", list(Content))
async def test_one_search_with_every_field(content: Content) -> None:
    client = Stub([_in_group(40, 5), _in_group(3, 5)])
    page = await _page(
        client, content=content, words="budget", sender=5, offset_id=50,
        min_date=T0, max_date=T0,
    )  # fmt: skip
    [request] = client.requests
    assert type(request) is functions.messages.SearchRequest
    assert type(request.filter) is FILTERS[content]
    assert (request.peer, request.q, request.offset_id, request.limit) == (
        GROUP_PEER, "budget", 50, 100,
    )  # fmt: skip
    assert (request.min_date, request.max_date, request.add_offset) == (T0, T0, 0)
    assert (request.max_id, request.min_id, request.hash) == (0, 0, 0)
    assert request.from_id is None  # spec 042: never sent
    assert (request.top_msg_id, request.saved_peer_id) == (None, None)
    assert [m.id for m in page.messages] == [40, 3]
    assert page.next_offset_id is None
    assert page.oldest == _message(3).date


async def test_a_group_filters_the_sender_here_over_pages() -> None:
    answer = [_in_group(n, 5 if n % 40 == 0 else 77) for n in range(200, 100, -1)]
    client = Stub(answer)
    page = await _page(client, sender=5)
    assert client.requests[0].from_id is None
    assert [m.id for m in page.messages] == [200, 160, 120]
    assert (page.next_offset_id, page.oldest) == (101, _message(101).date)
    client.answer = [_in_group(90, 5), _in_group(80, 77)]
    page = await _page(client, sender=5, offset_id=101)
    assert [m.id for m in page.messages] == [90]
    assert page.next_offset_id is None
    assert [r.from_id for r in client.requests] == [None, None]


async def test_a_sender_without_a_peer_is_no_error() -> None:
    page = await _page(Stub([_in_group(9, 999)]), sender=999)
    assert [m.id for m in page.messages] == [9]


async def test_one_to_one_chat_filters_the_sender_here() -> None:
    client = Stub([_message(9, sender=3701), _message(8, sender=77)])
    page = await _page(client, PERSON, sender=PERSON.chat_id)
    assert client.requests[0].from_id is None
    assert [m.id for m in page.messages] == [9]
    assert page.oldest == _message(8).date


async def test_full_page_continues_past_an_empty_message() -> None:
    answer: list[Any] = [_message(n) for n in range(200, 101, -1)]
    answer.append(types.MessageEmpty(id=101, peer_id=types.PeerChannel(37)))
    page = await _page(Stub(answer))
    assert len(page.messages) == 99
    assert page.next_offset_id == 101


@pytest.mark.parametrize("refusal", [errors.InputFilterInvalidError, errors.SearchQueryEmptyError])
async def test_a_refused_search_says_so(refusal: Any) -> None:
    with pytest.raises(ContentRefused):
        await _page(Stub([], refuse=refusal))


def test_the_filter_helper_builds_only_the_approved_filters() -> None:
    tree = ast.parse(Path(reader_module.__file__).read_text(encoding="utf-8"))
    [helper] = [
        n for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "_content_filter"
    ]  # fmt: skip
    built = {
        n.func.attr
        for n in ast.walk(helper)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
    }
    assert built == {
        "InputMessagesFilterEmpty",
        "InputMessagesFilterUrl",
        "InputMessagesFilterDocument",
        "InputMessagesFilterPhotos",
        "InputMessagesFilterRoundVoice",  # spec 057
    }


async def _global(client: Stub, content: Content | None) -> Any:
    return await _reader(client).search_global_page(
        "", chat_type=None, min_date=None, max_date=None, cursor=None, limit=20, content=content
    )


@pytest.mark.parametrize("content", [*Content, None])
async def test_the_all_chats_search_sends_the_filter(content: Content | None) -> None:
    client = Stub([])
    await _global(client, content)
    [request] = client.requests
    assert type(request) is functions.messages.SearchGlobalRequest
    expected = types.InputMessagesFilterEmpty if content is None else FILTERS[content]
    assert type(request.filter) is expected
    assert request.q == ""


@pytest.mark.parametrize("refusal", [errors.InputFilterInvalidError, errors.SearchQueryEmptyError])
async def test_a_refused_all_chats_search(refusal: Any) -> None:
    with pytest.raises(ContentRefused):
        await _global(Stub([], refuse=refusal), Content.FILES)
    with pytest.raises(Exception) as caught:
        await _global(Stub([], refuse=refusal), None)
    assert not isinstance(caught.value, ContentRefused)


def _voice_note(number: int) -> types.Message:
    document = types.Document(
        id=number,
        access_hash=1,
        file_reference=b"r",
        date=T0,
        mime_type="audio/ogg",
        size=4321,
        dc_id=1,
        attributes=[types.DocumentAttributeAudio(duration=42, voice=True)],
    )
    return types.Message(
        id=number,
        peer_id=types.PeerChannel(37),
        from_id=types.PeerUser(5),
        date=T0,
        message="",
        media=types.MessageMediaDocument(document=document),
    )


async def test_a_voice_page_gives_the_facts_and_remembers_the_messages() -> None:
    """Spec 057: no history request per message, and `fetch_file` can follow."""
    client = Stub([_voice_note(9)])
    reader = _reader(client)
    readable = Access(parse("")).check(GROUP)
    page = await reader.content_page(
        readable, content=Content.VOICE, words=None, sender=None,
        offset_id=0, min_date=None, max_date=None,
    )  # fmt: skip
    [facts] = page.facts
    assert (facts.message.id, facts.speech, facts.duration, facts.speech_size) == (
        9, "voice", 42, 4321,
    )  # fmt: skip
    assert reader._loaded(readable, 9).id == 9
