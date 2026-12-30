"""Who read the owner's message: `message_reactions` with `seen_by` (spec 073).

Telegram gives numbers and times only. A name comes from the chat list or, when a reader is
still unknown and not hidden, from one request for the group's members, of which only the
readers are kept. Hidden readers and readers without a name are one common count: a count of
hidden people alone would say that somebody on the exclusion list read the message.
"""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from tg_reader import errors, service
from tg_reader.errors import ChatNotFound, FloodWait, InvalidInput, MessageNotFound, TgError
from tg_reader.formatting import (
    INDENT,
    MAX_ANSWER,
    NO_NAME,
    Answer,
    chat_name,
    count_phrase,
    header,
)
from tg_reader.names import clean_name, display_name
from tg_reader.service import ChatListCache, ChatNote, ClientFactory
from tg_reader.telegram.models import ChatInfo, ChatKind, Member, ReadMark
from tg_reader.waits import FloodWaiter

_GROUPS = (ChatKind.GROUP, ChatKind.SUPERGROUP)


@dataclass(frozen=True)
class Reader:
    name: str
    username: str | None
    date: datetime | None


@dataclass(frozen=True)
class ReadByResult:
    chat: ChatInfo
    message: int
    readers: tuple[Reader, ...]  # newest read first
    unnamed: int  # hidden, or with no known name


async def read_by(
    chat: str | int,
    message: int,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    note: ChatNote | None = None,
) -> ReadByResult:
    """The readers of one message the owner sent to a group. Nothing is marked as read."""
    async with service.call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        target = await service.resolve_chat(ctx, waiter, chat)
        if note is not None:
            note.chat = target.chat_id
        ctx = service.current(ctx)
        readable = ctx.access.check(target)
        if not target.joined:
            raise InvalidInput(errors.READERS_NOT_MEMBER)
        if target.kind is ChatKind.CHANNEL:
            raise InvalidInput(errors.READERS_CHANNEL)
        if target.kind not in _GROUPS:
            raise InvalidInput(errors.READERS_ONE_TO_ONE)
        facts = await service._reader_call(
            chat, waiter, lambda: ctx.client.reaction_facts(readable, message=message)
        )
        if facts is None:
            raise MessageNotFound("MessageNotFound")
        if not facts.outgoing:
            raise InvalidInput(errors.READERS_NOT_OWN)
        marks = await service._reader_call(
            chat, waiter, lambda: ctx.client.read_marks(readable, message=message)
        )
        by_number = {c.chat_id: c for c in ctx.chats}

        def hidden(source: ChatInfo) -> bool:
            return service._name_hidden(ctx.access, by_number, source)

        named: dict[int, tuple[str, str | None]] = {}
        unknown: set[int] = set()
        for mark in marks:
            known = by_number.get(mark.user_id)
            if hidden(known or ChatInfo(mark.user_id, ChatKind.PERSON, "", None, False)):
                continue
            if known is None:
                unknown.add(mark.user_id)
            else:
                named[mark.user_id] = (known.name, known.username)
        if unknown:
            members: dict[int, Member] = {}
            try:
                members = await service._reader_call(
                    chat,
                    waiter,
                    lambda: ctx.client.member_names(readable, frozenset(unknown)),
                )
            except FloodWait:
                pass  # the readers are known already: they stay without the extra names
            except TgError as exc:
                if type(exc) not in (TgError, ChatNotFound):  # sign-in and offline go on up
                    raise
            for number, member in members.items():
                if number in unknown and not hidden(member.source):
                    named[number] = (member.name, member.username)
        return _result(target, message, marks, named)


def _result(
    chat: ChatInfo,
    message: int,
    marks: tuple[ReadMark, ...],
    named: dict[int, tuple[str, str | None]],
) -> ReadByResult:
    """Only named readers keep a name and a time; the others are a number of people."""
    readers = [Reader(*named[m.user_id], m.date) for m in marks if m.user_id in named]
    readers.sort(key=lambda r: 0.0 if r.date is None else -r.date.timestamp())
    return ReadByResult(chat, message, tuple(readers), len(marks) - len(readers))


def _line(reader: Reader) -> str:
    text = INDENT + (display_name(reader.name) or NO_NAME)
    if reader.username:
        text += f" (@{clean_name(reader.username)})"
    if reader.date is not None:
        text += " " + reader.date.astimezone().strftime("%Y-%m-%d %H:%M")
    return text


def read_by_answer(result: ReadByResult) -> Answer:
    title = f'message #{result.message} in "{chat_name(result.chat)}"'
    total = len(result.readers) + result.unnamed
    if not total:
        lines = [header(), f"Telegram lists no readers of {title}.", errors.READERS_CLOSING]
        return Answer("\n".join(lines), 0)
    people = "person" if total == 1 else "people"
    lines = [header(), f"Read {title} ({total} {people}):"]
    size = sum(len(line) + 1 for line in lines)
    shown = 0
    for reader in result.readers:
        line = _line(reader)
        if size + len(line) + 300 > MAX_ANSWER:
            break
        lines.append(line)
        size += len(line) + 1
        shown += 1
    if left := len(result.readers) - shown:
        lines.append(f"{INDENT}and {count_phrase(left, 'more reader')}")
    if result.unnamed:
        who = "person" if result.unnamed == 1 else "people"
        lines.append(f"{INDENT}{result.unnamed} {who} not named (hidden, or the name is not known)")
    lines.append(errors.READERS_CLOSING)
    return Answer("\n".join(lines), shown)
