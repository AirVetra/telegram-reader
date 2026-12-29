"""The morning digest: `morning_digest` (spec 069, section 3).

One call opens one connection and reads the chat list once. People come first, then mentions,
then channels: channels get only the room and the time that is left. The rules of the waiting
view, the waiting messages and the mention check are called from `waiting.py` and
`waiting_words.py`, not copied. Only requests that the reader already sends are used, and
nothing is marked as read.

`continue_from` holds no names and no texts: the start of the first part and, for the groups and
for the channels, the chat number handled last. Both are gone through by chat number, an order
that a new message does not change, so no part repeats or skips a chat.
"""

import datetime
import functools
import logging
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from tg_reader import errors, morning_offer
from tg_reader.digest import _GONE_ERRORS, could_not_read_line
from tg_reader.errors import (
    InvalidInput,
    LongWait,
    NotAnswering,
    Offline,
    SessionEnded,
    SignInInvalid,
    TgError,
    Unanswered,
)
from tg_reader.formatting import (
    NO_NAME,
    Answer,
    chat_name,
    clean_text,
    header,
    message_body,
    message_label,
)
from tg_reader.names import SHORTENED, display_name
from tg_reader.service import (
    ChatListCache,
    ClientFactory,
    Context,
    _folder_members,
    _hidden_page,
    _pick_folder,
    _whole_count,
    call_context,
    is_muted,
)
from tg_reader.telegram.models import ChatInfo, ChatKind, MessageInfo, NotifyDefaults
from tg_reader.waiting import (
    MENTION_TEXT,
    MentionLine,
    MentionsResult,
    _collect_group_mentions,
    _mention_candidates,
    _shown_lines,
    _unanswered_in,
    choose_waiting,
    mention_line,
    needs_request,
    validate_waiting,
)
from tg_reader.waiting_words import WaitingEntry, WordsPart, WordsResult, _entry_text, _read
from tg_reader.waits import FloodWaiter

_log = logging.getLogger(__name__)

DEFAULT_HOURS = 24  # the period of the channels
MAX_HOURS = 168
PEOPLE_HOURS = 14 * 24
MAX_PEOPLE = 15  # chats of each side
PER_CHAT = 3  # waiting messages of one chat
MENTION_HOURS = 7 * 24
MAX_GROUPS = 30  # groups checked in one call
MAX_GROUP_MENTIONS = 3  # mentions shown of one group
MAX_NAMED_FORUMS = 10
MAX_CHANNELS = 30  # channels read in one call
POSTS_PER_CHANNEL = 2
CHANNEL_READ = 30  # messages asked of one channel: two posts may be two albums of 10
POST_TEXT = 200  # characters of one post
MAX_ANSWER = 30_000
MAX_BLOCK = 8_000  # one group of mentions
BUDGET = 60.0  # seconds of work; Telegram's waits are not counted
MAX_VOICE = 3

_GROUP_KINDS = (ChatKind.GROUP, ChatKind.SUPERGROUP)
_VOICE_LABEL = "[voice message"
_START, _DONE = "s", "e"
_POSITION = rf"{_START}|{_DONE}|-?[0-9]{{1,20}}"
_CURSOR = re.compile(rf"m1\.([0-9]{{1,10}})\.({_POSITION})\.({_POSITION})")
# Room kept for what is not a chat: the header, the section titles and the "Left out" lines.
_FIXED_ROOM = 1_500
_VOICE_ROOM = 400

WAITING_FOR_YOU = errors.WAITING_FOR_YOU
YOU_WAIT_FOR = "You wait for:"
VOICE_HEAD = (
    "Voice messages of people who wait; read them with voice_text, and quote one only when it "
    "holds a question or a request:"
)
MENTIONS_HEAD = "Mentions:"
NEWS_HEAD = "News:"
LEFT_OUT = "Left out:"


@dataclass(frozen=True)
class Cursor:
    """Where the next part goes on. `first`: when the first part started (the periods count
    from there). `groups`, `channels`: "s" nothing handled, "e" all handled, else the number
    of the last chat handled."""

    first: int
    groups: str
    channels: str

    def text(self) -> str:
        return f"m1.{self.first}.{self.groups}.{self.channels}"


def parse_cursor(text: str) -> Cursor | None:
    found = _CURSOR.fullmatch(text)
    if found is None:
        return None
    return Cursor(int(found[1]), found[2], found[3])


