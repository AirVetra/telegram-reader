"""Facts about a chat, public chats by words and scheduled messages (spec 062): the service
parts and the answers of the tools.

A linked chat that the owner excluded or has not opened is never named, neither in its own
line nor in the free text of the description.
"""

import itertools
import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path

from tg_reader import errors, links, service
from tg_reader.access import Access
from tg_reader.errors import InvalidInput, SessionEnded, SignInInvalid
from tg_reader.formatting import (
    INDENT,
    MAX_ANSWER,
    MAX_TEXT,
    SEPARATOR,
    Answer,
    _answer_counted,
    chat_line,
    chat_name,
    clean_text,
    header,
    message_body,
)
from tg_reader.names import SHORTENED, clean_name, display_name
from tg_reader.service import ChatListCache, ChatNote, ClientFactory
from tg_reader.telegram.models import (
    ChatFacts,
    ChatInfo,
    ChatKind,
    PublicChat,
    ScheduledItem,
)
from tg_reader.waits import FloodWaiter

_GROUPS_AND_CHANNELS = (ChatKind.GROUP, ChatKind.SUPERGROUP, ChatKind.CHANNEL)
# A word of a description without the punctuation around it; "@" stays with its name. "_" is
# punctuation here: no @name starts or ends with it.
_EDGES = re.compile(r"((?:[^\w@＠]|_)*)(.*?)((?:\W|_)*)", re.DOTALL)
# Signs that do not show but can stand inside a written @name. Every rule reads the text twice,
# with the narrow set and with the set of `links`, and hides what either reading finds: a sign
# of the wide set may stand inside a username, or may join it to a neighbouring word.
_NARROW = "[\u00ad\u200b-\u200f\u2060-\u2064\ufeff]"
_UNSEEN = links._UNSEEN.pattern
# A whole run of the signs of an @name; every rule compares such runs, never a part of one.
_RUNS = tuple(rf"((?:[A-Za-z0-9_]|{signs})+)" for signs in (_NARROW, _UNSEEN))
_NAME_RUNS = tuple(re.compile(run) for run in _RUNS)
# What may stand at the edge of a narrow run without being a part of the username in it.
_EDGE_SIGN = re.compile(rf"_|{_NARROW}")
# Words of an address itself: `links.loose_reading` counts them as names, and they are no chat.
_ADDRESS_WORDS = frozenset(
    {"telegram", "telesco", "challegram", "https", "http", "resolve", "domain"}
)
# A word that can be a username.
_USERNAME = re.compile(r"[a-z][a-z0-9_]{3,}")
# An "@name"; directly after a Latin letter or a digit it is an e-mail address.
_AT_NAMES = tuple(re.compile(rf"(?<![A-Za-z0-9])[@＠]{run}") for run in _RUNS)
_DOMAIN_TAIL = re.compile(r"\.[^\W\d_]")  # "@name.ru"
_WEB_ADDRESS = re.compile(r"https?://[^/?#]*([^?#]*)", re.IGNORECASE)
_WEB_WORD = re.compile(r"https?://\S+", re.IGNORECASE)
# Unicode categories of the numeric signs that are no digit: circled numbers, Roman numerals.
_NUMBER_SIGNS = ("No", "Nl")
# An "@name" glued to the end of an address of another site.
_STUCK_NAMES = tuple(re.compile(rf"(?<=[^/\\])[@＠]{run}") for run in _RUNS)
# A Telegram host before a name, also written with spaces around the "/".
_HOST = r"(?<![A-Za-z0-9])(?:https?://)?(?:t\.me|telegram\.(?:me|dog)|telesco\.pe)\s*/\s*"
# Spaces and unseen signs together: one sign between two spaces still shows as a gap.
_GAP = rf"[\s{_UNSEEN[1:-1]}]*"
# The second reading of `_HOST`: also with unseen signs between the letters of the host.
_SPELLED_HOSTS = "|".join(
    f"(?:{_UNSEEN})*".join(map(re.escape, host))
    for host in ("t.me", "telegram.me", "telegram.dog", "telesco.pe")
)
_HOSTS = (_HOST, rf"(?<![A-Za-z0-9])(?:https?://)?(?:{_SPELLED_HOSTS}){_GAP}/{_GAP}")
_HOSTS_AND_NAMES = tuple(
    re.compile(rf"{host}[@＠]?{run}", re.IGNORECASE) for host in _HOSTS for run in _RUNS
)
_TELEGRAM_ADDRESS = re.compile(rf"(?:{_HOST}|tg:/*)[A-Za-z0-9_@＠+/?=&%#.\-]*", re.IGNORECASE)
# Scripts written without spaces between words: a name may stand right next to other letters.
_NO_SPACES = ("CJK", "HIRAGANA", "KATAKANA", "HANGUL", "THAI")
_CHANNEL_NUMBERS = 1_000_000_000_000  # marked number = -(this + the bare channel number)
_HOUR, _DAY = 3600, 86400
DEFAULT_PUBLIC_CHATS, MAX_PUBLIC_CHATS = 20, 50
MAX_WORDS_LENGTH = 100
_CLOSING_ROOM = 600  # the closing lines of a list answer
DEFAULT_SCHEDULED, MAX_SCHEDULED = 50, 100
_SENDER_SHOWN = (ChatKind.GROUP, ChatKind.SUPERGROUP, ChatKind.CHANNEL)
# The repeat periods Telegram allows, in seconds, and their words.
_PERIODS = {
    _DAY: "day",
    7 * _DAY: "week",
    14 * _DAY: "2 weeks",
    30 * _DAY: "month",
    91 * _DAY: "3 months",
    182 * _DAY: "6 months",
    365 * _DAY: "year",
}


