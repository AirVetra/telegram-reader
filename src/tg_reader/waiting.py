"""The waiting views: `waiting_chats` (spec 028, B5) and `unanswered_mentions` (spec 031, B4).

Both tools live in this one module (choice, order and answer text), so the specs built in
parallel touch `service.py` and `formatting.py` as little as possible. The rules they share
with specs 019 and 022 are called, not copied: `_is_unanswered`, `_within_limits`,
`_is_sent`, `_is_read`, `unanswered_line`, `waiting_text`.

No new Telegram request type: the overview reads only the dialog pass and the mute defaults;
unanswered mentions sends `messages.search` (`SearchRequest`) per open group with an empty
query and the "mentions me" filter (`TelegramPort.mentions_page`), then per group the
owner-as-sender searches of specs 012 and 018.
"""

import datetime
import functools
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from tg_reader import errors
from tg_reader.errors import ChatNotFound, InvalidInput, TgError
from tg_reader.formatting import MAX_ANSWER, NO_NAME, SEPARATOR, Answer, header, unanswered_line
from tg_reader.names import display_name
from tg_reader.service import (
    MAX_HOURS,
    SEARCH_BUDGET,
    ChatListCache,
    ClientFactory,
    Context,
    ReadState,
    UnansweredQuery,
    UnansweredResult,
    _is_read,
    _is_sent,
    _is_unanswered,
    _of_excluded_topic,
    _unanswered_order,
    _within_limits,
    call_context,
    current,
    hide_excluded_names,
    is_muted,
    label_topics,
    parse_period,
    resolve_chat,
)
from tg_reader.telegram.models import (
    ChatInfo,
    ChatKind,
    Me,
    MessageInfo,
    NotifyDefaults,
    topic_of,
)
from tg_reader.waits import FloodWaiter

_log = logging.getLogger(__name__)

MAX_WAITING_LIMIT = 50  # chats per part (functional 2.1)
_CLOSING_MARGIN = 30


# --- The waiting overview (B5, functional 2.1, 2.2; tech spec 2.3) ---------------------------


@dataclass(frozen=True)
class WaitingLine:
    """One chat of "Waiting for them": `read` is the read state of the owner's last message."""

    chat: ChatInfo
    read: bool


@dataclass(frozen=True)
class WaitingResult:
    """`for_you` is a whole `UnansweredResult`, so its lines are the spec 019 lines word for word.
    `for_them`: at most `limit`; `more_for_them`: the chats beyond them."""

    for_you: UnansweredResult
    for_them: tuple[WaitingLine, ...]
    more_for_them: int
    limited: bool
    defaults: NotifyDefaults
    now: datetime.datetime


def validate_waiting(
    limit: int,
    since_hours: int | None = None,
    since: str | None = None,
    min_waiting_hours: int | None = None,
    now: datetime.datetime | None = None,
) -> UnansweredQuery:
    """Check the arguments before any connection (tech spec 2.3): `limit` 1–50, both period
    inputs, `since_hours` range, `min_waiting_hours` range, then `since` parsed."""
    if not 1 <= limit <= MAX_WAITING_LIMIT:
        raise InvalidInput(errors.ASK_SENT_CHATS)
    _check_period_inputs(since_hours, since, min_waiting_hours)
    start = parse_period(since_hours, since, now)  # an unreadable `since` fails here
    min_wait = None if min_waiting_hours is None else datetime.timedelta(hours=min_waiting_hours)
    limited = since_hours is not None or since is not None or min_waiting_hours is not None
    return UnansweredQuery(limit, start, min_wait, limited)


def _check_period_inputs(
    since_hours: int | None, since: str | None, min_waiting_hours: int | None
) -> None:
    if since_hours is not None and since is not None:
        raise InvalidInput(errors.BOTH_PERIOD_ARGUMENTS)
    if since_hours is not None and not 1 <= since_hours <= MAX_HOURS:
        raise InvalidInput(errors.BAD_HOURS)
    if min_waiting_hours is not None and not 1 <= min_waiting_hours <= MAX_HOURS:
        raise InvalidInput(errors.BAD_HOURS)


