"""Spec 052, slice 3 and the wiring: the facts of the search by type, the tool through the real
server and reader, the excluded places, the call log and the README. Synthetic names only.

@spec: 052-search-in-files
"""

import datetime
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from file_search_world import BOOKS, add, world
from mcp.server.mcpserver.exceptions import ToolError
from readable_world import SENDER
from telethon.tl import types
from telethon.tl.custom import Message as CustomMessage
from whole_review_world import (
    NOW,
    Telegram,
    exclude,
    marked,
    supergroup,
    text_message,
    upgraded_group,
)

from tg_reader import call_log, errors
from tg_reader.access import Access, parse
from tg_reader.commands.calls import TOOL_ORDER
from tg_reader.errors import TgError
from tg_reader.server import build_server
from tg_reader.telegram.models import ChatInfo, ChatKind, Content
from tg_reader.telegram.reader import TelethonReader

ROOT = Path(__file__).resolve().parent.parent
CHAT = marked(20)
OTHER = types.PeerChannel(555)


def document(
    number: int,
    chat: Any,
    name: str,
    size: int,
    reply: types.MessageReplyHeader | None = None,
    sender: int = 7,
) -> CustomMessage:
    """A message of `chat` with one document."""
    message = text_message(number, chat, f"caption {number}", reply=reply, sender=sender)
    message.media = types.MessageMediaDocument(
        document=types.Document(
            id=number,
            access_hash=1,
            file_reference=b"",
            date=NOW,
            mime_type="text/plain",
            size=size,
            dc_id=1,
            attributes=[types.DocumentAttributeFilename(name)],
        )
    )
    return message


class _Stream:
    def __init__(self, data: bytes) -> None:
        self.data: list[bytes] = [data]

    def __aiter__(self) -> "_Stream":
        return self

    async def __anext__(self) -> bytes:
        if not self.data:
            raise StopAsyncIteration
        return self.data.pop()

    async def close(self) -> None:
        return None


def serve_files(telegram: Telegram, texts: dict[int, str]) -> list[int]:
    """Answer downloads from `texts`; the returned list fills with the numbers downloaded."""
    downloaded: list[int] = []

    def stream(message: Any, **_: Any) -> _Stream:
        downloaded.append(message.id)
        return _Stream(texts[message.id].encode())

    telegram.client.iter_download = MagicMock(side_effect=stream)
    return downloaded


def library(chats: Sequence[Any], history: dict[int, str], **kwargs: Any) -> Telegram:
    """One supergroup, the last of `chats`, with one text file per entry of `history`."""
    group = chats[-1]
    replies = kwargs.pop("replies", {})
    senders = kwargs.pop("senders", {})
    messages = [
        document(
            number,
            group,
            f"file-{number}.txt",
            len(text),
            replies.get(number),
            senders.get(number, 7),
        )
        for number, text in sorted(history.items(), reverse=True)
    ]
    return Telegram(chats, {CHAT: messages}, **kwargs)


# --- slice 3: the facts of each file, from the answer of the search itself ---------------------


async def test_a_page_of_files_carries_the_facts_and_needs_no_further_request() -> None:
    chat = supergroup(20)
    telegram = library([chat], {9: "nine", 8: "eight"})
    telegram.histories[CHAT][1].noforwards = True
    downloaded = serve_files(telegram, {9: "nine"})
    info = ChatInfo(CHAT, ChatKind.SUPERGROUP, "Family Test", None, False)
    readable = Access(parse("")).check(info)
    reader = TelethonReader(telegram.client)
    reader._peers[CHAT] = types.InputPeerChannel(20, 1)

    page = await reader.content_page(
        readable,
        content=Content.FILES,
        words=None,
        sender=None,
        offset_id=0,
        min_date=None,
        max_date=None,
    )

    assert [f.message for f in page.facts] == list(page.messages)
    assert [(f.has_file, f.file_name, f.size, f.protected, f.timer) for f in page.facts] == [
        (True, "file-9.txt", 4, False, False),
        (True, "file-8.txt", 5, True, False),
    ]
    assert await reader.fetch_file(readable, message=9, max_bytes=100) == b"nine"
    assert downloaded == [9]
    assert [type(r).__name__ for r in telegram.requests] == ["SearchRequest"]
    with pytest.raises(TgError):  # a message that no page held is still not loaded
        await reader.fetch_file(readable, message=7, max_bytes=100)