def _after(position: str, chat_id: int) -> bool:
    """Is `chat_id` still to be handled?"""
    if position == _START:
        return True
    return position != _DONE and chat_id > int(position)


@dataclass(frozen=True)
class Query:
    since_hours: int
    channels: str  # "all", "none" or the name of a folder
    cursor: Cursor | None
    for_duet: bool
    scheduled: bool


def validate(
    since_hours: int | float | None,
    channels: str | None,
    continue_from: str | None,
    for_duet: bool,
    scheduled: bool,
) -> Query:
    """Before any connection."""
    hours = DEFAULT_HOURS
    if since_hours is not None:
        hours = _whole_count(since_hours, 1, MAX_HOURS, errors.BAD_MORNING_HOURS)
    wanted = "all" if channels is None else channels.strip()
    if not wanted:
        raise InvalidInput(errors.BAD_MORNING_CHANNELS)
    if wanted.casefold() in ("all", "none"):
        wanted = wanted.casefold()
    cursor = None
    if continue_from is not None:
        cursor = parse_cursor(continue_from)
        if cursor is None:
            raise InvalidInput(errors.BAD_MORNING_CONTINUE)
    return Query(hours, wanted, cursor, for_duet, scheduled)


def validate_offer(
    offer: str,
    since_hours: int | float | None,
    channels: str | None,
    continue_from: str | None,
    scheduled: bool,
) -> str:
    """A call with `offer` only stores the answer: another input would be dropped."""
    answer = offer.strip().lower()
    if answer not in morning_offer.ANSWERS:
        raise InvalidInput(errors.BAD_MORNING_OFFER)
    if scheduled or any(value is not None for value in (since_hours, channels, continue_from)):
        raise InvalidInput(errors.MORNING_OFFER_ALONE)
    return answer


@dataclass(frozen=True)
class VoiceMessage:
    chat_id: int
    message_id: int
    date: datetime.datetime


@dataclass(frozen=True)
class MorningResult:
    """Text blocks, one per chat, so an answer that is cut keeps whole entries."""

    query: Query
    for_you: tuple[str, ...] = ()
    for_them: tuple[str, ...] = ()
    mentions: tuple[str, ...] = ()
    news: tuple[str, ...] = ()
    voice: tuple[VoiceMessage, ...] = ()
    shown: int = 0  # messages, mentions and posts (the call log)
    people_left: int = 0  # waiting chats that are not shown
    unchecked: frozenset[bool] = frozenset()  # as in `_People`
    topic_forums: bool = False  # a forum with an excluded topic is in no unread count
    groups_unread: int = 0
    groups_muted: int = 0
    groups_left: int = 0  # still to be checked for mentions
    groups_failed: int = 0
    mentions_capped: int = 0
    mentions_miscounted: int = 0
    channels_left: int = 0
    channels_muted: int = 0
    bots_unread: int = 0
    gone: int = 0
    new_since: int = 0  # handled chats with a message since the first part
    notes: tuple[str, ...] = ()
    wait_stop: str | None = None
    lost: bool = False  # the connection was lost, so this part stopped
    mentions_lost: bool = False  # ... before the mention part was done
    next_from: str | None = None
    first: datetime.datetime | None = None


class _Work:
    """The clock and the room of one call."""

    def __init__(self, waiter: FloodWaiter, clock: Callable[[], float], room: int) -> None:
        self.waiter = waiter
        self.clock = clock
        self.room = room
        self.began = clock()
        self.waited = waiter.waited
        self.units = 0  # chats read in the mention and channel parts

    def over(self, budget: float = BUDGET) -> bool:
        return self.clock() - self.began - (self.waiter.waited - self.waited) >= budget

    def take(self, block: str) -> bool:
        if len(block) + 2 > self.room:  # blocks are joined with an empty line
            return False
        self.room -= len(block) + 2
        return True


