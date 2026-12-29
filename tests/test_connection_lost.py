"""Spec 069, section 7: every request and download ends when the connection is lost.

The real Telethon client, sender and loops over a connection with no socket, as in
`test_word_search_connection.py`. Nothing reaches the network.
"""

import asyncio
import datetime
import os
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import pytest
from telethon import TelegramClient
from telethon.crypto import AuthKey
from telethon.network.mtprotosender import MTProtoSender
from telethon.tl import functions, types
from test_connection_lock import is_locked, signed_in
from test_word_search_connection import Connection, World, _connected, _settle

from tg_reader import errors, service
from tg_reader.errors import Offline, mcp_message_for, message_for
from tg_reader.secrets_store import Credentials
from tg_reader.telegram import reader as reader_module
from tg_reader.telegram.reader import connect_client
from tg_reader.waits import FloodWaiter

LOST = "The connection to Telegram was lost."
LIMIT = 0.3
CHAT: Any = SimpleNamespace(chat=SimpleNamespace(chat_id=1))


@pytest.fixture(autouse=True)
def short_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reader_module, "REQUEST_TIMEOUT", LIMIT, raising=False)


def _location() -> Any:
    return types.InputDocumentFileLocation(id=1, access_hash=1, file_reference=b"", thumb_size="")


def _loaded(reader: Any, msg: Any) -> None:
    reader._peers[1] = types.InputPeerChat(1)
    reader._found[(1, 7)] = msg


def _download(reader: Any) -> Awaitable[Any]:
    _loaded(reader, _location())
    return reader.fetch_file(CHAT, message=7, max_bytes=4 * 1024 * 1024)


def _other_data_center(reader: Any) -> Awaitable[Any]:
    photo = SimpleNamespace(id=1, access_hash=1, file_reference=b"", dc_id=4)
    _loaded(reader, SimpleNamespace(photo=photo))
    return reader.fetch_picture(CHAT, message=7, size="x", max_bytes=1024)


KINDS: dict[str, Callable[[Any], Awaitable[Any]]] = {
    "sign-in check": lambda r: r.get_me(),
    "chat list, paged": lambda r: r.list_dialogs(),
    "folders": lambda r: r.list_folders(),
    "hashtag search": lambda r: r.search_posts_page("tram", cursor=None, limit=5),
    "session count": lambda r: r.count_sessions(1),
    "sign-out": lambda r: r.log_out(),
    "send code": lambda r: r.send_code("+15550001111"),
    "download": _download,
    "download, other data center": _other_data_center,
}


async def _ends(call: Awaitable[Any]) -> BaseException:
    """The error that ends the call; a call that does not end fails the test."""
    task = asyncio.ensure_future(call)
    done, _ = await asyncio.wait({task}, timeout=LIMIT + 3)
    if not done:
        task.cancel()
        await asyncio.wait({task}, timeout=1)
        pytest.fail("the call did not end")
    error = task.exception()
    assert error is not None
    return error


def _assert_lost(error: BaseException) -> None:
    assert isinstance(error, Offline), repr(error)
    assert message_for(error) == LOST
    assert mcp_message_for(error) == LOST


async def _nothing_is_sent_later(world: World, client: Any) -> None:
    sent = list(world.sent)
    world.may_connect.set()
    await _settle()
    await asyncio.sleep(0.05)
    assert world.sent == sent
    assert not client.is_connected()


@pytest.mark.parametrize("kind", KINDS)
async def test_a_request_without_an_answer_ends(kind: str) -> None:
    world = World()
    reader, client = await _connected(world)
    _assert_lost(await _ends(KINDS[kind](reader)))
    await _nothing_is_sent_later(world, client)
    # closed for good: the next request of this call ends at once and connects to nothing
    _assert_lost(await _ends(reader.list_folders()))
    _assert_lost(await _ends(reader.connect()))
    assert world.connects == 1


@pytest.mark.parametrize("kind", ["chat list, paged", "hashtag search", "download"])
async def test_a_drop_that_does_not_come_back_ends(kind: str) -> None:
    world = World()
    reader, client = await _connected(world)
    world.may_connect.clear()  # the new connection never opens
    client._sender._start_reconnect(ConnectionError("lost"))
    await _settle()
    _assert_lost(await _ends(KINDS[kind](reader)))
    await _nothing_is_sent_later(world, client)


async def test_a_failed_reconnect_says_that_the_connection_was_lost() -> None:
    world = World(fail_reconnect=True)
    reader, client = await _connected(world)
    call = asyncio.ensure_future(reader.list_folders())
    await _settle()
    client._sender._start_reconnect(ConnectionError("lost"))
    _assert_lost(await _ends(call))


async def test_a_cancel_of_the_caller_stays_a_cancel() -> None:
    reader, client = await _connected(World())
    call = asyncio.ensure_future(reader.list_folders())
    await _settle()
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    await asyncio.wait_for(client.disconnect(), 1)


