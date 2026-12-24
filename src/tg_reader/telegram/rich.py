"""A Telegram rich message as plain values (spec 040). Pure: no request and no I/O.

No Telethon import (only `reader.py` may do that): a block or text node is told by the name
of its class. Nothing of a post is dropped in silence: a block or text node this module does
not know gives `[part not shown]` and marks the post incomplete.

Content that names a chat (a channel block; an embedded post, an article or a button that
leads to a Telegram chat) is guarded by a `RichRef`, so the hidden-chat rule can replace it.
"""

import dataclasses
import datetime
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from tg_reader.errors import A_BUTTON, AN_ARTICLE
from tg_reader.links import chat_target, is_visible
from tg_reader.names import display_name
from tg_reader.readable import file_label
from tg_reader.telegram.models import ChatInfo, ChatKind, Link, RichLine, RichRef

NOT_SHOWN = "[part not shown]"
MAX_DEPTH = 16  # levels of nested blocks
MAX_BLOCKS = 1000  # blocks, list items and table rows of one post
MAX_CHARS = 35_000  # characters of one post
_MAX_TEXT_DEPTH = 64  # levels of nested text styles
_MAX_LINKS = 500  # addresses kept of one post
_INDENT = "  "
_CHANNEL_BASE = -1_000_000_000_000

# Blocks that are one piece of text in their `text` field.
_TEXT_BLOCKS = frozenset(
    {
        "PageBlockTitle",
        "PageBlockSubtitle",
        "PageBlockHeader",
        "PageBlockSubheader",
        "PageBlockHeading1",
        "PageBlockHeading2",
        "PageBlockHeading3",
        "PageBlockHeading4",
        "PageBlockHeading5",
        "PageBlockHeading6",
        "PageBlockKicker",
        "PageBlockParagraph",
        "PageBlockFooter",
        "PageBlockThinking",
        "PageBlockPreformatted",
    }
)
HANDLED_BLOCKS = _TEXT_BLOCKS | {
    "PageBlockAnchor",
    "PageBlockAudio",
    "PageBlockAuthorDate",
    "PageBlockBlockquote",
    "PageBlockBlockquoteBlocks",
    "PageBlockButtonRow",
    "PageBlockChannel",
    "PageBlockCollage",
    "PageBlockCover",
    "PageBlockDetails",
    "PageBlockDivider",
    "PageBlockDocument",
    "PageBlockEmbed",
    "PageBlockEmbedPost",
    "PageBlockList",
    "PageBlockMap",
    "PageBlockMath",
    "PageBlockOrderedList",
    "PageBlockPhoto",
    "PageBlockPullquote",
    "PageBlockRelatedArticles",
    "PageBlockSlideshow",
    "PageBlockTable",
    "PageBlockUnsupported",
    "PageBlockVideo",
}
# Text nodes that only wrap their words.
_WRAPPERS = frozenset(
    {
        "TextAnchor",
        "TextAutoEmail",
        "TextAutoPhone",
        "TextAutoUrl",
        "TextBankCard",
        "TextBold",
        "TextBotCommand",
        "TextCashtag",
        "TextDate",
        "TextEmail",
        "TextFixed",
        "TextHashtag",
        "TextItalic",
        "TextMarked",
        "TextMention",
        "TextMentionName",
        "TextPhone",
        "TextSpoiler",
        "TextStrike",
        "TextSubscript",
        "TextSuperscript",
        "TextUnderline",
        "TextUrl",
    }
)
HANDLED_TEXTS = _WRAPPERS | {
    "TextButton",
    "TextConcat",
    "TextCustomEmoji",
    "TextDiff",
    "TextEmpty",
    "TextImage",
    "TextMath",
    "TextPlain",
}
_URL_BUTTONS = frozenset(
    {"InlineButtonTypeUrl", "InlineButtonTypeUrlAuth", "InlineButtonTypeWebView"}
)


def _kind(node: Any) -> str:
    return type(node).__name__


@dataclass(frozen=True)
class RichContent:
    lines: tuple[RichLine, ...]
    refs: tuple[RichRef, ...]
    incomplete: bool
    links: tuple[Link, ...]  # hidden and visible addresses, in the post's order
    has_files: bool  # the post carries documents
    mention_ids: frozenset[int]  # people named by a name link
    mention_texts: tuple[str, ...]  # "@name" words


