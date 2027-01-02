"""Reactions to the owner's messages that Telegram still marks as unread: `new_reactions`
(spec 074).

The chat list says which chats hold them; one to three `messages.getUnreadReactions` for each
such chat read them. Nothing is marked as read. The chat list's count only chooses the chats: it is
never printed, because it can count messages of excluded topics.
"""

from __future__ import annotations

import datetime
import functools
import struct
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from tg_reader import errors, marks, service
from tg_reader.access import Readable
from tg_reader.errors import (
    ChatNotFound,
    FloodWait,
    InvalidInput,
    SessionEnded,
    SignInInvalid,
    TgError,
)
from tg_reader.formatting import (
    INDENT,
    MAX_ANSWER,
    NO_NAME,
    Answer,
    chat_name,
    clean_text,
    header,
    message_label,
)
from tg_reader.names import SHORTENED, clean_name, display_name
from tg_reader.reactions import _labels
from tg_reader.service import ChatListCache, ChatNote, ClientFactory, Context
from tg_reader.telegram.models import (
    ChatInfo,
    MessageInfo,
    ReactionEntry,
    UnreadReactionsPage,
)
from tg_reader.waits import FloodWaiter

if TYPE_CHECKING:
    from tg_reader.telegram.reader import TelegramPort

MAX_CHATS = 10  # chats one call asks about
MAX_MESSAGES = 20  # messages of one chat
MAX_PAGES = 3  # pages of one chat, read on only while nothing of it may be shown
MAX_SECONDS = 15.0  # no new chat after this
TEXT_SHOWN = 100  # characters of the owner's own message
_MARK = struct.Struct(">qqq")  # first part's time, last message time, chat number
_LABEL = b"new_reactions continue_from"
_Position = tuple[int, int]  # (minus the time of the chat's last message, chat number)


@dataclass(frozen=True)
class Reacted:
    message: MessageInfo
    named: tuple[ReactionEntry, ...]
    hidden: tuple[str, ...]  # the reaction key of each hidden person, nothing else


@dataclass(frozen=True)
class Block:
    chat: ChatInfo
    messages: tuple[Reacted, ...]
    full: bool


@dataclass(frozen=True)
class NewReactionsResult:
    """`handled`: the position of each chat of the call, in order, with its block (or `None`).
    `not_yet`: chats remain. `failed`: chats Telegram refused. `wait`: a long wait's text.
    `seal` turns a position into the opaque `continue_from`. `moved_since`: in a later part,
    some chat before its point got a message since the first part started."""

    handled: tuple[tuple[_Position, Block | None], ...]
    not_yet: bool
    seal: Callable[[_Position], str]
    failed: tuple[ChatInfo, ...] = ()
    wait: str | None = None
    moved_since: datetime.datetime | None = None


def _position(chat: ChatInfo) -> _Position:
    last = chat.unread.last_date if chat.unread is not None else None
    return (-int(last.timestamp()) if last is not None else 0, chat.chat_id)


async def _read(
    client: TelegramPort, waiter: FloodWaiter, chat: Readable, offset_id: int
) -> UnreadReactionsPage:
    request = functools.partial(
        client.unread_reactions, chat, limit=MAX_MESSAGES, offset_id=offset_id
    )
    return await waiter.call(request)


def _seal(first: int, session: str, position: _Position) -> str:
    """The position can be of a chat that the answer does not show, so it is sealed."""
    return marks.seal_record(_MARK.pack(first, -position[0], position[1]), _LABEL, session)


def _open_mark(text: str) -> tuple[int, _Position]:
    """The first part's time and the position to go on after. Sends nothing."""
    try:
        raw = marks.sealed_record(text, _MARK.size)
        session = service.load_signed_in().session or ""
        first, last, number = _MARK.unpack(marks.open_record(raw, _LABEL, session))
    except marks.MarkInvalid as exc:
        raise InvalidInput(errors.BAD_CONTINUE_FROM) from exc
    return first, (-last, number)


def _candidates(ctx: Context, after: _Position | None) -> list[ChatInfo]:
    """The chats with unread reactions that may be read; excluded and closed ones are out
    before anything else."""
    found = sorted(
        (
            chat
            for chat in ctx.access.filter(ctx.chats)
            if chat.joined and chat.unread is not None and chat.unread.reactions > 0
        ),
        key=_position,
    )
    return found if after is None else [c for c in found if _position(c) > after]