async def waiting_chats(
    limit: int,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    now: datetime.datetime | None = None,
    *,
    since_hours: int | None = None,
    since: str | None = None,
    min_waiting_hours: int | None = None,
) -> WaitingResult:
    """Both sides of the owner's one-to-one chats from one dialog pass (spec 028, B5).

    Excluded and closed chats are removed first. No read time request: "Waiting for them"
    says "read" or "not read yet" from the pass (functional decision 2).
    """
    now = now or datetime.datetime.now(datetime.UTC)
    query = validate_waiting(limit, since_hours, since, min_waiting_hours, now)
    async with call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        defaults = await waiter.call(ctx.client.notify_defaults)
        pool = ctx.access.filter(ctx.chats)
    for_you = sorted(
        (chat for chat in pool if _is_unanswered(chat) and _within_limits(chat, query, now)),
        key=_unanswered_order,
    )
    for_them = sorted(
        (chat for chat in pool if _is_sent(chat) and _within_limits(chat, query, now)),
        key=_unanswered_order,
    )
    shown_you = tuple(for_you[: query.limit])
    shown_them = tuple(WaitingLine(chat, _is_read(chat)) for chat in for_them[: query.limit])
    you = UnansweredResult(shown_you, len(for_you) - len(shown_you), query.limited, defaults, now)
    return WaitingResult(
        you, shown_them, len(for_them) - len(shown_them), query.limited, defaults, now
    )


def waiting_them_line(line: WaitingLine, result: WaitingResult) -> str:
    """`<chat number>  <name>  sent <time>  waiting <time>  read|not read yet`, then ", muted"
    and ", archived" (functional 2.1)."""
    chat = line.chat
    last = (chat.unread.last_date if chat.unread else None) or result.now  # set for these
    text = SEPARATOR.join(
        [
            str(chat.chat_id),
            display_name(chat.name) or NO_NAME,
            f"sent {last.astimezone():%Y-%m-%d %H:%M}",
            f"waiting {errors.waiting_text(result.now - last)}",
            str(ReadState.READ if line.read else ReadState.NOT_READ),
        ]
    )
    if is_muted(chat, result.defaults):
        text += ", muted"
    if chat.archived:
        text += ", archived"
    return text


def waiting_chats_answer(result: WaitingResult) -> Answer:
    """Header, "Waiting for you:" with its lines (or "None.") and "more" line, then "Waiting for
    them:" the same way; both empty: the no-match text without a header. `shown` counts chat
    lines only (the call log, functional Terms). The 40,000-character cap cuts at a whole line
    and the "more" numbers count the lines it dropped."""
    you = result.for_you
    if not you.chats and not result.for_them:
        text = errors.NO_WAITING_WITH_LIMITS if result.limited else errors.NO_WAITING
        return Answer(text, 0)
    you_lines = [unanswered_line(chat, you) for chat in you.chats]
    them_lines = [waiting_them_line(line, result) for line in result.for_them]
    budget = _Budget(len(header()))
    parts = [header(), errors.WAITING_FOR_YOU]
    budget.used += 1 + len(errors.WAITING_FOR_YOU)
    # Room for the second heading, one line or "None." and both "more" lines.
    tail = len(errors.WAITING_FOR_THEM) + len(errors.more_unanswered(10**6)) * 2 + 4
    shown_you = budget.take(parts, you_lines, reserve=tail + _CLOSING_MARGIN)
    _close_part(parts, shown_you, you.more + len(you_lines) - shown_you)
    budget.used = len("\n".join(parts))
    parts.append(errors.WAITING_FOR_THEM)
    budget.used += 1 + len(errors.WAITING_FOR_THEM)
    reserve = len(errors.more_unanswered(10**6)) + _CLOSING_MARGIN
    shown_them = budget.take(parts, them_lines, reserve=reserve)
    _close_part(parts, shown_them, result.more_for_them + len(them_lines) - shown_them)
    return Answer("\n".join(parts), shown_you + shown_them)