def _lines(text: str) -> list[RichLine]:
    return [RichLine("", line) for line in text.split("\n")] if text else []


def _indent(lines: Sequence[RichLine], prefix: str = _INDENT) -> list[RichLine]:
    return [dataclasses.replace(line, prefix=prefix + line.prefix) for line in lines]


def _channel(entity: Any) -> ChatInfo:
    """The chat of a channel block: its number, kind, name and @name, nothing else."""
    kind = _kind(entity)
    number = int(getattr(entity, "id", 0))
    title = str(getattr(entity, "title", "") or "")
    username = getattr(entity, "username", None)
    if not username:
        names = getattr(entity, "usernames", None) or ()
        username = next((n.username for n in names if getattr(n, "active", False)), None)
    if kind in ("Channel", "ChannelForbidden"):
        chat_kind = ChatKind.SUPERGROUP if getattr(entity, "megagroup", False) else ChatKind.CHANNEL
        return ChatInfo(_CHANNEL_BASE - number, chat_kind, title, username, False, joined=False)
    return ChatInfo(-number, ChatKind.GROUP, title, username, False, joined=False)


class _Renderer:
    def __init__(self, documents: Sequence[Any]) -> None:
        self.incomplete = False
        self.count = 0
        self.refs: list[RichRef] = []
        self.links: list[Link] = []
        self.documents = {d.id: d for d in documents}
        self.mention_ids: set[int] = set()
        self.mention_texts: list[str] = []

    def not_shown(self) -> list[RichLine]:
        self.incomplete = True
        return [RichLine("", NOT_SHOWN)]

    def take(self) -> bool:
        """One more block, item or row; False when the post has too many."""
        self.count += 1
        if self.count > MAX_BLOCKS:
            self.incomplete = True
            return False
        return True

    def link(self, address: str | None, words: str, *, stand_in: str = "") -> None:
        if address and len(self.links) < _MAX_LINKS:
            hidden = not is_visible(words, address)
            self.links.append(Link(str(address), words, hidden, stand_in=stand_in))

    def guard(self, ref: RichRef, lines: Sequence[RichLine], first: int) -> list[RichLine]:
        """`lines`, and the links added from index `first` on, guarded by `ref`."""
        number = len(self.refs)
        self.refs.append(ref)
        for i in range(first, len(self.links)):
            self.links[i] = dataclasses.replace(self.links[i], refs=(*self.links[i].refs, number))
        return [dataclasses.replace(line, refs=(*line.refs, number)) for line in lines]

    def guard_address(
        self, address: str | None, replacement: str, lines: list[RichLine], first: int
    ) -> list[RichLine]:
        if address and chat_target(address) is not None:
            return self.guard(RichRef(replacement, address=address), lines, first)
        return lines

    def blocks(self, blocks: Any, depth: int) -> list[RichLine]:
        if depth > MAX_DEPTH:
            return self.not_shown()
        found: list[RichLine] = []
        for block in blocks or ():
            if not self.take():
                break
            found.extend(self.block(block, depth))
        return found

    def block(self, block: Any, depth: int) -> list[RichLine]:
        match _kind(block):
            case kind if kind in _TEXT_BLOCKS:
                return _lines(self.inline(block.text))
            case "PageBlockDivider":
                return [RichLine("", "---")]
            case "PageBlockAnchor":
                return []
            case "PageBlockAuthorDate":
                date = block.published_date
                day = f"{date:%Y-%m-%d}" if isinstance(date, datetime.datetime) else ""
                return _lines(", ".join(p for p in (self.inline(block.author), day) if p))
            case "PageBlockBlockquote" | "PageBlockPullquote":
                return self.quote(_lines(self.inline(block.text)), block.caption)
            case "PageBlockBlockquoteBlocks":
                return self.quote(self.blocks(block.blocks, depth + 1), block.caption)
            case "PageBlockList":
                return [
                    line for item in block.items if self.take() for line in self.item(item, depth)
                ]
            case "PageBlockOrderedList":
                return self.ordered(block, depth)
            case "PageBlockDetails":
                inner = self.blocks(block.blocks, depth + 1)
                return [*_lines(self.inline(block.title)), *_indent(inner)]
            case "PageBlockTable":
                return self.table(block)
            case "PageBlockCollage" | "PageBlockSlideshow":
                return [*self.blocks(block.items, depth + 1), *self.caption(block.caption)]
            case "PageBlockCover":
                return self.blocks([block.cover], depth + 1)
            case "PageBlockPhoto":
                self.link(block.url, "[photo]")
                return [RichLine("", "[photo]"), *self.caption(block.caption)]
            case "PageBlockVideo":
                return self.media("video", block.video_id, block.caption)
            case "PageBlockAudio":
                return self.media("audio", block.audio_id, block.caption)
            case "PageBlockDocument":
                return self.media("file", block.document_id, block.caption)
            case "PageBlockMap":
                return [RichLine("", "[location]"), *self.caption(block.caption)]
            case "PageBlockEmbed":
                self.link(block.url, "[embedded page]")
                return [RichLine("", "[embedded page]"), *self.caption(block.caption)]
            case "PageBlockEmbedPost":
                return self.embedded_post(block, depth)
            case "PageBlockChannel":
                chat = _channel(block.channel)
                line = RichLine("", f"[channel: {display_name(chat.name) or '(no name)'}]")
                ref = RichRef("[channel: a hidden chat]", chat=chat)
                return self.guard(ref, [line], len(self.links))
            case "PageBlockRelatedArticles":
                return self.articles(block)
            case "PageBlockButtonRow":
                return [line for button in block.buttons for line in self.button(button)]
            case "PageBlockMath":
                return [RichLine("", f"[formula: {display_name(str(block.source))}]")]
            case _:
                return self.not_shown()

    def quote(self, lines: list[RichLine], caption: Any) -> list[RichLine]:
        by = self.inline(caption).replace("\n", " ")
        if by:
            lines = [*lines, RichLine("", f"— {by}")]
        return _indent(lines, "> ")

    def caption(self, caption: Any) -> list[RichLine]:
        if caption is None:
            return []
        return [*_lines(self.inline(caption.text)), *_lines(self.inline(caption.credit))]

    def item(self, item: Any, depth: int, number: str | None = None) -> list[RichLine]:
        marker = "- " if number is None else f"{number}. "
        if getattr(item, "checkbox", False):
            marker += "[x] " if item.checked else "[ ] "
        blocks = getattr(item, "blocks", None)
        if blocks is None:
            lines = _lines(self.inline(item.text)) or [RichLine("", "")]
            own_line = False
        else:
            lines = self.blocks(blocks, depth + 1)
            own_line = not (blocks and _kind(blocks[0]) in _TEXT_BLOCKS and lines)
        if own_line:
            return [RichLine("", marker.rstrip()), *_indent(lines)]
        first = dataclasses.replace(lines[0], body=marker + lines[0].body)
        return [first, *_indent(lines[1:])]

    def ordered(self, block: Any, depth: int) -> list[RichLine]:
        items = list(block.items)
        down = bool(block.reversed)
        start = block.start if block.start is not None else (len(items) if down else 1)
        found: list[RichLine] = []
        for index, item in enumerate(items):
            if not self.take():
                break
            counted = start - index if down else start + index
            number = item.num or (item.value if item.value is not None else counted)
            found.extend(self.item(item, depth, str(number)))
        return found

    def table(self, block: Any) -> list[RichLine]:
        found = _lines(self.inline(block.title))
        for row in block.rows:
            if not self.take():
                break
            cells = (self.inline(cell.text).replace("\n", " ") for cell in row.cells)
            found.append(RichLine("", " | ".join(c.replace("|", "\\|") for c in cells)))
        return found

    def media(self, word: str, number: int, caption: Any) -> list[RichLine]:
        document = self.documents.get(number)
        name = duration = None
        for attribute in getattr(document, "attributes", ()) or ():
            name = getattr(attribute, "file_name", name)
            duration = getattr(attribute, "duration", duration)
        label = file_label(
            word,
            name=display_name(name) if name and word == "file" else None,
            duration=None if word == "file" else duration,
            size=getattr(document, "size", None),
        )
        return [RichLine("", label), *self.caption(caption)]

    def embedded_post(self, block: Any, depth: int) -> list[RichLine]:
        author = display_name(str(block.author or ""))
        head = f"Embedded post by {author}:" if author else "Embedded post:"
        self.link(block.url, "[embedded post]")  # its own line stays when replaced
        first = len(self.links)
        inner = self.blocks(block.blocks, depth + 1)
        lines = [RichLine("", head), *_indent(inner), *self.caption(block.caption)]
        return self.guard_address(block.url, "Embedded post: a hidden chat", lines, first)

    def articles(self, block: Any) -> list[RichLine]:
        found = _lines(self.inline(block.title))
        for article in block.articles:
            if not self.take():
                break
            title = display_name(str(article.title or "")) or "(no title)"
            line = RichLine("", f"- {title}")
            self.link(article.url, title, stand_in=AN_ARTICLE)
            first = len(self.links)
            found.extend(self.guard_address(article.url, "- a hidden chat", [line], first))
        return found

    def button(self, button: Any) -> list[RichLine]:
        label = self.inline(button.text).replace("\n", " ")
        line = RichLine("", f"[button: {label}]")
        url = button.type.url if _kind(button.type) in _URL_BUTTONS else None
        self.link(url, label, stand_in=A_BUTTON)
        # The link itself stays when the button is replaced: its line says "a hidden chat".
        return self.guard_address(url, "[button: a hidden chat]", [line], len(self.links))

    def inline(self, node: Any, depth: int = 0) -> str:
        if node is None or _kind(node) == "TextEmpty":
            return ""
        if depth > _MAX_TEXT_DEPTH:
            self.incomplete = True
            return NOT_SHOWN
        deeper = depth + 1
        match _kind(node):
            case "TextPlain":
                return str(node.text)
            case "TextConcat":
                return "".join(self.inline(part, deeper) for part in node.texts)
            case "TextCustomEmoji":
                return str(node.alt)
            case "TextImage":
                return "[image]"
            case "TextMath":
                return str(node.source)
            case "TextDiff":
                new, old = self.inline(node.text, deeper), self.inline(node.old_text, deeper)
                return f"{new} (before: {old})"
            case "TextButton":
                label = self.inline(node.text, deeper)
                if _kind(node.type) in _URL_BUTTONS:
                    self.link(node.type.url, label, stand_in=A_BUTTON)
                return f"[button: {label}]"
            case kind:
                inner = getattr(node, "text", None)
                parts = getattr(node, "texts", None)
                if inner is None and parts is None:
                    self.incomplete = True
                    return NOT_SHOWN
                words = (
                    self.inline(inner, deeper)
                    if inner is not None
                    else "".join(self.inline(part, deeper) for part in parts or ())
                )
                match kind:
                    case "TextMentionName":
                        self.mention_ids.add(int(node.user_id))
                    case "TextMention":
                        self.mention_texts.append(words)
                    case "TextUrl":
                        self.link(node.url, words)
                    case "TextEmail":
                        self.link(f"mailto:{node.email}", words)
                    case "TextPhone":
                        self.link(f"tel:{node.phone}", words)
                    case "TextAutoUrl" | "TextAutoEmail":
                        self.link(words, words)
                return words


def _capped(lines: list[RichLine]) -> tuple[list[RichLine], bool]:
    """The lines up to `MAX_CHARS` characters, and True when something was left out."""
    kept: list[RichLine] = []
    total = 0
    for line in lines:
        room = MAX_CHARS - total - (1 if kept else 0) - len(line.prefix)
        if len(line.body) > room:
            if room > 0:
                kept.append(dataclasses.replace(line, body=line.body[:room]))
            return kept, True
        kept.append(line)
        total = MAX_CHARS - room + len(line.body)
    return kept, False


def render_rich(content: Any) -> RichContent:
    renderer = _Renderer(content.documents or ())
    lines, cut = _capped(renderer.blocks(content.blocks, 1))
    return RichContent(
        tuple(lines),
        tuple(renderer.refs),
        renderer.incomplete or cut,
        tuple(renderer.links),
        bool(content.documents),
        frozenset(renderer.mention_ids),
        tuple(renderer.mention_texts),
    )
