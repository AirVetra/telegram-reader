"""The quote, link preview and buttons of a raw message as plain values (spec 077). Every value
passes a type guard. The data of a button, the text it copies and the query it types are never
read.

Telethon objects are told apart by class name, as in `rich`: only the reader imports Telethon."""

from collections.abc import Callable
from typing import Any

from tg_reader.links import is_visible
from tg_reader.telegram.models import Button, ChatInfo, ChatKind, Link, Preview, Quote

_ADDRESS_BUTTONS = frozenset(
    {"InlineButtonTypeUrl", "InlineButtonTypeUrlAuth", "InlineButtonTypeWebView"}
)


def _kind(value: object) -> str:
    return type(value).__name__


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def utf16_slice(text: str, offset: int, length: int) -> str:
    """Telegram counts entity offsets in UTF-16 code units."""
    units = text.encode("utf-16-le")
    return units[2 * offset : 2 * (offset + length)].decode("utf-16-le", errors="replace")


def _quote_links(header: Any) -> tuple[Link, ...]:
    """The addresses hidden under words of the quoted text. A visible one is in the text."""
    found = []
    for entity in getattr(header, "quote_entities", None) or ():
        if _kind(entity) != "MessageEntityTextUrl":
            continue
        words = utf16_slice(header.quote_text, entity.offset, entity.length)
        if not is_visible(words, entity.url):
            found.append(Link(entity.url, words, hidden=True))
    return tuple(found)


def quote_of(msg: Any, elsewhere: bool, chat_of: Callable[[Any], ChatInfo]) -> Quote | None:
    """The quoted part of a reply. `elsewhere`: the header points to another chat; `chat_of`
    gives a peer's number and kind."""
    header = getattr(msg, "reply_to", None)
    if _kind(header) != "MessageReplyHeader" or not _text(getattr(header, "quote_text", None)):
        return None
    assert header is not None  # noqa: S101 - its class name is checked
    elsewhere = elsewhere or header.reply_to_msg_id is None
    if not elsewhere:
        return Quote(header.quote_text, links=_quote_links(header))
    origin = header.reply_from
    peers = (
        getattr(origin, name, None) for name in ("from_id", "saved_from_peer", "saved_from_id")
    )
    source = header.reply_to_peer_id
    return Quote(
        header.quote_text,
        elsewhere=True,
        source=None if source is None else chat_of(source),
        writers=tuple(chat_of(peer) for peer in peers if peer is not None),
        links=_quote_links(header),
    )


def preview_of(msg: Any) -> Preview | None:
    media = getattr(msg, "media", None)
    if _kind(media) != "MessageMediaWebPage":
        return None
    page = getattr(media, "webpage", None)
    if _kind(page) != "WebPage":  # pending, empty or unchanged: nothing to show
        return None
    names = ("url", "title", "description", "type")
    return Preview(*(_text(getattr(page, name, None)) for name in names))


def buttons_of(msg: Any) -> tuple[Button, ...]:
    """The buttons under a message, row by row. Only a button that opens a web address keeps
    one; a profile button keeps its user for the hidden-person rule."""
    markup = getattr(msg, "reply_markup", None)
    if _kind(markup) != "ReplyInlineMarkup":
        return ()
    found = []
    for row in getattr(markup, "rows", ()):
        for button in row.buttons:
            kind = getattr(button, "type", None)
            url = _text(getattr(kind, "url", None)) if _kind(kind) in _ADDRESS_BUTTONS else ""
            user = None
            if _kind(kind) == "InlineButtonTypeUserProfile":
                number = getattr(kind, "user_id", 0)
                user = ChatInfo(number, ChatKind.PERSON, "", None, False, kind_known=False)
            found.append(Button(_text(getattr(button, "text", "")), url or None, user))
    return tuple(found)
