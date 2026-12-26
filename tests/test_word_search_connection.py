"""Spec 065: a search by words always ends, and an abandoned one is never sent later.

The real Telethon client, sender, send loop and receive loop, over a connection with no socket.
Nothing reaches the network.
"""

import asyncio
import logging
import os
from typing import Any

import pytest
from telethon import helpers
from telethon.network.connection.tcpfull import ConnectionTcpFull
from telethon.tl import functions, types
from telethon.tl.core import TLMessage
from telethon.tl.core.rpcresult import RpcResult

from tg_reader.errors import LOST_IN_SEARCH, SEARCH_NOT_SENT, Offline, mcp_message_for
from tg_reader.secrets_store import Credentials
from tg_reader.telegram import reader as reader_module
from tg_reader.telegram.reader import connect_client


class World:
    """The other end: what was put on the wire, and when a new connection may open."""

    def __init__(self, *, fail_reconnect: bool = False, drop_after_quota: int | None = None):
        self.fail_reconnect = fail_reconnect
        self.drop_after_quota = drop_after_quota  # loop ticks after the answer
        self.connects = 0
        self.close_ticks = 0
        self.may_connect = asyncio.Event()
        self.may_connect.set()
        self.sent: list[str] = []
        self.seen: set[int] = set()
        self.replies = 0
        self.tasks: list[asyncio.Task[None]] = []


class Connection(ConnectionTcpFull):
    """Telethon's own queues and loops; no socket."""

    def __init__(self, world: World, sender: Any) -> None:
        self.world, self.sender = world, sender
        self._ip, self._port = "test", 1
        self._log = logging.getLogger("telethon.test")
        self._connected = False
        self._writer = self._send_task = self._recv_task = None

    async def _connect(self, *args: Any, **kwargs: Any) -> None:
        world = self.world
        world.connects += 1
        if world.connects > 1:
            await world.may_connect.wait()
            if world.fail_reconnect:
                raise ConnectionError("no network")
        self.inbox: asyncio.Queue[Any] = asyncio.Queue()
        self._send_queue, self._recv_queue = asyncio.Queue(1), asyncio.Queue(1)

        class Writer:
            def close(self) -> None:
                pass

            async def wait_closed(self) -> None:
                for _ in range(world.close_ticks):
                    await asyncio.sleep(0)

            async def drain(self) -> None:
                pass

        self._writer = Writer()

    async def _recv(self) -> Any:
        got = await self.inbox.get()
        if isinstance(got, Exception):
            raise got
        return got

    def _send(self, data: bytes) -> None:
        world = self.world
        for state in list(self.sender._pending_state.values()):
            if state.msg_id in world.seen:
                continue
            world.seen.add(state.msg_id)
            request = state.request
            if isinstance(request, functions.InvokeWithoutUpdatesRequest):
                request = request.query
            world.sent.append(type(request).__name__)
            if isinstance(request, functions.channels.CheckSearchPostsFloodRequest):
                flood = types.SearchPostsFlood(10, 9, 10)
                world.tasks.append(asyncio.ensure_future(self._reply(state, flood)))

    async def _reply(self, state: Any, answer: Any) -> None:
        self.world.replies += 1
        body = RpcResult(state.msg_id, bytes(answer), None)
        self.inbox.put_nowait(TLMessage(helpers.generate_random_long(), self.world.replies, body))
        if self.world.drop_after_quota is not None:
            for _ in range(self.world.drop_after_quota):
                await asyncio.sleep(0)
            self.inbox.put_nowait(ConnectionError("dropped"))


async def _connected(world: World) -> tuple[Any, Any]:
    reader = connect_client(Credentials(api_id=1, api_hash="h" * 32, session=""))
    client = reader._client  # type: ignore[attr-defined]
    sender = client._sender
    sender.auth_key.key = os.urandom(256)
    sender._delay = 0.001
    sender._state.encrypt_message_data = lambda data: data
    sender._state.decrypt_message_data = lambda data: data
    await sender.connect(Connection(world, sender))
    return reader, client


async def _search(reader: Any) -> BaseException:
    """The error that ends a word search; a search that does not end fails the test."""
    call = asyncio.ensure_future(reader.search_posts_words_page("tram", cursor=None, limit=5))
    done, _ = await asyncio.wait({call}, timeout=5)
    if not done:
        call.cancel()
        await asyncio.gather(call, return_exceptions=True)
        pytest.fail("the search did not end")
    error = call.exception()
    assert error is not None
    return error


async def _settle() -> None:
    for _ in range(50):
        await asyncio.sleep(0)


def _searches(world: World) -> int:
    return world.sent.count("SearchPostsRequest")


@pytest.fixture(autouse=True)
def short_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reader_module, "WORD_SEARCH_TIMEOUT", 0.1, raising=False)


@pytest.mark.parametrize("fail_reconnect", [False, True], ids=["reconnects", "cannot reconnect"])
@pytest.mark.parametrize("close_ticks", [0, 3, 20])
async def test_a_drop_right_after_the_question_never_hangs(
    fail_reconnect: bool, close_ticks: int
) -> None:
    for ticks in range(16):
        world = World(fail_reconnect=fail_reconnect, drop_after_quota=ticks)
        world.close_ticks = close_ticks
        reader, client = await _connected(world)
        assert await asyncio.wait_for(reader.posts_quota("tram"), 1) is not None
        error = await _search(reader)
        assert isinstance(error, Offline), (ticks, error)
        assert error.error_name in (LOST_IN_SEARCH, SEARCH_NOT_SENT), ticks
        await _settle()
        assert _searches(world) <= 1, ticks
        if error.error_name == SEARCH_NOT_SENT:
            assert _searches(world) == 0, ticks
        assert (client._request_retries, client._sender._auto_reconnect) == (5, True)
        await asyncio.wait_for(client.disconnect(), 1)


async def test_no_search_is_sent_while_the_sender_reconnects() -> None:
    world = World()
    world.close_ticks = 20
    reader, client = await _connected(world)
    client._sender._start_reconnect(ConnectionError("lost"))
    error = await _search(reader)
    assert isinstance(error, Offline) and error.error_name == SEARCH_NOT_SENT
    assert mcp_message_for(error) == (
        "The connection to Telegram was lost before the search. Nothing was searched, so no "
        "free search was used."
    )
    await _settle()
    assert _searches(world) == 0
    await asyncio.wait_for(client.disconnect(), 1)


async def test_a_search_that_times_out_is_not_sent_by_a_later_reconnect() -> None:
    world = World()
    reader, client = await _connected(world)
    world.may_connect.clear()  # the new connection takes longer than the time limit
    client._sender._start_reconnect(ConnectionError("lost"))
    await _settle()
    assert not client._sender._reconnecting  # the window Telethon gives no sign of
    error = await _search(reader)
    assert isinstance(error, Offline) and error.error_name == LOST_IN_SEARCH
    world.may_connect.set()
    await _settle()
    await asyncio.sleep(0.05)
    assert _searches(world) == 0
    assert not client.is_connected()


async def test_a_sent_search_with_no_answer_ends_at_the_time_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Long enough for a slow machine to send the request before the limit ends it.
    monkeypatch.setattr(reader_module, "WORD_SEARCH_TIMEOUT", 1.0)
    world = World()
    reader, client = await _connected(world)
    error = await _search(reader)
    assert isinstance(error, Offline) and error.error_name == LOST_IN_SEARCH
    assert _searches(world) == 1
    assert not client.is_connected()
    assert (client._request_retries, client._sender._auto_reconnect) == (5, True)