@dataclass(frozen=True)
class ScheduledResult:
    chat: ChatInfo
    items: tuple[ScheduledItem, ...]  # all that are left after `after_message`
    limit: int


@dataclass(frozen=True)
class PublicChatsResult:
    shown: tuple[PublicChat, ...]
    more: int  # more chats that may be shown
    limit: int
    cut: bool = False  # spec 075: Telegram gave a part of its list only


@dataclass(frozen=True)
class ChatFactsResult:
    chat: ChatInfo
    facts: ChatFacts
    about: str  # cleaned, hidden chats replaced, cut
    linked: ChatInfo | None  # the chat-list entry when the owner is in it
    linked_hidden: bool


async def chat_info(
    chat: str | int,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    note: ChatNote | None = None,
) -> ChatFactsResult:
    """One facts request for a group or channel that may be read."""
    async with service.call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        found = await service.resolve_chat(ctx, waiter, chat)
        if note is not None:
            note.chat = found.chat_id
        ctx = service.current(ctx)
        readable = ctx.access.check(found)
        if found.kind not in _GROUPS_AND_CHANNELS:
            raise InvalidInput(errors.NOT_GROUP_OR_CHANNEL)
        try:
            facts = await waiter.call(lambda: ctx.client.chat_facts(readable))
            linked, hidden = facts.linked, False
            new_linked = linked is not None and all(c.chat_id != linked.chat_id for c in ctx.chats)
            if new_linked or names_unknown_chat(facts.about, ctx.chats):
                ctx = await service.refresh_context(ctx)  # it may be a chat joined a moment ago
        except SessionEnded as exc:
            raise SignInInvalid("SignInInvalid") from exc
        by_number = {c.chat_id: c for c in ctx.chats}
        if linked is not None:
            linked = by_number.get(linked.chat_id, linked)
            # A kind that is only a guess is checked for both kinds (lean closed).
            readings = () if linked.kind_known else service._numbered(linked.chat_id)
            hidden = service._chat_hidden(ctx.access, by_number, (linked, *readings))
            by_number.setdefault(linked.chat_id, linked)
        about = clean_about(ctx.access, by_number, facts.about, linked if hidden else None)
        if readable.skip_topics:  # the only scheduled message may be in an excluded topic
            facts = replace(facts, has_scheduled=False)
    return ChatFactsResult(found, facts, about, linked, hidden)