def _fake_transport(world: World) -> Any:
    """A reader that is not connected yet and will connect to `world`."""
    reader = connect_client(Credentials(api_id=1, api_hash="h" * 32, session=""))
    client = reader._client  # type: ignore[attr-defined]
    client._sender.auth_key.key = os.urandom(256)
    client._sender._delay = 0.001
    client._sender._state.encrypt_message_data = lambda data: data
    client._sender._state.decrypt_message_data = lambda data: data
    client._connection = lambda *args, **kwargs: Connection(world, client._sender)
    return reader


async def test_a_connect_without_an_answer_ends_and_releases_the_lock() -> None:
    signed_in()
    world = World()

    async def call() -> None:
        factory = lambda creds: _fake_transport(world)  # noqa: E731
        async with service.call_context(factory, FloodWaiter()):
            pytest.fail("never connected")

    _assert_lost(await _ends(call()))
    assert not is_locked()
    _assert_lost(await _ends(_fake_transport(World()).connect()))  # the next call can connect


class Chunks(Connection):
    """Answers the first `chunks` file parts, each after `pause` seconds."""

    def __init__(self, world: World, sender: Any, chunks: list[bytes], pause: float) -> None:
        super().__init__(world, sender)
        self.chunks, self.pause = chunks, pause

    def _send(self, data: bytes) -> None:
        new = [s for s in self.sender._pending_state.values() if s.msg_id not in self.world.seen]
        super()._send(data)
        for state in new:
            request = getattr(state.request, "query", state.request)
            if isinstance(request, functions.upload.GetFileRequest) and self.chunks:
                part = types.upload.File(types.storage.FileUnknown(), 0, self.chunks.pop(0))
                self.world.tasks.append(asyncio.ensure_future(self._later(state, part)))

    async def _later(self, state: Any, part: Any) -> None:
        await asyncio.sleep(self.pause)
        await self._reply(state, part)


async def _download_from(chunks: list[bytes]) -> Any:
    world = World()
    reader = _fake_transport(world)
    client = reader._client
    connection = Chunks(world, client._sender, chunks, pause=LIMIT / 3)
    await client._sender.connect(connection)
    return reader


async def test_a_download_may_take_longer_than_the_limit_while_data_arrives() -> None:
    full = bytes(512 * 1024)
    reader = await _download_from([full] * 5 + [b"end"])
    started = datetime.datetime.now()
    data = await asyncio.wait_for(_download(reader), 10)
    assert len(data) == 5 * len(full) + 3
    assert (datetime.datetime.now() - started).total_seconds() > LIMIT


async def test_a_download_that_stops_getting_data_ends() -> None:
    reader = await _download_from([bytes(512 * 1024)] * 2)
    _assert_lost(await _ends(_download(reader)))


async def test_the_long_wait_for_a_qr_scan_is_not_cut() -> None:
    reader: Any = _fake_transport(World())

    async def scanned(timeout: float) -> Any:  # noqa: ASYNC109 - mirrors Telethon wait()
        await asyncio.sleep(LIMIT * 2)
        raise TimeoutError

    reader._qr = SimpleNamespace(wait=scanned)
    with pytest.raises(errors.QrExpired):
        await asyncio.wait_for(reader.qr_wait(60), 5)


def test_telethon_still_has_the_methods_that_are_limited() -> None:
    for name in ("connect", "_call", "_borrow_exported_sender", "_get_cdn_client"):
        assert callable(getattr(TelegramClient, name)), name


async def _other_data_center_set_up(reader: Any, other: World) -> tuple[Any, Connection]:
    """The set-up of the connection to data center 4 works and leads to `other`."""
    client = reader._client
    connections: list[Connection] = []

    async def created(dc_id: int) -> Any:
        sender = MTProtoSender(AuthKey(os.urandom(256)), loggers=client._log)
        sender._delay = 0.001
        sender._state.encrypt_message_data = lambda data: data
        sender._state.decrypt_message_data = lambda data: data
        connections.append(Connection(other, sender))
        await sender.connect(connections[-1])
        return sender

    client._create_exported_sender = created
    call = asyncio.ensure_future(_other_data_center(reader))
    async with asyncio.timeout(2):
        while "GetFileRequest" not in other.sent:  # noqa: ASYNC110 - the fake has no event
            await asyncio.sleep(0.005)
    return call, connections[0]


async def test_a_part_from_another_data_center_without_an_answer_ends() -> None:
    reader, client = await _connected(World())
    call, _ = await _other_data_center_set_up(reader, World())
    _assert_lost(await _ends(call))
    assert not client.is_connected()


async def test_a_drop_of_the_other_data_center_ends() -> None:
    reader, client = await _connected(World())
    other = World(fail_reconnect=True)
    call, connection = await _other_data_center_set_up(reader, other)
    connection.inbox.put_nowait(ConnectionError("dropped"))
    _assert_lost(await _ends(call))
    assert not client.is_connected()