async def morning_digest(
    query: Query,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    now: datetime.datetime | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> MorningResult:
    now = now or datetime.datetime.now(datetime.UTC)
    cursor = query.cursor
    first = now
    if cursor is not None:
        first = min(datetime.datetime.fromtimestamp(cursor.first, datetime.UTC), now)
    if cache is not None:
        cache.drop()  # a kept list could hide a new message; this call reads it once
    room = MAX_ANSWER - _FIXED_ROOM - _VOICE_ROOM
    if query.for_duet and cursor is None:
        room -= len(morning_offer.NOTE_TEXT) + 2
    if not query.scheduled and cursor is None:
        room -= len(morning_offer.OFFER_TEXT) + 2
    folder = query.channels not in ("all", "none")
    async with call_context(
        client_factory, waiter, exclusion_path, cache, read_folders=folder
    ) as ctx:
        try:
            rule = _pick_folder(ctx, query.channels) if folder else None
            defaults = await waiter.call(ctx.client.notify_defaults)
            pool = ctx.access.filter(ctx.chats)  # first, so an excluded chat is in no number
            # The chat list counts a forum as a whole, so what is unread or new there may be
            # in an excluded topic: such a forum is left out of those counts.
            topic_forums = {c.chat_id for c in pool if ctx.access.excluded_topics(c)}
            work = _Work(waiter, clock, room)
            people = _People()
            if cursor is None:
                people = await _people(ctx, work, pool, query, defaults, now)
            groups = _Groups(position=_START if cursor is None else cursor.groups)
            start = first - datetime.timedelta(hours=MENTION_HOURS)
            candidates = sorted(_mention_candidates(ctx, None), key=lambda c: c.chat_id)
            if people.wait is None and not people.lost:
                await _mentions(ctx, work, groups, candidates, start, defaults, now)
            channels = _Channels(position=_START if cursor is None else cursor.channels)
            since = first - datetime.timedelta(hours=query.since_hours)
            unread = [] if query.channels == "none" else _unread_channels(pool, since)
            if rule is not None:
                members = {c.chat_id for c in _folder_members(rule, pool, defaults)}
                unread = [c for c in unread if c.chat_id in members]
            muted = [c for c in unread if is_muted(c, defaults)]
            wanted = sorted(
                (c for c in unread if not is_muted(c, defaults)), key=lambda c: c.chat_id
            )
            wait = people.wait or groups.wait
            mentions_lost = people.lost or groups.lost
            if query.channels == "none":
                channels.position = _DONE
            # Also when groups are left: news must not wait for the last part.
            elif wait is None and not mentions_lost:
                await _channels(ctx, work, channels, wanted, since)
        except SessionEnded as exc:
            raise SignInInvalid("SignInInvalid") from exc

    wait = wait or channels.wait
    groups_left = sum(
        needs_request(c, start) for c in candidates if _after(groups.position, c.chat_id)
    )
    channels_left = sum(_after(channels.position, c.chat_id) for c in wanted)
    next_from = None
    if groups.position != _DONE or channels.position != _DONE:
        next_from = Cursor(int(first.timestamp()), groups.position, channels.position).text()
    new_since = 0
    if cursor is not None:
        handled = [c for c in candidates if not _after(cursor.groups, c.chat_id)]
        handled += [c for c in wanted if not _after(cursor.channels, c.chat_id)]
        new_since = sum(
            1
            for c in handled
            if c.chat_id not in topic_forums
            and c.unread is not None
            and c.unread.last_date is not None
            and c.unread.last_date >= first
        )
    unread_groups = [
        c
        for c in pool
        if c.kind in _GROUP_KINDS and c.chat_id not in topic_forums and _has_unread(c)
    ]
    return MorningResult(
        query,
        for_you=people.for_you,
        for_them=people.for_them,
        mentions=tuple(groups.blocks),
        news=tuple(channels.blocks),
        voice=people.voice,
        shown=people.shown + groups.shown + channels.shown,
        people_left=people.left,
        unchecked=people.unchecked,
        topic_forums=bool(topic_forums),
        groups_unread=len(unread_groups),
        groups_muted=sum(is_muted(c, defaults) for c in unread_groups),
        groups_left=groups_left,
        groups_failed=groups.failed,
        mentions_capped=groups.capped,
        mentions_miscounted=groups.miscounted,
        channels_left=channels_left,
        channels_muted=len(muted),
        bots_unread=sum(1 for c in pool if c.kind is ChatKind.BOT and _has_unread(c)),
        gone=people.gone + channels.gone,
        new_since=new_since,
        notes=tuple(groups.notes),
        wait_stop=wait,
        lost=mentions_lost or channels.lost,
        mentions_lost=mentions_lost,
        next_from=next_from,
        first=first,
    )


def _has_unread(chat: ChatInfo) -> bool:
    return chat.unread is not None and (chat.unread.count > 0 or chat.unread.marked_unread)


# --- people (functional 3.1) -----------------------------------------------------------------


@dataclass(frozen=True)
class _People:
    for_you: tuple[str, ...] = ()
    for_them: tuple[str, ...] = ()
    voice: tuple[VoiceMessage, ...] = ()
    shown: int = 0
    left: int = 0
    gone: int = 0
    wait: str | None = None
    lost: bool = False
    unchecked: frozenset[bool] = frozenset()  # the sides (`for_you`) with a chat not shown


async def _people(
    ctx: Context,
    work: _Work,
    pool: list[ChatInfo],
    query: Query,
    defaults: NotifyDefaults,
    now: datetime.datetime,
) -> _People:
    """The chats that wait, as `waiting_chats` shows them; with `for_duet` also the chats where
    the owner waits. When all do not fit, each shows fewer messages before a chat is left out."""
    limits = validate_waiting(MAX_PEOPLE, since_hours=PEOPLE_HOURS, now=now)
    for_you, for_them = choose_waiting(pool, limits, now)
    if not query.for_duet:
        for_them = []
    chosen = [(chat, True) for chat in for_you[:MAX_PEOPLE]]
    chosen += [(chat, False) for chat in for_them[:MAX_PEOPLE]]
    over = max(0, len(for_you) - MAX_PEOPLE) + max(0, len(for_them) - MAX_PEOPLE)
    if not chosen:
        return _People()
    entries, unread, gone, wait, lost = await _read(ctx, work.waiter, chosen, PER_CHAT, work.clock)
    work.units += len(entries)  # a later long wait keeps what was read here
    result = WordsResult((), (), WordsPart(), WordsPart(), PER_CHAT, defaults, now, limited=True)
    texts: list[str] = []
    keep = PER_CHAT
    for keep in range(PER_CHAT, 0, -1):
        texts = [_entry_text(entry, result, keep) for entry in entries]
        if sum(len(text) + 2 for text in texts) <= work.room:
            break
    fitted = 0
    for text in texts:
        if not work.take(text):
            break
        fitted += 1
    kept: Sequence[WaitingEntry] = entries[:fitted]
    return _People(
        tuple(t for e, t in zip(kept, texts, strict=False) if e.for_you),
        tuple(t for e, t in zip(kept, texts, strict=False) if not e.for_you),
        _voice(entries[:fitted]),
        sum(len(entry.messages[:keep]) for entry in kept),
        over + len(unread) + len(entries) - fitted,
        len(gone),
        wait,
        lost,
        frozenset([for_you for _, for_you in unread] + gone)
        | {entry.for_you for entry in entries[fitted:]},
    )


def _voice(entries: Sequence[WaitingEntry]) -> tuple[VoiceMessage, ...]:
    """The waiting voice messages of the chats where the other person wrote last, newest first."""
    found = [
        VoiceMessage(entry.chat.chat_id, message.id, message.date)
        for entry in entries
        if entry.for_you
        for message in entry.messages
        if (message.media_label or "").startswith(_VOICE_LABEL)
    ]
    return tuple(sorted(found, key=lambda v: (-v.date.timestamp(), v.chat_id, -v.message_id)))


# --- mentions (functional 3.1) ---------------------------------------------------------------


@dataclass
class _Groups:
    """What the mention part found; `position` is where the next part goes on."""

    position: str
    blocks: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    shown: int = 0
    failed: int = 0
    capped: int = 0
    miscounted: int = 0
    wait: str | None = None
    lost: bool = False


def _mention_block(
    lines: Sequence[MentionLine], more: int, result: MentionsResult, keep: int
) -> str:
    parts = [
        f"{mention_line(line, result)}\n{message_body(line.message, max_text=MENTION_TEXT)}"
        for line in lines[:keep]
    ]
    more += len(lines) - len(lines[:keep])
    if more:
        parts.append(errors.morning_more_mentions(more))
    return "\n".join(parts)


async def _mentions(
    ctx: Context,
    work: _Work,
    groups: _Groups,
    candidates: list[ChatInfo],
    start: datetime.datetime,
    defaults: NotifyDefaults,
    now: datetime.datetime,
) -> None:
    """Muted groups too. A group that the chat list shows as having nothing costs no request."""
    todo = [c for c in candidates if _after(groups.position, c.chat_id)]
    by_id = {chat.chat_id: chat for chat in ctx.chats}
    facts = MentionsResult((), 0, 0, False, True, defaults, now)
    requested = named = 0
    for chat in todo:
        if not needs_request(chat, start):
            groups.position = str(chat.chat_id)
            continue
        if requested >= MAX_GROUPS or (requested and work.over()):
            return
        requested += 1
        block = None
        listed = left_topics = 0
        cut = low = False
        try:
            hits, cut, low = await _collect_group_mentions(ctx, work.waiter, chat, start, ctx.me)
            if hits:
                open_ones, complete, left_topics, groups.wait = await _unanswered_in(
                    ctx, work.waiter, chat, hits, lambda: work.over()
                )
                if not complete:
                    groups.failed += 1
                if not complete or (not chat.forum and len(open_ones) < len(hits)):
                    cut = low = False
                if open_ones:
                    newest = sorted(open_ones, key=lambda m: (-m.date.timestamp(), -m.id))
                    chosen = [(chat, m) for m in newest[:MAX_GROUP_MENTIONS]]
                    named += chat.forum
                    lines, wait = await _shown_lines(
                        ctx,
                        work.waiter,
                        by_id,
                        chosen,
                        ask_names=groups.wait is None and named <= MAX_NAMED_FORUMS,
                    )
                    groups.wait = groups.wait or wait
                    more = len(open_ones) - len(lines)
                    for keep in range(len(lines), -1, -1):
                        block, listed = _mention_block(lines, more, facts, keep), keep
                        if len(block) <= MAX_BLOCK:
                            break
        except LongWait as exc:
            if not work.units:
                raise  # nothing was read: the usual wait text
            groups.wait = exc.time_text
            return
        except Offline as exc:
            if not work.units:
                if not isinstance(exc, (Unanswered, NotAnswering)):
                    raise  # nothing was read: the usual connection text
                # Telegram may never answer for this group, and it was the first read of the
                # part: kept, it would stop every next part. It is counted as not checked.
                groups.failed += 1
                groups.position = str(chat.chat_id)
            groups.lost = True
            return  # else the group, also a half-checked one, is checked in the next part
        except TgError as exc:
            if type(exc) is not TgError:
                raise
            _log.warning("mention check failed: %s", exc.error_name)
            groups.failed += 1
        if block is not None:
            if not work.take(block):
                return  # the group goes to the next part
            groups.blocks.append(block)
            groups.shown += listed
        work.units += 1
        groups.capped += cut
        groups.miscounted += low
        if left_topics:
            since = start.astimezone().isoformat(timespec="minutes")
            name = display_name(chat.name) or NO_NAME
            groups.notes.append(errors.mention_topics_left(left_topics, name, chat.chat_id, since))
        groups.position = str(chat.chat_id)
        if groups.wait is not None:
            return
    groups.position = _DONE


# --- channels (functional 3.1) ---------------------------------------------------------------


@dataclass
class _Channels:
    """What the channel part found; `position` as in `_Groups`."""

    position: str
    blocks: list[str] = field(default_factory=list)
    shown: int = 0
    gone: int = 0
    wait: str | None = None
    lost: bool = False


def _unread_channels(pool: list[ChatInfo], since: datetime.datetime) -> list[ChatInfo]:
    """Channels with unread posts in the period; muted ones are still in this list."""
    return [
        chat
        for chat in pool
        if chat.kind is ChatKind.CHANNEL
        and chat.unread is not None
        and chat.unread.count > 0
        and chat.unread.last_date is not None
        and chat.unread.last_date >= since
    ]


def _albums(messages: Sequence[MessageInfo]) -> list[list[MessageInfo]]:
    """Posts, newest first: the items of one album are one post."""
    posts: list[list[MessageInfo]] = []
    by_album: dict[int, list[MessageInfo]] = {}
    for message in messages:
        if message.service:
            continue
        if message.album is not None and message.album in by_album:
            by_album[message.album].append(message)
            continue
        post = [message]
        posts.append(post)
        if message.album is not None:
            by_album[message.album] = post
    return posts


def _post_words(post: list[MessageInfo]) -> tuple[MessageInfo, str] | None:
    """The item that carries the words of a post, and its line cut; `None` without words. The
    label ("[photo]") is before the words and not part of the cut; a poll's label holds its
    question, so it is words itself."""
    for message in post:
        words = " ".join(clean_text(message.text).split())
        label = message_label(message)
        if message.poll is not None or message.checklist is not None:
            words, label = " ".join(f"{label} {words}".split()), ""
        if not words:
            continue
        if len(words) > POST_TEXT:
            words = words[:POST_TEXT] + SHORTENED
        return message, f"{label} {words}".strip()
    return None


def _channel_block(
    chat: ChatInfo, messages: Sequence[MessageInfo], more: bool
) -> tuple[str | None, int]:
    """The two newest posts with words: time, link and words only. No reactions, counts,
    buttons or addresses under words."""
    posts = _albums(messages)
    if more and len(posts) > 1 and posts[-1][0].album is not None:
        posts.pop()  # its other items, and maybe its words, were not read
    lines: list[str] = []
    shown = without = 0
    for post in posts:
        found = _post_words(post)
        if found is None:
            without += 1
            continue
        if shown == POSTS_PER_CHANNEL:
            more = True
            continue
        message, words = found
        when = message.date.astimezone().strftime("%Y-%m-%d %H:%M")
        link = display_name(message.link) if message.link else "no link"
        lines.append(f"- {when}  {link}\n  {words}")
        shown += 1
    if without:
        lines.append(errors.posts_without_text(without))
    if more:
        lines.append(errors.MORNING_MORE_POSTS)
    if not lines:
        return None, 0
    head = f"In: {chat_name(chat)} (chat {chat.chat_id})"
    if chat.archived:
        head += ", archived"
    return "\n".join([head, *lines]), shown


async def _channels(
    ctx: Context,
    work: _Work,
    channels: _Channels,
    wanted: list[ChatInfo],
    since: datetime.datetime,
) -> None:
    reads = 0
    for chat in wanted:
        if not _after(channels.position, chat.chat_id):
            continue
        readable = ctx.access.try_check(chat)
        if readable is None:  # `wanted` is filtered already
            continue
        if reads >= MAX_CHANNELS or (work.units and work.over()):
            return
        mark = (chat.unread.inbox_read_max if chat.unread is not None else None) or 0
        reads += 1
        try:
            page = await work.waiter.call(
                functools.partial(
                    ctx.client.read_messages,
                    readable,
                    limit=CHANNEL_READ + 1,  # one more, to know that the page cut the period
                    before=None,
                    since=since,
                    after=mark,
                )
            )
        except LongWait as exc:
            if not work.units:
                raise
            channels.wait = exc.time_text
            return
        except Offline:
            if not work.units:
                raise
            channels.lost = True
            return
        except TgError as exc:
            if type(exc) is not TgError:
                raise
            if exc.error_name not in _GONE_ERRORS:
                _log.warning("channel read failed: %s", exc.error_name)
            channels.gone += 1
        else:
            hidden = _hidden_page(ctx, chat.chat_id, page)
            # Not `page.more`: with `after` it is also true for an unread post older than
            # the period, and then a whole album at the end would be dropped.
            cut = len(page.messages) > CHANNEL_READ
            block, shown = _channel_block(chat, hidden.messages[:CHANNEL_READ], cut)
            if block is not None:
                if not work.take(block):
                    return  # the channel goes to the next part
                channels.blocks.append(block)
                channels.shown += shown
        work.units += 1
        channels.position = str(chat.chat_id)
    channels.position = _DONE


# --- the answer (functional 3.1, 3.3) ----------------------------------------------------------


def _voice_section(result: MorningResult, speech_ready: bool) -> str | None:
    """The numbers for `voice_text`. A scheduled run without the speech model says nothing:
    the lines of the messages show the voice message, and no download is offered."""
    if not result.voice or (result.query.scheduled and not speech_ready):
        return None
    by_chat: dict[int, list[int]] = {}
    for voice in result.voice[:MAX_VOICE]:
        by_chat.setdefault(voice.chat_id, []).append(voice.message_id)
    lines = [VOICE_HEAD]
    lines += [f"chat {chat}: messages {numbers}" for chat, numbers in by_chat.items()]
    if (more := len(result.voice) - MAX_VOICE) > 0:
        lines.append(errors.more_voice_messages(more))
    return "\n".join(lines)


def _section(title: str, blocks: Sequence[str], empty: str | None) -> list[str]:
    if not blocks:
        return [] if empty is None else [f"{title}\n{empty}"]
    return [f"{title}\n{blocks[0]}", *blocks[1:]]


def _empty(first_part: bool, for_you: bool, result: MorningResult) -> str | None:
    """What a side without entries says: "None." only when all of it was read."""
    if not first_part:
        return None
    return errors.MORNING_NOT_CHECKED if for_you in result.unchecked else errors.PART_EMPTY


def _left_out(result: MorningResult) -> str:
    """Always there: how much is not covered, and how to go on."""
    lines = []
    if result.people_left:
        lines.append(errors.morning_people_left(result.people_left))
    if result.groups_unread:
        lines.append(errors.morning_groups_unread(result.groups_unread, result.groups_muted))
    if result.topic_forums:  # said whether or not such a forum has anything new
        lines.append(errors.MORNING_TOPIC_FORUMS)
    if result.groups_left:
        lines.append(errors.morning_groups_left(result.groups_left))
    if result.groups_failed:
        lines.append(errors.could_not_check(result.groups_failed))
    if result.mentions_capped:
        lines.append(errors.capped_mention_groups(result.mentions_capped))
    if result.mentions_miscounted:
        lines.append(errors.miscounted_mention_groups(result.mentions_miscounted))
    lines.extend(result.notes)
    if result.query.channels == "none":
        lines.append(errors.MORNING_NO_CHANNELS)
    else:
        if result.channels_left:
            lines.append(errors.morning_channels_left(result.channels_left))
        if result.channels_muted:
            lines.append(errors.morning_channels_muted(result.channels_muted))
        if result.query.channels != "all":
            lines.append(errors.MORNING_ONE_FOLDER)
    if result.bots_unread:
        lines.append(errors.morning_bots_unread(result.bots_unread))
    if result.gone:
        lines.append(could_not_read_line(result.gone))
    if result.new_since and result.first is not None:
        moment = f"{result.first.astimezone():%Y-%m-%d %H:%M}"
        lines.append(errors.morning_new_since(result.new_since, moment))
    if result.wait_stop is not None:
        lines.append(errors.morning_wait(result.wait_stop))
    if result.lost:
        lines.append(errors.LOST_STOP)
    if not lines:
        first_part = result.query.cursor is None
        lines.append(
            errors.MORNING_NOTHING_LEFT if first_part else errors.MORNING_NOTHING_LEFT_HERE
        )
    if result.next_from is not None:
        lines.append(errors.morning_next_part(result.next_from))
    return "\n".join([LEFT_OUT, *lines])


def morning_answer(result: MorningResult, *, offer: bool, speech_ready: bool) -> Answer:
    """Header, people, voice, mentions, news, what is left out, then the reader's own texts;
    the offer is last."""
    first_part = result.query.cursor is None
    blocks: list[str] = []
    blocks += _section(WAITING_FOR_YOU, result.for_you, _empty(first_part, True, result))
    if result.query.for_duet:
        blocks += _section(YOU_WAIT_FOR, result.for_them, _empty(first_part, False, result))
    voice = _voice_section(result, speech_ready)
    if voice is not None:
        blocks.append(voice)
    partly = bool(
        result.groups_left
        or result.groups_failed
        or result.mentions_capped
        or result.mentions_miscounted
        or result.notes  # a wait in the channels says nothing about the groups
        or result.mentions_lost
    )
    none = errors.MORNING_NOT_CHECKED if partly else errors.PART_EMPTY
    said = first_part or result.mentions_lost
    blocks += _section(MENTIONS_HEAD, result.mentions, none if said else None)
    news_unread = result.lost and result.channels_left > 0
    blocks += _section(NEWS_HEAD, result.news, errors.MORNING_NOT_CHECKED if news_unread else None)
    if result.for_you or result.for_them or result.mentions or result.news or result.notes:
        blocks.insert(0, header())
    blocks.append(_left_out(result))
    if result.query.for_duet and first_part:
        blocks.append(morning_offer.NOTE_TEXT)
    if offer:
        blocks.append(morning_offer.OFFER_TEXT)
    return Answer("\n\n".join(blocks), result.shown)
