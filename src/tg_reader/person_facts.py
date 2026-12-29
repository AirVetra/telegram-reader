"""The card of one person (spec 071): the texts, the service part and the answer of
`person_info`.

An excluded or closed person has no card: the access check comes before the profile and the
shared groups are asked for. Excluded and closed shared groups are neither listed nor counted,
and the bio follows the rules of a `chat_info` description.
"""

import re
from dataclasses import dataclass, replace
from pathlib import Path

from tg_reader import service
from tg_reader.chat_facts import clean_about, has_visible_text, names_unknown_chat
from tg_reader.errors import ChatNotFound, InvalidInput, SessionEnded, SignInInvalid
from tg_reader.formatting import INDENT, SEPARATOR, Answer, chat_line, chat_name, header
from tg_reader.names import clean_name
from tg_reader.service import ChatListCache, ChatNote, ClientFactory, Context
from tg_reader.telegram.models import ChatInfo, ChatKind, PersonFacts
from tg_reader.waits import FloodWaiter

MAX_SHOWN_GROUPS = 100

NEEDS_AN_AT_NAME = (
    "Give a chat number, an @name or a t.me link of a person; find_chats finds a person by name."
)
PERSONS_ONLY = "person_info is for persons only; chat_info is for groups and channels."
NOT_FOR_BOTS = "person_info is for persons only, not for bots."
NOT_FOR_SAVED = "person_info is for other persons, not for Saved Messages."
DELETED_ACCOUNT = "This account is deleted."
NO_BIO = "Bio: none, or not visible to you"
NO_SHARED_GROUPS = "Shared groups: none"
MAY_BE_INCOMPLETE = "Telegram may not list every shared group."

_NUMBER = re.compile(r"-?[0-9]{1,19}")  # a longer one is no chat number


def more_shared_groups(left: int) -> str:
    noun = "group is" if left == 1 else "groups are"
    return f"{left} more shared {noun} not shown."


@dataclass(frozen=True)
class PersonResult:
    chat: ChatInfo
    facts: PersonFacts
    about: str  # cleaned, hidden chats replaced, cut
    groups: tuple[ChatInfo, ...]  # every shared group that may be shown


def _asked(chat: str | int) -> str:
    """The input as a number or "@name". Anything else is refused before any request, so a
    plain word never looks up a public account."""
    text = str(chat).strip()
    if _NUMBER.fullmatch(text):
        return text
    if text.startswith("@") and service._PUBLIC_NAME.fullmatch(text[1:]):
        return text
    raise InvalidInput(NEEDS_AN_AT_NAME)


async def _resolve(ctx: Context, waiter: FloodWaiter, text: str) -> ChatInfo:
    """The chat of a number (the chat list only) or of an @name (the chat list, else one
    lookup). Not `service.resolve_sender`: its refusals are those of a search. The access
    check and the kind are the caller's next steps."""
    found: ChatInfo | None
    if not text.startswith("@"):
        found = next((c for c in ctx.chats if c.chat_id == int(text)), None)
    else:
        handle = text[1:].casefold()
        found = next(
            (
                c
                for c in ctx.chats
                if any(name and name.casefold() == handle for name in (c.username, *c.usernames))
            ),
            None,
        )
        if found is None:
            public = await waiter.call(lambda: ctx.client.resolve_sender(text[1:]))
            if public is not None:
                fresh = await service.refresh_context(ctx)  # a chat started a moment ago
                found = next((c for c in fresh.chats if c.chat_id == public.chat_id), public)
    if found is None:
        raise ChatNotFound(text)
    return found


def _check_kind(chat: ChatInfo) -> None:
    if chat.kind is ChatKind.BOT:
        raise InvalidInput(NOT_FOR_BOTS)
    if chat.kind is ChatKind.SAVED_MESSAGES:
        raise InvalidInput(NOT_FOR_SAVED)
    if chat.kind is not ChatKind.PERSON:
        raise InvalidInput(PERSONS_ONLY)
    if chat.deleted:
        raise InvalidInput(DELETED_ACCOUNT)


async def person_info(
    chat: str | int,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    note: ChatNote | None = None,
) -> PersonResult:
    """One profile request and the shared groups of a person who may be read. A failure of
    any request fails the whole call: there is no partial card."""
    text = _asked(chat)
    async with service.call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        try:
            found = await _resolve(ctx, waiter, text)
            if note is not None:
                note.chat = found.chat_id
            ctx = service.current(ctx)
            readable = ctx.access.check(found)
            _check_kind(found)
            facts = await waiter.call(lambda: ctx.client.person_facts(readable))
            if facts.contact is not None:  # a folder by contact type, with the newer state
                ctx.access.check(replace(found, contact=facts.contact))
            if names_unknown_chat(facts.about, ctx.chats):
                ctx = await service.refresh_context(ctx)  # it may be a chat joined a moment ago
            groups = await service.shared_groups(ctx, waiter, found.chat_id)
        except SessionEnded as exc:
            raise SignInInvalid("SignInInvalid") from exc
        by_number = {c.chat_id: c for c in ctx.chats}
        about = clean_about(ctx.access, by_number, facts.about, None)
        about = about if has_visible_text(about) else ""
    return PersonResult(found, facts, about, tuple(groups))


def _person_line(chat: ChatInfo, facts: PersonFacts) -> str:
    """As a chat line, with every public @name and never "not joined"."""
    names = facts.usernames
    if names is None:  # no user entry in the answer: what the chat list knows
        names = tuple(n for n in (chat.username, *chat.usernames) if n)
    parts = [str(chat.chat_id), str(chat.kind), chat_name(chat)]
    parts += [f"@{clean_name(name)}" for name in dict.fromkeys(names)]
    if chat.archived:
        parts.append("archived")
    parts += [f"[{mark}]" for mark in facts.marks]
    return SEPARATOR.join(parts)


def person_info_answer(result: PersonResult) -> Answer:
    """The lines of functional spec 071, section 2; the count is the shown shared groups."""
    chat, facts = result.chat, result.facts
    contact = chat.contact if facts.contact is None else facts.contact
    known = {True: "yes", False: "no", None: "not known"}[contact]
    lines = [header(), _person_line(chat, facts), f"In your contacts: {known}"]
    if result.about:
        lines.append("Bio:")
        lines.extend(INDENT + line for line in result.about.split("\n"))
    else:
        lines.append(NO_BIO)
    shown = result.groups[:MAX_SHOWN_GROUPS]
    lines.append(f"Shared groups: {len(result.groups)}" if result.groups else NO_SHARED_GROUPS)
    lines.extend(chat_line(group) for group in shown)
    if len(result.groups) > len(shown):
        lines.append(more_shared_groups(len(result.groups) - len(shown)))
    lines.append(MAY_BE_INCOMPLETE)
    return Answer("\n".join(lines), len(shown))