def _close_part(parts: list[str], shown: int, left: int) -> None:
    if not shown and not left:
        parts.append(errors.PART_EMPTY)
    if left:
        parts.append(errors.more_unanswered(left))


@dataclass
class _Budget:
    """Characters used so far in one answer (the 40,000-character cap)."""

    used: int

    def take(self, parts: list[str], lines: list[str], *, reserve: int) -> int:
        """Append whole lines while they fit; the first line of a part always goes in."""
        shown = 0
        for line in lines:
            if shown and self.used + 1 + len(line) + reserve > MAX_ANSWER:
                break
            parts.append(line)
            self.used += 1 + len(line)
            shown += 1
        return shown


# --- Unanswered mentions in groups (spec 031, B4; functional 2.1–2.5, 2.8) ------------------

MENTION_DEFAULT_HOURS = 168  # the last 7 days (functional 2.1)
MAX_MENTION_LIMIT = 50
MENTION_PAGE = 100  # hits per mention search page
MAX_MENTION_PAGES_PER_GROUP = 3  # pages one group's mention search may take (decision 2)
MAX_MENTION_GROUPS = 30  # groups checked per call (functional 2.3, decision 1)
OWNER_SCAN = 20  # the owner's newest messages looked at per check (decision 3)
MAX_NAMED_GROUPS = 10  # groups with topics whose topic names are asked (decision 4)
_GROUP_KINDS = (ChatKind.GROUP, ChatKind.SUPERGROUP)


@dataclass(frozen=True)
class MentionQuery:
    """`start`: the given period, else 168 hours before now. `defaulted`: no period was given
    (the no-match text names 7 days). `limited`: a period, a waiting limit or a group was
    given (the no-match text is then "with these limits")."""

    limit: int
    start: datetime.datetime
    min_wait: datetime.timedelta | None
    limited: bool
    defaulted: bool


@dataclass(frozen=True)
class MentionLine:
    """One listed mention: its group, the message (topic label and hidden sender applied)
    and `kind`, "mention" or "reply" (functional 2.1)."""

    chat: ChatInfo
    message: MessageInfo
    kind: str


@dataclass(frozen=True)
class MentionsResult:
    """`lines`: at most `limit`. `more`: unanswered mentions beyond them. `not_checked`: open
    groups that were not checked (beyond the cap, out of time or refused by Telegram;
    functional 2.3)."""

    lines: tuple[MentionLine, ...]
    more: int
    not_checked: int
    limited: bool
    defaulted: bool
    defaults: NotifyDefaults
    now: datetime.datetime
    capped: int = 0  # checked groups with more mention results than the page cap (spec 054)


def validate_mentions(
    limit: int,
    since_hours: int | None = None,
    since: str | None = None,
    min_waiting_hours: int | None = None,
    now: datetime.datetime | None = None,
) -> MentionQuery:
    """Check the arguments before any connection: `limit` 1–50, then the order of
    `validate_waiting`. A waiting limit alone keeps the default period (functional 2.4)."""
    now = now or datetime.datetime.now(datetime.UTC)
    if not 1 <= limit <= MAX_MENTION_LIMIT:
        raise InvalidInput(errors.ASK_MENTIONS)
    _check_period_inputs(since_hours, since, min_waiting_hours)
    start = parse_period(since_hours, since, now)
    defaulted = start is None
    if start is None:
        start = now - datetime.timedelta(hours=MENTION_DEFAULT_HOURS)
    min_wait = None if min_waiting_hours is None else datetime.timedelta(hours=min_waiting_hours)
    limited = since_hours is not None or since is not None or min_waiting_hours is not None
    return MentionQuery(limit, start, min_wait, limited, defaulted)