def names_unknown_chat(text: str, chats: list[ChatInfo]) -> bool:
    """True when `text` has an @name or a Telegram address that no chat of `chats` carries. It
    may name a chat that was joined a moment ago, so the caller takes a new chat list before
    `clean_about`."""
    about = clean_text(text)
    names = {name.casefold() for chat in chats for name in _usernames(chat)}
    numbers = {chat.chat_id for chat in chats}
    patterns = (*_AT_NAMES, *_HOSTS_AND_NAMES)
    written = (_plain_name(m[1]) for p in patterns for m in _every(p, about))
    if any(name and name not in names for name in written):
        return True
    if any(name and name not in names for name in map(_plain_name, _glued(about))):
        return True
    return any(_names_unknown(word, names, numbers) for word in about.split())


def _glued(about: str) -> Iterator[str]:
    """The names that stand as `_STUCK_NAMES` in an address of another site."""
    for word in _WEB_WORD.finditer(about):
        if links._is_telegram(word[0]):
            continue
        for found in (m for p in _STUCK_NAMES for m in _every(p, word[0])):
            if not (found[0][-1] != "_" and _DOMAIN_TAIL.match(word[0], found.end())):
                yield found[0][1:]


def _names_unknown(word: str, names: set[str], numbers: set[int]) -> bool:
    """`names_unknown_chat` for one address, read both ways that `clean_about` reads it."""
    if any(
        (target.username is not None and target.username not in names)
        or (target.chat_id is not None and not numbers & {target.chat_id, target.channel_id})
        for target in links.chat_targets(word)
    ):
        return True
    loose_names, loose_numbers = links.loose_reading(word)
    return any(
        name not in names and name not in _ADDRESS_WORDS and _USERNAME.fullmatch(name)
        for name in loose_names
    ) or bool(loose_numbers - numbers)


def has_visible_text(text: str) -> bool:
    """False for a text of spaces and of signs that show nothing."""
    return any(
        not (char.isspace() or char == "\u2800" or links._UNSEEN.match(char))
        and unicodedata.category(char) not in ("Cc", "Cf")
        for char in text
    )


def clean_about(
    access: Access,
    by_number: dict[int, ChatInfo],
    text: str,
    linked_hidden: ChatInfo | None,
    hidden_names: frozenset[str] | None = None,
) -> str:
    """The description, or a bio (spec 071), with every address of a hidden chat replaced.
    Telegram sends no link positions with it, so it is searched as text. Every rule reads the
    same original text and gives places; then each place is replaced once. No rule sees what
    another one changed.
    The cut is made last, so it cannot leave a part of a hidden @name.
    `hidden_names`: what `hidden_usernames` gave, for a caller that cleans many texts."""
    about = clean_text(text)
    if hidden_names is None:
        hidden_names = hidden_usernames(access, by_number)
    hidden = set(hidden_names)
    spans: list[tuple[int, int]] = []
    web_paths: list[range] = []  # of other sites: an "@name" there is a page of that site
    for part in re.finditer(r"\S+", about):
        edges = _EDGES.fullmatch(part[0])
        if edges is None or not edges[2]:
            continue
        core, start = edges[2], part.start() + edges.start(2)
        if service._address_hidden(access, by_number, core):
            spans.append((start, start + len(core)))
        web = _WEB_ADDRESS.match(core)
        if web is not None and not links._is_telegram(core):
            web_paths.append(range(start + web.start(1), start + web.end(1)))
    if linked_hidden is not None:
        hidden |= {name.casefold() for name in _usernames(linked_hidden)}
        spans += _linked_places(about, linked_hidden)
    spans += (
        span
        for span, start in _name_spans(about, hidden)
        if start is None or not any(start in path for path in web_paths)
    )
    spans += _composed_places(about, hidden, linked_hidden, web_paths)
    about = _replaced(about, spans).strip()
    return about if len(about) <= MAX_TEXT else about[:MAX_TEXT] + SHORTENED


