"""Telethon contract for spec 023 (technical spec 4.1), in the pattern of
`tests/test_reader_telethon_contract.py`: the real `iter_messages` and `iter_download` run
against a stub, so the requests the reader sends are pinned, not assumed.

`attachment_facts` sends exactly one `GetHistoryRequest` (offset `n + 1`, limit 1).
`fetch_file` sends `GetFileRequest` with the explicit chunk limit and nothing that marks read.
`iter_download` sends its requests through the client's `_call`; the stub records them there.
Nothing connects, nothing leaves the process.
"""

import copy
import datetime
from typing import Any

from history_stub import history_page
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl import functions, types

from tg_reader.access import Access, Readable, parse
from tg_reader.telegram.models import ChatInfo, ChatKind
from tg_reader.telegram.reader import TelethonReader

T0 = datetime.datetime(2026, 12, 18, 9, 12, tzinfo=datetime.UTC)
GROUP = ChatInfo(-3, ChatKind.GROUP, "Trip Group Test", None, False)
CHUNK = 512 * 1024
FILE_BYTES = b"x" * (CHUNK + 100)  # two chunks


class StubClient(TelegramClient):  # type: ignore[misc]
    def __init__(self, stated_size: int = len(FILE_BYTES)) -> None:
        super().__init__(StringSession(), 1, "0" * 32)
        self.requests: list[Any] = []
        document = types.Document(
            id=9,
            access_hash=1,
            file_reference=b"ref",
            date=T0,
            mime_type="text/plain",
            size=stated_size,
            dc_id=self.session.dc_id,  # the connected data centre: no borrowed connection
            attributes=[types.DocumentAttributeFilename("notes.txt")],
        )
        self.history: list[Any] = [
            types.Message(
                id=n,
                peer_id=types.PeerChat(3),
                date=T0,
                message=f"text {n}",
                media=types.MessageMediaDocument(document=document) if n == 70 else None,
            )
            for n in range(100, 0, -1)
        ]

    async def get_input_entity(self, peer: Any) -> Any:
        return peer

    async def __call__(
        self, request: Any, ordered: bool = False, flood_sleep_threshold: Any = None
    ) -> Any:
        self.requests.append(copy.copy(request))
        page = history_page(
            self.history,
            offset_id=request.offset_id,
            add_offset=request.add_offset,
            limit=request.limit,
            clamp=False,
        )
        return types.messages.Messages(messages=page, topics=[], chats=[], users=[])

    async def _call(self, sender: Any, request: Any, *args: Any, **kwargs: Any) -> Any:
        self.requests.append(copy.copy(request))
        assert isinstance(request, functions.upload.GetFileRequest)
        part = FILE_BYTES[request.offset : request.offset + request.limit]
        return types.upload.File(type=types.storage.FileUnknown(), mtime=0, bytes=part)


def _setup(stated_size: int = len(FILE_BYTES)) -> tuple[TelethonReader, StubClient, Readable]:
    client = StubClient(stated_size)
    reader = TelethonReader(client)
    reader._peers[GROUP.chat_id] = types.InputPeerChat(3)  # type: ignore[attr-defined]
    return reader, client, Access(parse("")).check(GROUP)


async def test_facts_send_one_history_request_from_n_plus_one() -> None:
    reader, client, readable = _setup()
    facts = await reader.attachment_facts(readable, message=70)
    assert facts is not None and facts.file_name == "notes.txt"
    assert facts.size == len(FILE_BYTES)
    (request,) = client.requests
    assert type(request) is functions.messages.GetHistoryRequest
    assert (request.offset_id, request.add_offset, request.limit) == (71, 0, 1)


async def test_facts_of_a_missing_number_send_the_same_one_request() -> None:
    reader, client, readable = _setup()
    assert await reader.attachment_facts(readable, message=500) is None
    (request,) = client.requests
    assert type(request) is functions.messages.GetHistoryRequest
    assert (request.offset_id, request.limit) == (501, 1)


async def test_fetch_sends_get_file_requests_with_the_explicit_chunk_limit() -> None:
    reader, client, readable = _setup()
    await reader.attachment_facts(readable, message=70)
    client.requests.clear()
    data = await reader.fetch_file(readable, message=70, max_bytes=20 * 1024 * 1024)
    assert data == FILE_BYTES
    assert {type(r) for r in client.requests} == {functions.upload.GetFileRequest}
    assert [r.limit for r in client.requests] == [CHUNK, CHUNK]
    assert [r.offset for r in client.requests] == [0, CHUNK]
    assert all(r.location.id == 9 for r in client.requests)


async def test_fetch_sends_nothing_that_marks_read() -> None:
    reader, client, readable = _setup()
    await reader.attachment_facts(readable, message=70)
    await reader.fetch_file(readable, message=70, max_bytes=20 * 1024 * 1024)
    names = {type(r).__name__ for r in client.requests}
    assert names == {"GetHistoryRequest", "GetFileRequest"}  # the approved request classes
    assert not {n for n in names if "Read" in n or "Send" in n or "Mark" in n}


async def test_a_file_larger_than_the_cap_is_stopped_after_the_chunk_that_passes_it() -> None:
    reader, client, readable = _setup()
    await reader.attachment_facts(readable, message=70)
    client.requests.clear()
    assert await reader.fetch_file(readable, message=70, max_bytes=CHUNK) is None
    assert len(client.requests) == 2  # the first chunk fits; the second one passes the cap


async def test_file_larger_than_stated_is_noticed_through_the_real_iterator() -> None:
    """Row t, contract side: Telegram states 100 bytes, the file holds two chunks. Without an
    explicit chunk limit Telethon would stop after one chunk, which fits the cap, and the
    reader would return a cut file."""
    reader, client, readable = _setup(stated_size=100)
    await reader.attachment_facts(readable, message=70)
    assert await reader.fetch_file(readable, message=70, max_bytes=CHUNK) is None