def _mention_candidates(ctx: Context, chat: ChatInfo | None) -> list[ChatInfo]:
    """The open groups to check, in the order of functional 2.3: groups where the dialog pass
    counts unread mentions first (newest last message inside), then every other open group by
    newest last message; a group given by `chat` is the whole list. Excluded and closed chats
    are out before anything else."""
    if chat is not None:
        return [chat]

    def key(chat: ChatInfo) -> tuple[int, bool, float, int]:
        unread = chat.unread
        mentions = unread.mentions if unread is not None else 0
        last = unread.last_date if unread is not None else None
        return (
            0 if mentions > 0 else 1,
            last is None,
            -(last.timestamp() if last is not None else 0.0),
            chat.chat_id,
        )

    return sorted(
        (
            chat
            for chat in ctx.chats
            if chat.kind in _GROUP_KINDS and ctx.access.try_check(chat) is not None
        ),
        key=key,
    )


async def unanswered_mentions(
    limit: int,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    now: datetime.datetime | None = None,
    clock: Callable[[], float] = time.monotonic,
    *,
    since_hours: int | None = None,
    since: str | None = None,
    min_waiting_hours: int | None = None,
    chat: str | int | None = None,
) -> MentionsResult:
    """Mentions and replies to the owner in open groups that the owner has not answered
    (spec 031, B4). At most `MAX_MENTION_GROUPS` groups are checked per call, for at most
    `SEARCH_BUDGET` seconds (Telegram's waits not counted); every other open group counts in
    `not_checked`. A hit passes the access check and the excluded-topic rule before it is
    grouped, checked or counted, so a closed chat or topic is never searched, listed or
    counted. The reply path of functional 2.7 is not built: it waits for the Phase A probe.
    """
    now = now or datetime.datetime.now(datetime.UTC)
    query = validate_mentions(limit, since_hours, since, min_waiting_hours, now)
    async with call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        defaults = await waiter.call(ctx.client.notify_defaults)
        target = None
        if chat is not None:
            target = await resolve_chat(ctx, waiter, chat)
            ctx = current(ctx)
            if target.kind not in _GROUP_KINDS or ctx.access.try_check(target) is None:
                raise ChatNotFound(str(chat).strip())
        by_id = {one.chat_id: one for one in ctx.chats}
        if target is not None:
            by_id.setdefault(target.chat_id, target)
        candidates = _mention_candidates(ctx, target)
        taken = candidates[:MAX_MENTION_GROUPS]
        not_checked = len(candidates) - len(taken)
        began = clock()
        waited_at_start = waiter.waited

        def over() -> bool:
            return clock() - began - (waiter.waited - waited_at_start) >= SEARCH_BUDGET

        me = ctx.me
        pending: list[tuple[ChatInfo, MessageInfo]] = []
        capped = 0
        for rank, group in enumerate(taken):
            if rank > 0 and over():
                not_checked += 1
                continue
            try:
                hits, cut = await _collect_group_mentions(ctx, waiter, group, query.start, me)
                if hits:
                    open_ones, complete = await _unanswered_in(ctx, waiter, group, hits)
                    if not complete:
                        not_checked += 1
                        cut = False  # the group is named once, as not checked
                    # Without topics, an answered mention means every older one is answered too.
                    if not group.forum and len(open_ones) < len(hits):
                        cut = False
                    pending.extend((group, m) for m in open_ones)
                capped += cut
            except TgError as exc:
                if type(exc) is not TgError:
                    raise
                _log.warning("mention check failed: %s", exc.error_name)
                not_checked += 1
                continue
        eligible = sorted(
            (
                (chat_, m)
                for chat_, m in pending
                if query.min_wait is None or now - m.date >= query.min_wait
            ),
            key=lambda pair: (-pair[1].date.timestamp(), pair[0].chat_id, -pair[1].id),
        )
        chosen = eligible[: query.limit]
        lines = await _shown_lines(ctx, waiter, by_id, chosen)
    limited = query.limited or chat is not None
    return MentionsResult(
        lines,
        len(eligible) - len(chosen),
        not_checked,
        limited,
        query.defaulted,
        defaults,
        now,
        capped,
    )