def _name_spans(about: str, hidden: set[str]) -> Iterator[tuple[tuple[int, int], int | None]]:
    """Where an "@name" or a Telegram address of a hidden username stands. The second value is
    the start of an "@name", which is not one inside the path of another site; else `None`."""
    at_names = [*_AT_NAMES]
    stuck: list[re.Pattern[str]] = []  # "@name" glued to the end of an address of another site
    hosts_and_names = [*_HOSTS_AND_NAMES]
    # A pattern costs time to build, so only for the names whose letters are there in this order.
    # "\u0130" and "\u0131" are an "i" for a pattern that ignores case.
    plain = re.sub(_UNSEEN, "", about).replace("\u0130", "i").replace("\u0131", "i").casefold()
    for name in (name for name in hidden if name in plain):
        at_names.append(re.compile(rf"(?<![A-Za-z0-9])[@＠]{_spelled(name)}", re.IGNORECASE))
        hosts_and_names += (
            re.compile(rf"{host}[@＠]?{_spelled(name)}", re.IGNORECASE) for host in _HOSTS
        )
        # An address that begins directly after the "@name" makes one run of the two.
        hosts_and_names.append(
            re.compile(
                rf"(?<![A-Za-z0-9])[@＠](?:{_UNSEEN})*({_signed(name)})"
                rf"(?=(?:{_UNSEEN})*https?://)",
                re.IGNORECASE,
            )
        )
        stuck.append(re.compile(rf"(?<=[^/\\])[@＠]{_spelled(name)}", re.IGNORECASE))
    for found in (m for p in at_names for m in _every(p, about)):
        if _plain_name(found[1]) in hidden and not (
            found[1][-1] != "_" and _DOMAIN_TAIL.match(about, found.end())
        ):
            yield found.span(), found.start()
    for p in hosts_and_names:
        for found in _every(p, about):
            if _plain_name(found[1]) in hidden:
                yield found.span(), None
    for word in _WEB_WORD.finditer(about) if stuck else ():
        if links._is_telegram(word[0]):
            continue
        for found in (m for p in stuck for m in _every(p, word[0])):
            if not (found[1][-1] != "_" and _DOMAIN_TAIL.match(word[0], found.end())):
                yield (word.start() + found.start(), word.start() + found.end()), None


def _joins(piece: str, char: str) -> bool:
    """True when NFKC makes of `piece` and `char` something else than of each alone."""
    alone = unicodedata.normalize("NFKC", piece) + unicodedata.normalize("NFKC", char)
    return unicodedata.normalize("NFKC", piece + char) != alone


def _parted(text: str, end: int) -> int:
    """Where the next separate accent stands when only unseen signs part it from `end`, else
    `end`."""
    over = end
    while over < len(text) and links._UNSEEN.match(text[over]):
        over += 1
    return over if over < len(text) and unicodedata.combining(text[over]) else end


def _composed(
    text: str, keep_numbers: bool = False, over_unseen: bool = False
) -> tuple[str, list[int], list[int]]:
    """`text` in NFKC (accent signs joined to their letters, full width made plain), and for
    each of its characters where the piece of `text` that gave it starts and ends.
    `keep_numbers`: a circled number or a like sign stays, so that it does not turn into a
    digit of the word beside it. `over_unseen`: unseen signs between a letter and its accent
    are left out."""
    folded: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    start = 0
    while start < len(text):
        end = start + 1
        # A piece is normalised once, not once per mark: a long run of marks stays cheap.
        # A piece that begins with an unseen sign has no letter: looking on from every such
        # sign would take time with the square of their number.
        joins_over = over_unseen and not links._UNSEEN.match(text[start])
        while end < len(text):
            if unicodedata.combining(text[end]):
                end += 1
            elif joins_over and (accent := _parted(text, end)) > end:
                end = accent + 1
            elif _joins(text[start:end], text[end]):
                end += 1
            else:
                break
        piece = text[start:end]
        if over_unseen and any(map(unicodedata.combining, piece)):
            piece = piece[0] + links._UNSEEN.sub("", piece[1:])
        if not (keep_numbers and unicodedata.category(text[start]) in _NUMBER_SIGNS):
            piece = unicodedata.normalize("NFKC", piece)
        folded.append(piece)
        starts += [start] * len(piece)
        ends += [end] * len(piece)
        start = end
    return "".join(folded), starts, ends


def _parts_an_accent(text: str) -> bool:
    """True when an unseen sign stands directly before a separate accent."""
    return any(
        unicodedata.combining(char) and links._UNSEEN.match(before)
        for before, char in zip(text, text[1:], strict=False)
    )