async def new_reactions(
    chat: str | int | None,
    continue_from: str | None,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    note: ChatNote | None = None,
) -> NewReactionsResult:
    """At most `MAX_CHATS` chats, at most `MAX_PAGES` requests each, within `MAX_SECONDS`."""
    if chat is not None and continue_from is not None:
        raise InvalidInput(errors.CHAT_OR_CONTINUE)
    first = int(time.time())  # before the chat list is read
    after: _Position | None = None
    if continue_from is not None:
        first, after = _open_mark(continue_from)
    session = service.load_signed_in().session or ""
    moved_since = None
    if chat is None and cache is not None:
        cache.drop()  # as spec 053: an older list could hide a new reaction without a word
    async with service.call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        if chat is None:
            chats = _candidates(ctx, after)
            if after is not None and any(
                _position(c) <= after and -_position(c)[0] >= first for c in _candidates(ctx, None)
            ):
                moved_since = datetime.datetime.fromtimestamp(first, datetime.UTC)
        else:
            target = await service.resolve_chat(ctx, waiter, chat)
            if note is not None:
                note.chat = target.chat_id
            ctx = service.current(ctx)
            ctx.access.check(target)
            if not target.joined:
                raise InvalidInput(errors.NEW_REACTIONS_NOT_MEMBER)
            chats = [target]
        by_number = {c.chat_id: c for c in ctx.chats}
        deadline = time.monotonic() + MAX_SECONDS
        handled: list[tuple[_Position, Block | None]] = []
        failed: list[ChatInfo] = []
        wait: str | None = None
        for number, item in enumerate(chats):
            if number >= MAX_CHATS or (number and time.monotonic() >= deadline):
                break
            readable = ctx.access.check(item)
            read = functools.partial(_read, ctx.client, waiter, readable)
            try:
                page = await read(0)
                allowed = [m for m in page.items if readable.allows(m.message)]
                pages = 1
                # A page of nothing that may be shown says nothing about the older ones.
                while (
                    not allowed
                    and page.older is not None
                    and pages < MAX_PAGES
                    and time.monotonic() < deadline
                ):
                    page = await read(page.older)
                    allowed = [m for m in page.items if readable.allows(m.message)]
                    pages += 1
            except SessionEnded as exc:
                raise SignInInvalid("SignInInvalid") from exc
            except FloodWait as exc:
                if not handled:
                    raise
                wait = errors.mcp_message_for(exc)
                break
            except TgError as exc:
                if not (type(exc) is TgError or type(exc) is ChatNotFound):
                    raise
                failed.append(item)
                handled.append((_position(item), None))
                continue
            messages = service.hide_excluded_names(
                ctx.access, by_number, item.chat_id, [m.message for m in allowed]
            )
            reacted = []
            for message, found in zip(messages, allowed, strict=True):
                named, hidden = [], []
                for entry in found.reactions:
                    number_of = entry.source.chat_id
                    if number_of != item.chat_id and service._name_hidden(
                        ctx.access, by_number, entry.source
                    ):
                        hidden.append(entry.key)
                    else:
                        named.append(entry)
                reacted.append(Reacted(message, tuple(named), tuple(hidden)))
            # Nothing to show but Telegram holds more: it reads like a refusal. A line of its
            # own would tell that an excluded topic has reactions.
            if not reacted and page.full:
                failed.append(item)
            # A forum always gets the "more may exist" line: only when something was left
            # out, the line would tell of an excluded topic.
            more = page.full or item.forum
            block = Block(item, tuple(reacted), more) if reacted else None
            handled.append((_position(item), block))
    return NewReactionsResult(
        tuple(handled),
        len(handled) < len(chats),
        functools.partial(_seal, first, session),
        tuple(failed),
        wait,
        moved_since,
    )


# --- The answer ------------------------------------------------------------------------------


def _text(message: MessageInfo) -> str:
    text = " ".join(clean_text(message.text).split())
    if not text:
        text = " ".join(message_label(message).split()) or "(no text)"
    return text if len(text) <= TEXT_SHOWN else text[:TEXT_SHOWN] + SHORTENED


