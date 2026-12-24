"""The synthetic scene of spec 042: "Book Circle Test" (a group), "Maria Test" (a person),
"Garden Club Test" (a forum group) and "News Test" (a channel). No network, no real account.
"""

import datetime
from pathlib import Path

from fakes import FakeTelegram, FakeTopic
from mcp.server.mcpserver import MCPServer
from pinned_world import BOARD, BOOKS, GARDEN, GENERAL, MARIA, NOW, PLANTS, call, numbers, serve

from tg_reader.telegram.models import (
    ChatInfo,
    ChatKind,
    GlobalPage,
    Hit,
    Link,
    MessageInfo,
)

__all__ = [
    "BOARD", "BOOKS", "GARDEN", "GENERAL", "MARIA", "NEWS", "NOW", "PLANTS", "call", "file",
    "global_page", "link", "msg", "numbers", "photo", "scene", "serve", "server_for", "text",
]  # fmt: skip

NEWS = ChatInfo(-1001000000039, ChatKind.CHANNEL, "News Test", None, False)


def msg(
    number: int,
    body: str = "",
    *,
    at: datetime.datetime | None = None,
    hours: int = 1,
    sender: ChatInfo | None = None,
    topic: int | None = None,
    label: str | None = None,
    links: tuple[Link, ...] = (),
) -> MessageInfo:
    return MessageInfo(
        number,
        at or NOW - datetime.timedelta(hours=hours),
        sender.name if sender else "Anna Test",
        None,
        body,
        media_label=label,
        sender_source=sender,
        topic_id=topic,
        links=links,
    )


def link(number: int, **kwargs: object) -> MessageInfo:
    address = "https://example.org/a"
    carried = (Link(address, address, False),)
    return msg(number, f"see {address}", links=carried, **kwargs)  # type: ignore[arg-type]


def file(number: int, body: str = "", name: str = "report.pdf", **kwargs: object) -> MessageInfo:
    return msg(number, body, label=f"[file: {name}, 84 KB]", **kwargs)  # type: ignore[arg-type]


def photo(number: int, body: str = "", **kwargs: object) -> MessageInfo:
    return msg(number, body, label="[photo]", **kwargs)  # type: ignore[arg-type]


def text(number: int, body: str = "just words", **kwargs: object) -> MessageInfo:
    return msg(number, body, **kwargs)  # type: ignore[arg-type]


def scene() -> FakeTelegram:
    fake = FakeTelegram()
    fake.dialogs = [BOOKS, MARIA, GARDEN, NEWS]
    fake.topics[GARDEN.chat_id] = {
        GENERAL: FakeTopic("General", last_date=NOW),
        PLANTS: FakeTopic("Plants", last_date=NOW),
        BOARD: FakeTopic("Board", last_date=NOW),
    }
    return fake


def global_page(*hits: tuple[ChatInfo, MessageInfo]) -> GlobalPage:
    ordered = sorted(hits, key=lambda h: h[1].date, reverse=True)
    return GlobalPage(tuple(Hit(c.chat_id, m.date, m) for c, m in ordered), None, True)


def server_for(fake: FakeTelegram, tmp_path: Path, exclusions: str | None = "") -> MCPServer:
    return serve(fake, tmp_path, exclusions)
