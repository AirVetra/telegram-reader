"""Who reacted to one message: `message_reactions` (spec 038, backlog B2).

Telegram offers the list of people for some messages only; without it the answer holds the
numbers and says that this does not mean that nobody reacted. A hidden person is counted and
never named, and leaves no name, time or number behind in the result.
"""

import functools
from dataclasses import dataclass, replace
from pathlib import Path

from tg_reader import errors
from tg_reader.errors import MessageNotFound, ReactionsNotMember, TgError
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
from tg_reader.service import (
    PAGE_SIZE,
    ChatListCache,
    ChatNote,
    ClientFactory,
    Context,
    _name_hidden,
    _reader_call,
    call_context,
    current,
    resolve_chat,
)
from tg_reader.telegram.models import (
    ChatInfo,
    ChatKind,
    ReactionCountFacts,
    ReactionEntry,
)
from tg_reader.waits import FloodWaiter

PAID = "p"
MAX_REACTORS = 500  # people one answer looks at (functional 2.1)
MAX_PAGES = 10  # requests one answer sends at most


@dataclass(frozen=True)
class ReactionLine:
    """One reaction of the answer. `named`: the people shown by name. `hidden`: people whose
    name stays hidden (counted, never named; their names, times and numbers are not kept)."""

    key: str
    count: int
    chosen: bool = False
    named: tuple[ReactionEntry, ...] = ()
    hidden: int = 0


@dataclass(frozen=True)
class ReactionsResult:
    """`text`: the whole answer when the message has no reactions to list (no reactions, or
    Saved Messages tags). `numbers`: the closing line of a numbers-only answer."""

    chat: ChatInfo
    message: int
    lines: tuple[ReactionLine, ...] = ()
    numbers: str | None = None
    text: str | None = None


async def message_reactions(
    chat: str | int,
    message: int,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    note: ChatNote | None = None,
) -> ReactionsResult:
    """The reactions of one message of a chat that is not excluded and not closed. The
    refusals come in the order of functional 2.4. The reader only reads: no reaction is put,
    changed or marked as read.
    """
    async with call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        target = await resolve_chat(ctx, waiter, chat)
        if note is not None:
            note.chat = target.chat_id
        ctx = current(ctx)
        readable = ctx.access.check(target)
        if not target.joined:
            raise ReactionsNotMember("ReactionsNotMember")
        facts = await _reader_call(
            chat, waiter, lambda: ctx.client.reaction_facts(readable, message=message)
        )
        if facts is None:
            raise MessageNotFound("MessageNotFound")
        if facts.tags:
            return ReactionsResult(target, message, text=errors.TAGS_NOT_REACTIONS)
        if not facts.counts:
            return ReactionsResult(target, message, text=errors.NO_REACTIONS)
        closing = (
            errors.NUMBERS_ONLY_CHANNEL if target.kind is ChatKind.CHANNEL else errors.NUMBERS_ONLY
        )
        numbers = ReactionsResult(
            target,
            message,
            tuple(ReactionLine(c.key, c.count, c.chosen) for c in facts.counts),
            numbers=closing,
        )
        if target.kind is ChatKind.CHANNEL or not facts.can_see_list:
            return numbers
        if all(c.key == PAID for c in facts.counts):
            return ReactionsResult(target, message, numbers.lines)  # nobody to list
        found: dict[tuple[int, str], ReactionEntry] = {}  # one entry per person and reaction
        offset: str | None = None
        for _ in range(MAX_PAGES):
            if len(found) >= MAX_REACTORS:
                break
            try:
                page = await _reader_call(
                    chat,
                    waiter,
                    functools.partial(
                        ctx.client.reaction_list_page,
                        readable,
                        message=message,
                        offset=offset,
                        limit=min(PAGE_SIZE, MAX_REACTORS - len(found)),
                    ),
                )
            except TgError as exc:
                if type(exc) is TgError and exc.error_name == "BroadcastForbidden":
                    return numbers
                if type(exc) is TgError and exc.error_name == "MsgIdInvalid":
                    raise MessageNotFound("MessageNotFound") from exc
                raise
            for entry in page.entries:
                found.setdefault((entry.source.chat_id, entry.key), entry)
            # an empty page may hold paid reactions only; the same offset again gives no more
            repeated = page.next_offset == offset
            offset = page.next_offset
            if not offset or repeated:
                break
        if not found:  # an offset left over: the list was not read to the end
            return replace(numbers, numbers=errors.LIST_NOT_READ) if offset else numbers
        lines = _by_reaction(ctx, target, facts.counts, list(found.values()))
        return ReactionsResult(target, message, lines)


