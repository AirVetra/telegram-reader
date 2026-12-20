"""Telethon contract for spec 018 slice 3 (technical spec 2.4, 4.1): reading and searching one
forum topic.

`StubClient` is a real `TelegramClient` whose `__call__` records each request and answers it
from fixtures built offline. Nothing connects, nothing leaves the process. Synthetic names only.

@spec: 018-forum-topics
"""

import copy
import datetime
import logging
from typing import Any

import pytest
from telethon import TelegramClient, errors
from telethon.sessions import StringSession
from telethon.tl import functions, types

from tg_reader import service
from tg_reader.access import Access, Readable, parse
from tg_reader.errors import TgError
from tg_reader.telegram import reader as reader_module
from tg_reader.telegram.models import ChatInfo, ChatKind
from tg_reader.telegram.reader import TelethonReader

T0 = datetime.datetime(2026, 12, 18, 12, 0, tzinfo=datetime.UTC)
FORUM = ChatInfo(-1000000000007, ChatKind.SUPERGROUP, "Family Forum", None, False, forum=True)
ANNA = 5001
INPUT_PEERS = {FORUM.chat_id: types.InputPeerChannel(7, 1), ANNA: types.InputPeerUser(5001, 1)}
DROPPED = "dropped a message of another topic"


def _rpc(name: str) -> BaseException:
    return errors.rpc_message_to_error(types.RpcError(400, name), None)


class StubClient(TelegramClient):  # type: ignore[misc]
    def __init__(self) -> None:
        super().__init__(StringSession(), 1, "0" * 32)
        self.requests: list[Any] = []
        self.answers: list[list[Any]] = []  # message lists, one per request, in order
        self.first_error: BaseException | None = None  # raised by the first request only
        self.later_error: BaseException | None = None  # raised by the second request

    async def get_input_entity(self, peer: Any) -> Any:
        return peer

    async def __call__(
        self, request: Any, ordered: bool = False, flood_sleep_threshold: Any = None
    ) -> Any:
        self.requests.append(copy.copy(request))
        if len(self.requests) == 1 and self.first_error is not None:
            raise self.first_error
        if len(self.requests) == 2 and self.later_error is not None:
            raise self.later_error
        messages = self.answers.pop(0) if self.answers else []
        return types.messages.ChannelMessages(
            pts=1, count=len(messages), messages=messages, topics=[], chats=[], users=[]
        )


def _reader(client: StubClient) -> TelethonReader:
    reader = TelethonReader(client)
    reader._peers.update(INPUT_PEERS)  # type: ignore[attr-defined]
    return reader


def _readable() -> Readable:
    return Access(parse("")).check(FORUM)


def _msg(msg_id: int, topic: int | None, minutes: int = 0) -> types.Message:
    header = (
        None if topic is None else types.MessageReplyHeader(forum_topic=True, reply_to_msg_id=topic)
    )
    return types.Message(
        id=msg_id,
        peer_id=types.PeerChannel(7),
        date=T0 - datetime.timedelta(minutes=minutes),
        message="packing list",
        reply_to=header,
    )


async def _search(client: StubClient, **kw: Any) -> Any:
    args: dict[str, Any] = {
        "topic": 2,
        "words": "packing",
        "sender": None,
        "offset_id": 0,
        "max_date": None,
    }
    args.update(kw)
    return await _reader(client).search_topic_page(_readable(), **args)


# --- search_topic_page --------------------------------------------------------------------


async def test_search_topic_page_sends_top_msg_id() -> None:
    client = StubClient()
    client.answers = [[_msg(30, 2)]]
    before = T0 - datetime.timedelta(hours=1)
    page = await _search(client, offset_id=55, max_date=before)
    (request,) = client.requests
    assert isinstance(request, functions.messages.SearchRequest)
    assert request.top_msg_id == 2
    assert request.peer == INPUT_PEERS[FORUM.chat_id]
    assert request.q == "packing"
    assert isinstance(request.filter, types.InputMessagesFilterEmpty)
    assert (request.min_date, request.max_date) == (None, before)
    assert (request.offset_id, request.add_offset, request.limit) == (55, 0, 100)
    assert (request.max_id, request.min_id, request.hash) == (0, 0, 0)
    assert request.from_id is None
    assert request.saved_peer_id is None
    assert [m.id for m in page.messages] == [30]
    assert page.next_offset_id is None


async def test_search_topic_page_with_a_sender_and_no_words() -> None:
    client = StubClient()
    await _search(client, words=None, sender=ANNA)
    (request,) = client.requests
    assert request.q == ""
    assert request.from_id == INPUT_PEERS[ANNA]


async def test_search_topic_page_unknown_sender_sends_nothing() -> None:
    client = StubClient()
    with pytest.raises(TgError, match="SenderNotFound"):
        await _search(client, sender=999)
    assert client.requests == []


async def test_search_topic_page_full_page_gives_next_offset() -> None:
    client = StubClient()
    client.answers = [[_msg(500 - i, 2, i) for i in range(100)]]
    page = await _search(client)
    assert len(page.messages) == 100
    assert page.next_offset_id == 401


