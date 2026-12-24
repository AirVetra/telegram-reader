"""Synthetic rich posts for spec 040: real Telethon objects, turned into `MessageInfo` by the
reader's own mapping, then served by the fake Telegram. No network, no real account.
"""

import dataclasses
import datetime
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from fakes import FakeTelegram, unread_chat
from mcp.server.mcpserver import MCPServer
from pinned_world import BOOKS, NOW, call, serve
from telethon.tl import types

from tg_reader.access import FolderRule
from tg_reader.telegram.models import (
    ChatInfo,
    ChatKind,
    GlobalPage,
    Hit,
    MessageInfo,
    PostHit,
    PostsPage,
    SavedTag,
)
from tg_reader.telegram.reader import _message_info

__all__ = ["BOOKS", "NOW", "call", "serve"]

CHAT = BOOKS.chat_id
ME = ChatInfo(123456789, ChatKind.SAVED_MESSAGES, "Test User", None, False)
NEWS = ChatInfo(-1001000000040, ChatKind.CHANNEL, "Town News Test", "town_news_test", False)


def t(value: str) -> types.TextPlain:
    return types.TextPlain(value)


def p(value: Any) -> types.PageBlockParagraph:
    return types.PageBlockParagraph(t(value) if isinstance(value, str) else value)


def cap(text: str = "", credit: str = "") -> types.PageCaption:
    return types.PageCaption(
        t(text) if text else types.TextEmpty(), t(credit) if credit else types.TextEmpty()
    )


def channel(number: int, title: str, username: str | None = None) -> types.Channel:
    return types.Channel(
        id=number,
        title=title,
        username=username,
        photo=types.ChatPhotoEmpty(),
        date=NOW,
    )


def rich(
    *blocks: Any, part: bool = False, photos: Any = (), documents: Any = ()
) -> types.RichMessage:
    return types.RichMessage(
        blocks=list(blocks), photos=list(photos), documents=list(documents), part=part
    )


def raw(
    number: int,
    content: types.RichMessage | None = None,
    text: str = "",
    entities: list[Any] | None = None,
    hours: int = 1,
) -> types.Message:
    return types.Message(
        id=number,
        peer_id=types.PeerChannel(37),
        date=NOW - datetime.timedelta(hours=hours),
        message=text,
        entities=entities,
        rich_message=content,
    )


def info(number: int, content: types.RichMessage | None = None, **kwargs: Any) -> MessageInfo:
    return _message_info(raw(number, content, **kwargs), None)


def scene(*messages: MessageInfo, extra: Iterable[ChatInfo] = ()) -> FakeTelegram:
    fake = FakeTelegram()
    fake.dialogs = [BOOKS, *extra]
    fake.messages[CHAT] = sorted(messages, key=lambda m: m.id, reverse=True)
    return fake


async def read(tmp_path: Path, *messages: MessageInfo, exclusions: str = "") -> str:
    server: MCPServer = serve(scene(*messages), tmp_path, exclusions)
    return await call(server, "read_messages", chat=CHAT)


async def every_action(
    tmp_path: Path,
    message: MessageInfo,
    *,
    exclusions: str = "",
    extra: Iterable[ChatInfo] = (),
) -> dict[str, str]:
    """The answer of every reading action that shows message `message` (a message with the
    word "plan" in its text, so the searches find it)."""
    tag = SavedTag("e:🔥", "🔥", None, 1)
    fake = scene(message, extra=[ME, NEWS, *extra])
    listed = unread_chat(CHAT, ChatKind.SUPERGROUP, BOOKS.name, last=message.date)
    fake.dialogs[0] = listed
    fake.pinned[CHAT] = [message]
    fake.folders = [FolderRule("Books", frozenset({CHAT}))]
    fake.messages[ME.chat_id] = [message]
    fake.saved_tags = [tag]
    fake.message_tags = {message.id: (tag.key,)}
    fake.global_pages[None] = GlobalPage((Hit(CHAT, message.date, message),), None, True)
    post = dataclasses.replace(message, link="https://t.me/town_news_test/1")
    fake.posts_pages[None] = PostsPage((PostHit(NEWS, message.date, post),), None, True)
    # A reply thread: message 1 is answered by the message itself.
    first = dataclasses.replace(message, id=1)
    fake.messages[CHAT] = [dataclasses.replace(message, reply_to=1, reply_top=None), first]
    server = serve(fake, tmp_path, exclusions)
    number = message.id
    return {
        "read_messages": await call(server, "read_messages", chat=CHAT, limit=1),
        "pinned": await call(server, "read_messages", chat=CHAT, pinned_only=True),
        "read_around": await call(server, "read_around", chat=CHAT, message=number),
        "read_replies": await call(server, "read_replies", chat=CHAT, message=1),
        "search_chat": await call(server, "search_chat", chat=CHAT, words="plan"),
        "search_all_chats": await call(server, "search_all_chats", words="plan"),
        "search_public_posts": await call(server, "search_public_posts", hashtag="#plan"),
        "saved_by_tag": await call(server, "saved_by_tag", tag="🔥"),
        "folder_digest": await call(server, "folder_digest", folder="Books"),
        "attachment_text": await call(server, "attachment_text", chat=CHAT, messages=[number]),
    }


def body(text: str) -> list[str]:
    """The post lines of an answer: the indented lines, without their two-space indent."""
    return [line[2:] for line in text.split("\n") if line.startswith("  ")]