def _person(entry: ReactionEntry) -> str:
    text = display_name(entry.name) or NO_NAME
    if entry.username:
        text += f" (@{clean_name(entry.username)})"
    if entry.date is not None:
        text += " " + entry.date.astimezone().strftime("%Y-%m-%d %H:%M")
    return text


def _block(block: Block, labels: dict[str, str]) -> list[str]:
    lines = [f"{block.chat.chat_id}  {chat_name(block.chat)}"]
    for item in block.messages:
        lines.append(f'{INDENT}#{item.message.id} "{_text(item.message)}"')
        for entry in item.named:
            lines.append(f"{INDENT * 2}{labels[entry.key]} {_person(entry)}")
        for key in dict.fromkeys(item.hidden):
            count = item.hidden.count(key)
            who = "a hidden person" if count == 1 else f"{count} hidden people"
            lines.append(f"{INDENT * 2}{labels[key]} {who}")
        if not item.named and not item.hidden:
            lines.append(INDENT * 2 + errors.NEW_REACTIONS_NOT_NAMED)
    if block.full:
        lines.append(INDENT + errors.MORE_NEW_REACTIONS)
    return lines


def _more(mark: str) -> str:
    return f'More chats are not checked yet. To go on, ask again with continue_from "{mark}".'


def _notes(result: NewReactionsResult) -> list[str]:
    """The closing lines that do not depend on where the answer ends."""
    notes = []
    if result.failed:
        names = ", ".join(chat_name(c) for c in result.failed)
        notes.append(f"Could not check: {names}.")
    if result.moved_since is not None:
        since = f"{result.moved_since.astimezone():%Y-%m-%d %H:%M}"
        notes.append(errors.new_reaction_chats_moved(since))
    return notes


def _cut(lines: list[str], room: int) -> list[str]:
    """One chat that alone passes `MAX_ANSWER`: its first lines and the line that says so."""
    kept: list[str] = []
    size = len(INDENT + errors.NEW_REACTIONS_CUT) + 1
    for line in lines:
        size += len(line) + 1
        if size + room > MAX_ANSWER:
            break
        kept.append(line)
    if kept and kept[-1].startswith(f"{INDENT}#"):  # no message without its reactions
        kept.pop()
    return [*kept, INDENT + errors.NEW_REACTIONS_CUT]


def new_reactions_answer(result: NewReactionsResult) -> Answer:
    """The chats in order. An answer that would pass `MAX_ANSWER` stops before a chat and
    gives the mark to go on; a first chat that is too long alone is cut. No count of chats is
    printed."""
    keys = [
        key
        for _, block in result.handled
        if block is not None
        for item in block.messages
        for key in (*(e.key for e in item.named), *item.hidden)
    ]
    labels = _labels(list(dict.fromkeys(keys)))
    body: list[str] = []
    size, shown, cut, filled = 0, 0, False, False
    last: _Position | None = None
    notes = _notes(result)
    # What the header and the closing lines can take; every mark has the same length.
    most = [header(), *notes, result.wait or "", _more(result.seal((0, 0)))]
    room = sum(len(line) + 1 for line in most)
    for position, block in result.handled:
        lines = [] if block is None else _block(block, labels)
        length = sum(len(line) + 1 for line in lines)
        if lines and (filled or size + length + room > MAX_ANSWER):
            if body:
                cut = True
                break
            filled = True  # nothing may follow a cut chat in this answer
            lines = _cut(lines, room)
            length = sum(len(line) + 1 for line in lines)
        body.extend(lines)
        size += length
        shown += sum(line.startswith(f"{INDENT}#") for line in lines)
        last = position
    closing = list(notes)
    if result.wait and not cut:
        closing.append(result.wait)
    if (result.not_yet or cut) and last is not None:
        closing.append(_more(result.seal(last)))
    if body:
        return Answer("\n".join([header(), *body, *closing]), shown)
    if result.failed:
        return Answer("\n".join([header(), *closing]), 0)
    return Answer("\n".join([errors.NO_NEW_REACTIONS, *closing]), 0)