def _composed_places(
    about: str, hidden: set[str], linked_hidden: ChatInfo | None, web_paths: list[range]
) -> list[tuple[int, int]]:
    """The places that only a composed, plain width reading of the text and of the hidden
    linked chat's name finds, as places of `about`. The text around them does not change.
    Text and name are always composed in the same way; the places of all ways count."""
    name = None if linked_hidden is None else linked_hidden.name
    plain_name = name is None or unicodedata.normalize("NFKC", name) == name
    parted = _parts_an_accent(about) or (name is not None and _parts_an_accent(name))
    if plain_name and not parted and unicodedata.is_normalized("NFKC", about):
        return []
    numbers = any(unicodedata.category(char) in _NUMBER_SIGNS for char in about)
    places: list[tuple[int, int]] = []
    for keep_numbers, over_unseen in itertools.product(
        (False, True) if numbers else (False,),
        (False, True) if parted else (False,),
    ):
        folded, starts, ends = _composed(about, keep_numbers, over_unseen)
        found = [
            span
            for span, start in _name_spans(folded, hidden)
            if start is None or not any(starts[start] in path for path in web_paths)
        ]
        if linked_hidden is not None and name is not None:
            composed = _composed(name, keep_numbers, over_unseen)[0]
            found += _linked_places(folded, replace(linked_hidden, name=composed))
        places += ((starts[first], ends[last - 1]) for first, last in found)
    return places


def hidden_usernames(access: Access, by_number: dict[int, ChatInfo]) -> frozenset[str]:
    """The @names, casefolded, of the chats of the list that are excluded or closed."""
    return frozenset(
        name.casefold()
        for chat in by_number.values()
        if (chat.username or chat.usernames) and service._chat_hidden(access, by_number, (chat,))
        for name in _usernames(chat)
    )


def _spelled(name: str) -> str:
    """A pattern for `name` with unseen signs anywhere in it, up to the first other sign that no
    username holds. Both run readings miss it when one sign stands inside the name and another
    joins a word to it."""
    return rf"(?:{_UNSEEN})*({_signed(name)})_*(?![A-Za-z0-9_])"


def _signed(chars: str) -> str:
    """A pattern for `chars` with unseen signs anywhere between them."""
    return f"(?:{_UNSEEN})*".join(map(re.escape, chars))


def _usernames(chat: ChatInfo) -> list[str]:
    return [name for name in dict.fromkeys((chat.username, *chat.usernames)) if name]


def _plain_name(run: str) -> str:
    return re.sub(_UNSEEN, "", run).strip("_").casefold()


def _every(pattern: re.Pattern[str], text: str) -> Iterator[re.Match[str]]:
    """The match at every start, also inside an earlier one: a match that is refused does not
    use up its text."""
    found = pattern.search(text)
    while found is not None:
        yield found
        found = pattern.search(text, found.start() + 1)


def _replaced(text: str, spans: list[tuple[int, int]]) -> str:
    """`text` with every span as "a hidden chat"; spans that overlap or touch are one."""
    joined: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if joined and start <= joined[-1][1]:
            joined[-1] = (joined[-1][0], max(joined[-1][1], end))
        else:
            joined.append((start, end))
    pieces: list[str] = []
    done = 0
    for start, end in joined:
        pieces += (text[done:start], errors.HIDDEN_CHAT)
        done = end
    return "".join(pieces) + text[done:]


def _linked_places(about: str, chat: ChatInfo) -> list[tuple[int, int]]:
    """Where a hidden linked chat stands: its usernames also without "@", its number and its
    full name."""
    spans: list[tuple[int, int]] = []
    names = {name.casefold() for name in _usernames(chat)}
    for run in (m for p in _NAME_RUNS for m in p.finditer(about)):
        if _plain_name(run[0]) in names:
            start = run.start()
            spans.append((start - (about[start - 1 : start] in ("@", "＠")), run.end()))
    for name in names:
        spelled = re.compile(rf"(?<![A-Za-z0-9_])_*{_spelled(name)}", re.IGNORECASE)
        for found in _every(spelled, about):
            start = found.start()
            spans.append((start - (about[start - 1 : start] in ("@", "＠")), found.end()))
    number = -chat.chat_id - _CHANNEL_NUMBERS
    if number > 0:
        written = re.compile(rf"(?<![0-9])(?:-?100)?{number}(?![0-9])")
        spans += (found.span() for found in written.finditer(about))
        signs = f"(?:{_UNSEEN})*"
        prefix = rf"(?:(?:-{signs})?{_signed('100')}{signs})?"
        signed = re.compile(rf"(?<![0-9]){prefix}{_signed(str(number))}(?![0-9])")
        spans += (m.span() for m in _every(signed, about) if re.search(_UNSEEN, m[0]))
    return spans + _name_places(about, display_name(chat.name))