def _by_reaction(
    ctx: Context,
    target: ChatInfo,
    counts: tuple[ReactionCountFacts, ...],
    entries: list[ReactionEntry],
) -> tuple[ReactionLine, ...]:
    """The people grouped by reaction, in the order of the counts. The chat itself is never
    hidden (an anonymous admin); every other person passes the hidden test once. A reaction
    that is newer than the counts read gets its own line."""
    by_number = {c.chat_id: c for c in ctx.chats}
    verdicts: dict[int, bool] = {}
    named: dict[str, list[ReactionEntry]] = {}
    hidden: dict[str, int] = {}
    for entry in entries:
        number = entry.source.chat_id
        if number not in verdicts:
            verdicts[number] = number != target.chat_id and _name_hidden(
                ctx.access, by_number, entry.source
            )
        if verdicts[number]:
            hidden[entry.key] = hidden.get(entry.key, 0) + 1
        else:
            named.setdefault(entry.key, []).append(entry)
    known = {c.key for c in counts}
    rows = [(c.key, c.count, c.chosen) for c in counts]
    rows += [(key, 0, False) for key in dict.fromkeys(e.key for e in entries) if key not in known]
    return tuple(
        ReactionLine(
            key,
            max(count, len(named.get(key, ())) + hidden.get(key, 0)),  # the list can be newer
            chosen,
            tuple(named.get(key, ())),
            hidden.get(key, 0),
        )
        for key, count, chosen in rows
    )


# --- The answer ------------------------------------------------------------------------------


def _labels(keys: list[str]) -> dict[str, str]:
    """The shown text of each reaction; custom emoji are numbered in the order of the answer."""
    labels: dict[str, str] = {}
    custom = 0
    for key in keys:
        if key.startswith("c:"):
            custom += 1
            labels[key] = f"custom emoji {custom}"
        else:
            labels[key] = clean_name(key.removeprefix("e:"))
    return labels


def _stars_line(count: int) -> str:
    return f"Star reactions: {count_phrase(count, 'Star')}. Who sent them is not shown."


def _person_text(entry: ReactionEntry) -> str:
    text = display_name(entry.name) or NO_NAME
    if entry.username:
        text += f" (@{clean_name(entry.username)})"
    if entry.date is not None:
        text += " " + entry.date.astimezone().strftime("%Y-%m-%d %H:%M")
    return text


def _people_line(line: ReactionLine, shown: int) -> str:
    """The first `shown` names, the hidden people, then "and N more" (no comma before it when
    nothing else is on the line); empty when there is nothing to say."""
    parts = [_person_text(e) for e in line.named[:shown]]
    if line.hidden:
        parts.append(f"{line.hidden} hidden {'person' if line.hidden == 1 else 'people'}")
    more = max(0, line.count - shown - line.hidden)
    if more:
        parts.append(f"and {more} more")
    return INDENT + ", ".join(parts) if parts else ""


def _lines(result: ReactionsResult, shown: list[int]) -> list[str]:
    labels = _labels([row.key for row in result.lines if row.key != PAID])
    lines = [header(), f'Reactions to message #{result.message} in "{chat_name(result.chat)}":']
    for number, row in enumerate(result.lines):
        if row.key == PAID:
            lines.append(_stars_line(row.count))
            continue
        yours = ", including yours" if row.chosen and result.numbers else ""
        lines.append(f"{labels[row.key]}: {count_phrase(row.count, 'reaction')}{yours}")
        if result.numbers is None:
            people = _people_line(row, shown[number])
            if people:
                lines.append(people)
    if result.numbers:
        lines.append(result.numbers)
    return lines


def message_reactions_answer(result: ReactionsResult) -> Answer:
    """Header, the title, one line per reaction with its people, and the closing line of a
    numbers-only answer (functional 2.1, 2.3). When the answer would pass `MAX_ANSWER` (only
    with very long names), whole people move from the end of the last lines into "and N more"."""
    if result.text is not None:
        return Answer(result.text, 0)
    shown = [len(row.named) for row in result.lines]
    text = "\n".join(_lines(result, shown))
    while len(text) > MAX_ANSWER:
        last = max((i for i, count in enumerate(shown) if count), default=None)
        if last is None:
            break
        shown[last] -= 1
        text = "\n".join(_lines(result, shown))
    return Answer(text, sum(shown) if result.numbers is None else 0)