async def _collect_group_mentions(
    ctx: Context,
    waiter: FloodWaiter,
    chat: ChatInfo,
    start: datetime.datetime,
    me: Me,
) -> tuple[list[MessageInfo], bool]:
    """The mention hits of one group, newest first, at most `MAX_MENTION_PAGES_PER_GROUP`
    pages of `MENTION_PAGE`. A hit is dropped when it is older than `start` (and paging
    stops there), when it is the owner's own message or a service message, or when it is in
    an excluded topic (defence in depth: the reader already applies `chat.allows`).
    The flag is true when the page cap ended the paging and Telegram counts more matches than
    the pages hold."""
    readable = ctx.access.check(chat)
    found: list[MessageInfo] = []
    seen: set[int] = set()
    offset = 0
    total: int | None = None  # of all matches: a later page may count only from its start
    for number in range(MAX_MENTION_PAGES_PER_GROUP):
        page = await waiter.call(
            functools.partial(
                ctx.client.mentions_page,
                readable,
                min_date=start,
                offset_id=offset,
                limit=MENTION_PAGE,
                owner_id=me.user_id,
                owner_username=me.username,
            )
        )
        if number == 0:
            total = page.total
        older = False
        for message in page.messages:
            if message.id in seen:
                continue
            seen.add(message.id)
            if message.date < start:
                older = True
                continue
            sender = message.sender_source
            if message.service or (sender is not None and sender.chat_id == me.user_id):
                continue
            if _of_excluded_topic(ctx.access, chat, message):
                continue
            found.append(message)
        if older or page.next_offset_id is None:
            break
        offset = page.next_offset_id
    else:
        looked_at = MENTION_PAGE * MAX_MENTION_PAGES_PER_GROUP
        return found, total is None or total > looked_at
    return found, False


async def _unanswered_in(
    ctx: Context, waiter: FloodWaiter, chat: ChatInfo, mentions: list[MessageInfo]
) -> tuple[list[MessageInfo], bool]:
    """The mentions of one group after which the owner wrote no message (in the same topic in
    a group with topics), and whether the check covered everything. Message numbers grow
    inside a chat, so "after" compares numbers. The second value is False when the owner's
    scan was cut off while holding only service events: a real owner message may sit beyond
    it, so the mentions cannot be called answered or unanswered (review finding 2; the
    OWNER_SCAN window of decision 3 stays)."""
    state = chat.unread
    if not chat.forum and state is not None and state.last_out is True and not state.last_service:
        return [], True  # the owner's message is the group's last one: everything is answered
    readable = ctx.access.check(chat)
    owner = ctx.me.user_id
    if not chat.forum:
        page = await waiter.call(
            functools.partial(
                ctx.client.search_messages,
                readable,
                words=None,
                limit=OWNER_SCAN,
                sender=owner,
                since=min(m.date for m in mentions),
            )
        )
        answered = _newest_real(page.messages)
        if answered == 0 and page.more:
            return [], False
        return [m for m in mentions if m.id > answered], True
    by_topic: dict[int, list[MessageInfo]] = {}
    for m in mentions:
        by_topic.setdefault(topic_of(chat, m) or 1, []).append(m)
    left: list[MessageInfo] = []
    complete = True
    for topic, ones in by_topic.items():
        topic_page = await waiter.call(
            functools.partial(
                ctx.client.search_topic_page,
                readable,
                topic=topic,
                words=None,
                sender=owner,
                offset_id=0,
                max_date=None,
            )
        )
        answered = _newest_real(topic_page.messages[:OWNER_SCAN])
        if answered == 0 and len(topic_page.messages) > OWNER_SCAN:
            complete = False  # only service events in the window; the topic is not checked
            continue
        left.extend(m for m in ones if m.id > answered)
    return left, complete