def _script(char: str) -> str:
    return unicodedata.name(char, "").partition(" ")[0]


def _one_word(left: str, right: str) -> bool:
    """True when two neighbouring characters belong to one word."""
    if not (left.isalnum() and right.isalnum()):
        return False
    scripts = _script(left), _script(right)
    if any(script in _NO_SPACES for script in scripts):
        return False
    # A circled number or a like sign is numeric and no digit: it does not join a word.
    return left.isdecimal() or right.isdecimal() or scripts[0] == scripts[1]


def _name_places(about: str, name: str) -> list[tuple[int, int]]:
    """The full name of a chat, in any case and spacing, also with unseen signs inside it. Not
    where it is a part of a longer word or username, of an "@name", or of a Telegram address: a
    hidden username or address has its own rule. A name without a letter or digit is not
    searched."""
    if not any(char.isalnum() for char in name):
        return []
    inner: set[int] = set()  # the places inside a username, where no name starts or ends
    for run in _NAME_RUNS[0].finditer(about):  # the narrow reading blocks less
        signs = [at for at, char in enumerate(run[0], run.start()) if not _EDGE_SIGN.match(char)]
        if signs:
            inner.update(range(signs[0] + 1, signs[-1] + 1))
    # A name that is a whole Telegram address itself has no other rule that finds it.
    addresses = (
        []
        if _TELEGRAM_ADDRESS.fullmatch(re.sub(_UNSEEN, "", name))
        else [found.span() for found in _TELEGRAM_ADDRESS.finditer(about)]
    )
    pattern = re.compile(r"\s*".join(map(re.escape, name.split())), re.IGNORECASE)
    matches = list(_every(pattern, about))
    # A second reading, only where the text or the name holds an unseen sign: else the first
    # one is as before.
    in_name = re.search(_UNSEEN, name)
    words = [word for word in (re.sub(_UNSEEN, "", word) for word in name.split()) if word]
    if any(char.isalnum() for word in words for char in word):
        signed = re.compile(_GAP.join(map(_signed, words)), re.IGNORECASE)
        matches += (m for m in _every(signed, about) if in_name or re.search(_UNSEEN, m[0]))
    spans: list[tuple[int, int]] = []
    for found in matches:
        start, end = found.span()
        if (
            start in inner
            or end in inner
            or (start and _one_word(about[start - 1], about[start]))
            or (end < len(about) and _one_word(about[end - 1], about[end]))
            or (about[start - 1 : start] in ("@", "＠") and _NAME_RUNS[0].fullmatch(found[0]))
            or any(first <= start and end <= last for first, last in addresses)
        ):
            continue
        spans.append((start, end))
    return spans


def _count(number: int, word: str) -> str:
    return f"{number} {word}" if number == 1 else f"{number} {word}s"