# --- the tool ----------------------------------------------------------------------------------


async def test_the_tool_finds_the_file_with_the_words() -> None:
    telegram = library([supergroup(20)], {9: "nothing", 8: "the venue deposit is 300"})
    downloaded = serve_files(telegram, {9: "nothing", 8: "the venue deposit is 300"})

    answer = await telegram.call("search_in_files", chat=CHAT, words="deposit")

    assert "#8 " in answer and "#9 " not in answer
    assert "the venue deposit is 300" in answer
    assert "Searched 2 files. All files of this chat were looked at." in answer
    assert downloaded == [9, 8]
    searches = [r for r in telegram.requests if type(r).__name__ == "SearchRequest"]
    assert [(type(r.filter).__name__, r.q) for r in searches] == [
        ("InputMessagesFilterDocument", "")
    ]
    assert telegram.asked("GetHistoryRequest") == 0  # the facts came with the search


async def test_the_tool_refuses_with_the_text_of_its_check() -> None:
    telegram = library([supergroup(20)], {9: "nine"})

    answer = await telegram.call("search_in_files", chat=CHAT, words="...")

    assert answer == errors.GIVE_A_WORD
    assert telegram.requests == []


async def test_an_excluded_group_stays_closed_after_an_upgrade() -> None:
    chats = [upgraded_group(10, 20), supergroup(20)]
    telegram = library(chats, {9: "deposit"})
    downloaded = serve_files(telegram, {9: "deposit"})
    exclude("-10 Family Test\n")

    answer = await telegram.call("search_in_files", chat=CHAT, words="deposit")

    assert answer == "This chat is excluded by the owner, so it cannot be read."
    assert downloaded == []
    assert telegram.asked("SearchRequest") == 0


def _forum(excluded: str) -> tuple[Telegram, list[int]]:
    """A forum group: #9 does not tell its topic (a reply to another chat), #8 is in the topic
    "Secret" and quotes another chat, #7 is in General."""
    unknown = types.MessageReplyHeader(reply_to_msg_id=30, reply_to_peer_id=OTHER, forum_topic=True)
    in_secret = types.MessageReplyHeader(
        reply_to_msg_id=30, reply_to_peer_id=OTHER, reply_to_top_id=13, forum_topic=True
    )
    texts = {9: "deposit nine", 8: "deposit eight", 7: "deposit seven"}
    telegram = library(
        [supergroup(20, forum=True)],
        texts,
        replies={9: unknown, 8: in_secret},
        topics={CHAT: {1: "General", 12: "Plants", 13: "Secret"}},
    )
    exclude(excluded)
    return telegram, serve_files(telegram, texts)


@pytest.mark.parametrize("topic", [None, 1], ids=["whole group", "General"])
async def test_a_file_of_an_unknown_topic_is_left_out_beside_excluded_topics(
    topic: int | None,
) -> None:
    telegram, downloaded = _forum(f"topic: {CHAT} 13 Secret\n")
    arguments: dict[str, Any] = {} if topic is None else {"topic": topic}

    answer = await telegram.call("search_in_files", chat=CHAT, words="deposit", **arguments)

    assert downloaded == [7]
    assert "#7 " in answer and "#8 " not in answer and "#9 " not in answer
    assert "file-9" not in answer and "file-8" not in answer
    assert "Searched 1 file." in answer


async def test_a_file_of_an_unknown_topic_is_in_general_without_excluded_topics() -> None:
    telegram, downloaded = _forum("")

    answer = await telegram.call("search_in_files", chat=CHAT, words="deposit", topic=1)

    assert downloaded == [9, 7]
    assert "#9 " in answer and "#8 " not in answer


async def test_an_excluded_topic_cannot_be_asked_for() -> None:
    telegram, downloaded = _forum(f"topic: {CHAT} 13 Secret\n")

    answer = await telegram.call("search_in_files", chat=CHAT, words="deposit", topic=13)

    assert answer == "This topic is excluded by the owner, so it cannot be read."
    assert downloaded == []