def _newest_real(messages: tuple[MessageInfo, ...] | list[MessageInfo]) -> int:
    """The number of the newest message that is not a service message, or 0."""
    return next((m.id for m in messages if not m.service), 0)


async def _shown_lines(
    ctx: Context,
    waiter: FloodWaiter,
    by_id: dict[int, ChatInfo],
    chosen: list[tuple[ChatInfo, MessageInfo]],
) -> tuple[MentionLine, ...]:
    """Hidden senders and topic labels for the shown mentions only (spec 005, spec 018)."""
    groups = list(dict.fromkeys(chat.chat_id for chat, _ in chosen))
    forums = [cid for cid in groups if by_id[cid].forum]
    named = set(forums[:MAX_NAMED_GROUPS])
    done: dict[tuple[int, int], MessageInfo] = {}
    for chat_id in groups:
        chat = by_id[chat_id]
        messages = hide_excluded_names(
            ctx.access, by_id, chat_id, (m for c, m in chosen if c.chat_id == chat_id)
        )
        messages = await label_topics(ctx, waiter, chat, messages, named=chat_id in named)
        done.update(((chat_id, m.id), m) for m in messages)
    return tuple(
        MentionLine(
            chat,
            done[(chat.chat_id, m.id)],
            errors.MENTION if m.names_owner else errors.REPLY,
        )
        for chat, m in chosen
    )


def mention_line(line: MentionLine, result: MentionsResult) -> str:
    """`<chat number>  <group>[  topic <name>]  message <n>  mention|reply  from <sender>  at
    <time>  waiting <time>`, then ", muted" and ", archived" of the group (functional 2.3)."""
    chat, message = line.chat, line.message
    parts = [str(chat.chat_id), display_name(chat.name) or NO_NAME]
    if message.topic is not None:
        name = display_name(message.topic.name or "")
        parts.append(f"topic {name or message.topic.number}")
    parts += [
        f"message {message.id}",
        line.kind,
        f"from {display_name(message.sender_name) or NO_NAME}",
        f"at {message.date.astimezone():%Y-%m-%d %H:%M}",
        f"waiting {errors.waiting_text(result.now - message.date)}",
    ]
    text = SEPARATOR.join(parts)
    if is_muted(chat, result.defaults):
        text += ", muted"
    if chat.archived:
        text += ", archived"
    return text


def unanswered_mentions_answer(result: MentionsResult) -> Answer:
    """Header, one line per mention, "<n> more mentions." and "Not checked: <n> groups." last;
    with no line a no-match text without a header (functional 2.3). `shown` counts mention
    lines."""
    notes = [errors.capped_mention_groups(result.capped)] if result.capped else []
    if result.not_checked:
        notes.append(errors.not_checked_groups(result.not_checked))  # always the last line
    if not result.lines:
        if notes:
            text = "\n".join([errors.NO_MENTIONS_CHECKED, *notes])
        elif result.limited:
            text = errors.NO_MENTIONS_WITH_LIMITS
        else:
            text = errors.NO_MENTIONS_DEFAULT
        return Answer(text, 0)
    lines = [mention_line(line, result) for line in result.lines]
    reserve = (
        len(errors.more_mentions(result.more + len(lines)))
        + len(errors.not_checked_groups(result.not_checked or 1))
        + len(errors.capped_mention_groups(result.capped or 1))
        + _CLOSING_MARGIN
    )
    parts = [header()]
    budget = _Budget(len(parts[0]))
    shown = budget.take(parts, lines, reserve=reserve)
    left = result.more + len(lines) - shown
    if left:
        parts.append(errors.more_mentions(left))
    return Answer("\n".join([*parts, *notes]), shown)