def _delete_time(seconds: int) -> str:
    if seconds % _DAY == 0:
        return _count(seconds // _DAY, "day")
    if seconds % _HOUR == 0:
        return _count(seconds // _HOUR, "hour")
    return _count(seconds, "second")


def chat_info_answer(result: ChatFactsResult) -> Answer:
    """The lines of functional spec 3.1, in their order."""
    chat, facts = result.chat, result.facts
    first = SEPARATOR.join([chat_line(chat), *(f"[{mark}]" for mark in facts.marks)])
    lines = [header(), first]
    if result.about:
        lines.append("Description:")
        lines.extend(INDENT + line for line in result.about.split("\n"))
    else:
        lines.append("Description: none")
    channel = chat.kind is ChatKind.CHANNEL
    members = "not given by Telegram" if facts.members is None else str(facts.members)
    lines.append(f"{'Subscribers' if channel else 'Members'}: {members}")
    if facts.online is not None:
        lines.append(f"Online now: {facts.online}")
    if chat.kind is not ChatKind.GROUP:
        label = "Discussion group" if channel else "Linked channel"
        if result.linked_hidden:
            linked = errors.HIDDEN_CHAT
        elif result.linked is None:
            linked = "none"
        else:
            linked = chat_line(result.linked)
        lines.append(f"{label}: {linked}")
    if chat.kind is ChatKind.SUPERGROUP:
        slow = f"one message every {facts.slow_mode} seconds" if facts.slow_mode else "off"
        lines.append(f"Slow mode: {slow}")
    if facts.forum:
        lines.append("Topics: yes")
    if facts.join_request:
        lines.append("Joining needs the approval of an admin")
    if facts.hidden_history and chat.joined:
        lines.append("Messages from before you joined are hidden")
    if facts.protected or chat.protected:
        lines.append("Saving and forwarding are switched off")
    if facts.delete_after:
        lines.append(f"New messages are deleted after {_delete_time(facts.delete_after)}")
    if facts.paid_stars and facts.paid_stars > 0:
        lines.append(f"A message to this group costs {facts.paid_stars} Stars")
    if facts.has_scheduled:
        lines.append("Scheduled messages: yes (`scheduled_messages` shows them)")
    return Answer("\n".join(lines), 1)


async def search_public_chats(
    words: str,
    limit: int,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
) -> PublicChatsResult:
    """One `contacts.search`. Excluded and closed chats leave before the limit and any count."""
    wanted = words.strip().removeprefix("@").strip()
    if not 1 <= len(wanted) <= MAX_WORDS_LENGTH:
        raise InvalidInput(errors.PUBLIC_SEARCH_WORDS)
    if not 1 <= limit <= MAX_PUBLIC_CHATS:
        raise InvalidInput(errors.ASK_PUBLIC_CHATS)
    async with service.call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        try:
            found = await waiter.call(lambda: ctx.client.search_public_chats(wanted))
        except SessionEnded as exc:
            raise SignInInvalid("SignInInvalid") from exc
        shown, more = await _open_public_chats(ctx, found, limit)
    return PublicChatsResult(shown, more, limit)


async def _open_public_chats(
    ctx: service.Context, found: tuple[PublicChat, ...], limit: int
) -> tuple[tuple[PublicChat, ...], int]:
    """The first `limit` of the chats that may be shown, and how many more may be."""
    listed = {c.chat_id for c in ctx.chats}
    if any(item.chat.chat_id not in listed for item in found):
        ctx = await service.refresh_context(ctx)  # it may be a chat joined a moment ago
    by_number = {c.chat_id: c for c in ctx.chats}
    open_chats: list[PublicChat] = []
    for item in found:
        known = by_number.get(item.chat.chat_id)
        chat = item.chat if known is None else replace(known, marks=item.chat.marks)
        if ctx.access.try_check(chat) is not None:
            open_chats.append(PublicChat(chat, item.members))
    return tuple(open_chats[:limit]), max(0, len(open_chats) - limit)


def _public_line(item: PublicChat) -> str:
    parts = [chat_line(item.chat), *(f"[{mark}]" for mark in item.chat.marks)]
    if item.members is not None:
        noun = "subscriber" if item.chat.kind is ChatKind.CHANNEL else "member"
        parts.append(_count(item.members, noun))
    return SEPARATOR.join(parts)


def search_public_chats_answer(result: PublicChatsResult) -> Answer:
    """The lines of functional spec 3.2. With nothing to show, no Telegram text is in it."""
    if not result.shown:
        return Answer(f"{errors.NO_PUBLIC_CHATS}\n\n{errors.PUBLIC_SEARCH_CLOSING}", 0)
    lines = [header()]
    size = len(lines[0])
    for item in result.shown:
        line = _public_line(item)
        if size + 1 + len(line) + _CLOSING_ROOM > MAX_ANSWER:
            break
        lines.append(line)
        size += 1 + len(line)
    shown = len(lines) - 1
    left = result.more + len(result.shown) - shown
    if left:
        at_limit = result.limit >= MAX_PUBLIC_CHATS or shown < len(result.shown)
        lines.append(errors.more_public_chats(left, at_limit=at_limit))
    lines.extend(("", errors.PUBLIC_SEARCH_CLOSING))
    return Answer("\n".join(lines), shown)


async def scheduled_messages(
    chat: str | int | None,
    limit: int,
    after_message: int | None,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    note: ChatNote | None = None,
) -> ScheduledResult:
    """One schedule request for one chat; without `chat`, the reminders of Saved Messages."""
    if not 1 <= limit <= MAX_SCHEDULED:
        raise InvalidInput(errors.ASK_SCHEDULED)
    if after_message is not None and after_message < 1:
        raise InvalidInput(errors.BAD_AFTER_SCHEDULED)
    async with service.call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        if chat is None:
            saved = (c for c in ctx.chats if c.kind is ChatKind.SAVED_MESSAGES)
            found = next(saved, None)
            if found is None:
                raise InvalidInput(errors.NO_SAVED_MESSAGES)
        else:
            found = await service.resolve_chat(ctx, waiter, chat)
        if note is not None:
            note.chat = found.chat_id
        ctx = service.current(ctx)
        readable = ctx.access.check(found)
        if not found.joined:
            raise InvalidInput(errors.SCHEDULED_NOT_MEMBER)
        try:
            items = await waiter.call(lambda: ctx.client.scheduled_messages(readable))
        except SessionEnded as exc:
            raise SignInInvalid("SignInInvalid") from exc
        left = sorted(
            (item for item in items if readable.allows(item.message)),
            key=lambda item: (item.message.date, item.message.id),
        )
        if after_message is not None:
            numbers = [item.message.id for item in left]
            if after_message not in numbers:
                raise InvalidInput(errors.SCHEDULE_NUMBER_GONE)
            left = left[numbers.index(after_message) + 1 :]
        by_number = {c.chat_id: c for c in ctx.chats}
        messages = service.hide_excluded_names(
            ctx.access, by_number, found.chat_id, [item.message for item in left[:limit]]
        )
        messages = await service.label_topics(ctx, waiter, found, messages)
        shown = [replace(item, message=m) for item, m in zip(left, messages, strict=False)]
    return ScheduledResult(found, (*shown, *left[len(shown) :]), limit)


def _repeat_words(seconds: int) -> str:
    if words := _PERIODS.get(seconds):
        return words
    return f"{seconds // _DAY} days" if seconds % _DAY == 0 else f"{seconds} seconds"


def _scheduled_block(chat: ChatInfo, item: ScheduledItem) -> str:
    msg = item.message
    when = msg.date.astimezone().strftime("%Y-%m-%d %H:%M")
    if item.when_online:
        planned = "planned for when the person comes online"
    elif item.processing:
        planned = f"a video in processing, about {when}"
    else:
        planned = f"planned {when}"
    first = [f"#{msg.id}", planned]
    if chat.kind in _SENDER_SHOWN and (sender := display_name(msg.sender_name)):
        if msg.sender_username:
            sender += f" (@{clean_name(msg.sender_username)})"
        first.append(sender)
    if item.repeat:
        first.append(f"repeats every {_repeat_words(item.repeat)}")
    lines = [SEPARATOR.join(first)]
    if msg.topic is not None:
        name = display_name(msg.topic.name or "") or None
        lines.append(errors.topic_label(name, msg.topic.number))
    lines.append(message_body(msg, scheduled=True))
    return "\n".join(lines)


def scheduled_messages_answer(result: ScheduledResult) -> Answer:
    """The `scheduled_messages` answer; a cut by `limit` or by size says how to go on."""
    chat, items = result.chat, result.items
    saved = chat.kind is ChatKind.SAVED_MESSAGES
    if not items:
        return Answer(errors.NO_REMINDERS if saved else errors.NO_SCHEDULED, 0)
    where = f"{chat_name(chat)} (chat {chat.chat_id})"
    page = items[: result.limit]

    def closing(shown: int) -> str:
        return errors.more_scheduled(len(items) - shown, page[shown - 1].message.id)

    return _answer_counted(
        [_scheduled_block(chat, item) for item in page],
        len(items) > len(page),
        closing,
        head=errors.scheduled_in(where + (", reminders" if saved else "")),
    )