async def test_search_topic_page_drops_another_topic_and_logs_fixed_words(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = StubClient()
    client.answers = [[_msg(30, 2), _msg(29, 3), _msg(28, None)]]
    with caplog.at_level(logging.DEBUG):
        page = await _search(client)
    assert [m.id for m in page.messages] == [30]
    assert [r.getMessage() for r in caplog.records] == [DROPPED, DROPPED]


async def test_search_general_falls_back_to_the_whole_chat() -> None:
    client = StubClient()
    client.first_error = _rpc("TOPIC_ID_INVALID")
    client.answers = [[_msg(30, 2), _msg(29, None), _msg(28, 3), _msg(27, None)]]
    page = await _search(client, topic=1)
    first, second = client.requests
    assert (first.top_msg_id, second.top_msg_id) == (1, None)
    assert [m.id for m in page.messages] == [29, 27]


async def test_search_general_fallback_only_on_the_first_page() -> None:
    client = StubClient()
    client.first_error = _rpc("TOPIC_ID_INVALID")
    with pytest.raises(TgError, match="TopicIdInvalid"):
        await _search(client, topic=1, offset_id=40)
    assert len(client.requests) == 1


@pytest.mark.parametrize(
    ("topic", "name"),
    [(2, "TOPIC_ID_INVALID"), (1, "CHANNEL_PRIVATE")],
    ids=["not-general", "other-error"],
)
async def test_search_other_refusals_are_raised(topic: int, name: str) -> None:
    client = StubClient()
    client.first_error = _rpc(name)
    with pytest.raises(TgError):
        await _search(client, topic=topic)
    assert len(client.requests) == 1


# --- read_messages with a topic -----------------------------------------------------------


async def _read(client: StubClient, topic: int | None, **kw: Any) -> Any:
    args: dict[str, Any] = {"limit": 5, "before": None, "since": None}
    args.update(kw)
    if topic is not None:
        args["topic"] = topic
    return await _reader(client).read_messages(_readable(), **args)


async def test_read_with_topic_sends_get_replies() -> None:
    client = StubClient()
    client.answers = [[_msg(30, 2), _msg(20, 2)]]
    page = await _read(client, 2, before=40)
    request = client.requests[0]
    assert isinstance(request, functions.messages.GetRepliesRequest)
    assert (request.msg_id, request.offset_id) == (2, 40)
    assert [m.id for m in page.messages] == [30, 20]
    assert all(isinstance(r, functions.messages.GetRepliesRequest) for r in client.requests)


async def test_read_without_topic_sends_get_history() -> None:
    client = StubClient()
    client.answers = [[_msg(30, 2)]]
    await _read(client, None)
    assert isinstance(client.requests[0], functions.messages.GetHistoryRequest)


async def test_read_with_topic_drops_another_topic_and_logs_fixed_words(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = StubClient()
    client.answers = [[_msg(30, 2), _msg(29, 3), _msg(28, 2)]]
    with caplog.at_level(logging.DEBUG):
        page = await _read(client, 2)
    assert [m.id for m in page.messages] == [30, 28]
    assert [r.getMessage() for r in caplog.records] == [DROPPED]


async def test_read_general_falls_back_to_the_whole_chat() -> None:
    client = StubClient()
    client.first_error = _rpc("MSG_ID_INVALID")
    client.answers = [[_msg(30, 2), _msg(29, None), _msg(28, 3), _msg(27, None)]]
    page = await _read(client, 1)
    first, second = client.requests[:2]
    assert isinstance(first, functions.messages.GetRepliesRequest)
    assert isinstance(second, functions.messages.GetHistoryRequest)
    assert [m.id for m in page.messages] == [29, 27]


async def test_general_fallback_empty_page_is_more_at_the_scan_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = StubClient()
    reader = _reader(client)

    async def messages() -> Any:
        yield _msg(30, 2)
        yield _msg(29, 3)

    reader._client.iter_messages = lambda *_args, **_kwargs: messages()  # type: ignore[attr-defined, method-assign]
    monkeypatch.setattr(reader_module, "_GENERAL_SCAN_CAP", 2)
    page = await reader._general_from_whole_chat(
        INPUT_PEERS[FORUM.chat_id],
        _readable(),
        5,
        None,
        None,
    )
    assert page.messages == ()
    assert page.more is True


@pytest.mark.parametrize(
    ("topic", "name"),
    [(2, "MSG_ID_INVALID"), (1, "CHANNEL_PRIVATE")],
    ids=["not-general", "other-error"],
)
async def test_read_other_refusals_are_raised(topic: int, name: str) -> None:
    client = StubClient()
    client.first_error = _rpc(name)
    with pytest.raises(TgError):
        await _read(client, topic)
    assert len(client.requests) == 1


def test_general_scan_cap_is_spec_010_cap() -> None:
    assert reader_module._GENERAL_SCAN_CAP == service.MAX_SCANNED  # type: ignore[attr-defined]