# --- every input of the tool reaches the search (checked by the files that are downloaded) ------


def _dated() -> tuple[Telegram, list[int]]:
    """Files #9, #8 and #7, sent 1, 30 and 60 hours ago; #8 is from another person."""
    now = datetime.datetime.now(datetime.UTC).replace(microsecond=0)
    texts = {9: "deposit nine", 8: "deposit eight", 7: "deposit seven"}
    telegram = library([SENDER, supergroup(20)], texts, senders={8: 100})
    for message, hours in zip(telegram.histories[CHAT], (1, 30, 60), strict=True):
        message.date = now - datetime.timedelta(hours=hours)
    return telegram, serve_files(telegram, texts)


async def _downloads_of(**arguments: Any) -> list[int]:
    telegram, downloaded = _dated()
    await telegram.call("search_in_files", chat=CHAT, words="deposit", **arguments)
    return downloaded


async def test_every_file_is_downloaded_without_a_limit() -> None:
    assert await _downloads_of() == [9, 8, 7]


async def test_the_sender_reaches_the_search() -> None:
    assert await _downloads_of(sender=SENDER.id) == [9, 7]


async def test_since_hours_reaches_the_search() -> None:
    assert await _downloads_of(since_hours=45) == [9, 8]


async def test_since_reaches_the_search() -> None:
    moment = datetime.datetime.now().astimezone() - datetime.timedelta(hours=45)
    assert await _downloads_of(since=moment.strftime("%Y-%m-%d %H:%M:%S")) == [9, 8]


async def test_before_reaches_the_search() -> None:
    moment = datetime.datetime.now().astimezone() - datetime.timedelta(hours=15)
    assert await _downloads_of(before=moment.strftime("%Y-%m-%d %H:%M:%S")) == [8, 7]


async def test_older_than_reaches_the_search() -> None:
    assert await _downloads_of(older_than=9) == [8, 7]


@pytest.mark.parametrize("value", [True, False])
async def test_older_than_true_or_false_is_refused(value: bool) -> None:
    # Changed on purpose: was `errors.OLDER_THAN_NOT_A_NUMBER`; every numeric
    # input now refuses a bool before the tool runs, with one text.
    telegram, downloaded = _dated()

    with pytest.raises(ToolError, match="Give a number here, not true or false."):
        await telegram.call("search_in_files", chat=CHAT, words="deposit", older_than=value)

    assert downloaded == [] and telegram.requests == []


# --- the call log (AC-13) ----------------------------------------------------------------------


async def test_the_call_log_holds_the_tool_the_hits_and_the_outcome(tmp_path: Path) -> None:
    fake = world()
    add(fake, 2, "the deposit paper", name="secret-name.txt")
    add(fake, 1, "other")
    log = call_log.CallLog(tmp_path, actions=TOOL_ORDER)

    async def no_sleep(_: float) -> None:
        return None

    server = build_server(lambda _creds: fake, no_sleep, call_log=log)
    await server.call_tool("search_in_files", {"chat": BOOKS.chat_id, "words": "deposit"})
    await server.call_tool("search_in_files", {"chat": BOOKS.chat_id, "words": "..."})

    text = (tmp_path / call_log.LOG_NAME).read_text(encoding="utf-8")
    ok, refused = text.splitlines()
    assert "search_in_files" in ok and str(BOOKS.chat_id) in ok and " 1 " in ok
    assert ok.endswith("ok") and refused.endswith("refused")
    assert "deposit" not in text and "secret-name" not in text


# --- the documents (AC-S1) ---------------------------------------------------------------------


def test_the_readme_describes_the_tool() -> None:
    readme = " ".join((ROOT / "README.md").read_text(encoding="utf-8").split())
    for words in (
        "- `search_in_files`:",
        "20 files",
        "50 MB",
        "35 seconds",
        "older_than",
        "at the start of a word",
        "a word split by a hyphen at the end of a line",
        "mcp__telegram-reader__search_in_files",
        "thirty-seven tools",
    ):
        assert words in readme, words
    assert "twenty-seven" not in readme
