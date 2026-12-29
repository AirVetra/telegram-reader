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
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from tg_reader import errors
from tg_reader.errors import ChatNotFound, InvalidInput, LongWait, TgError
from tg_reader.formatting import (
    MAX_ANSWER,
    NO_NAME,
    SEPARATOR,
    Answer,
    header,
    message_body,
    unanswered_line,
)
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
    Paging,
    topic_of,
)
from tg_reader.waits import FloodWaiter

_log = logging.getLogger(__name__)

MAX_WAITING_LIMIT = 50  # chats per part (functional 2.1)
_CLOSING_MARGIN = 30
READ_NOT_KNOWN = "read state not known"  # spec 058


# --- The waiting overview (B5, functional 2.1, 2.2; tech spec 2.3) ---------------------------


@dataclass(frozen=True)
class WaitingLine:
    """One chat of "Waiting for them": `read` is the read state of the owner's last message;
    `None` when it is not known (spec 058: a message newer than the chat list)."""

    chat: ChatInfo
    read: bool | None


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
    for_you, for_them = choose_waiting(pool, query, now)
    shown_you = tuple(for_you[: query.limit])
    shown_them = tuple(WaitingLine(chat, _is_read(chat)) for chat in for_them[: query.limit])
    you = UnansweredResult(shown_you, len(for_you) - len(shown_you), query.limited, defaults, now)
    return WaitingResult(
        you, shown_them, len(for_them) - len(shown_them), query.limited, defaults, now
    )


def choose_waiting(
    pool: list[ChatInfo], query: UnansweredQuery, now: datetime.datetime
) -> tuple[list[ChatInfo], list[ChatInfo]]:
    """The chats of both parts in the order of the answer; `pool` is filtered by access."""
    for_you = sorted(
        (chat for chat in pool if _is_unanswered(chat) and _within_limits(chat, query, now)),
        key=_unanswered_order,
    )
    for_them = sorted(
        (chat for chat in pool if _is_sent(chat) and _within_limits(chat, query, now)),
        key=_unanswered_order,
    )
    return for_you, for_them


def waiting_them_line(line: WaitingLine, result: WaitingResult) -> str:
    """`<chat number>  <name>  sent <time>  waiting <time>  read|not read yet`, then ", muted"
    and ", archived" (functional 2.1)."""
    chat = line.chat
    last = (chat.unread.last_date if chat.unread else None) or result.now  # set for these
    state = str(ReadState.READ if line.read else ReadState.NOT_READ)
    if line.read is None:
        state = READ_NOT_KNOWN
    text = SEPARATOR.join(
        [
            str(chat.chat_id),
            display_name(chat.name) or NO_NAME,
            f"sent {last.astimezone():%Y-%m-%d %H:%M}",
            f"waiting {errors.waiting_text(result.now - last)}",
            state,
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
MENTION_TEXT = 500  # characters of one mention with `with_text` (spec 058)
MENTION_PAGE = 100  # hits per mention search page
MAX_MENTION_PAGES_PER_GROUP = 3  # pages one group's mention search may take (decision 2)
MAX_MENTION_GROUPS = 30  # groups checked per call (functional 2.3, decision 1)
_EPOCH = datetime.datetime(1970, 1, 1, tzinfo=datetime.UTC)  # no request asks further back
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
    """`lines`: at most `limit`. `more`: unanswered mentions beyond them.

    Spec 053: `not_yet` is the groups after this part that need a request; `next_from` (set
    when there are any) goes on with them. `failed`: groups that Telegram refused or whose
    check was cut off. `new_messages`: in a later part, the groups outside its rest that got
    a message since `since`, the moment the first part started to read the chat list.
    `went_on_from`: in a later part, the last-message time of the group it went on after."""

    lines: tuple[MentionLine, ...]
    more: int
    not_yet: int
    limited: bool
    defaulted: bool
    defaults: NotifyDefaults
    now: datetime.datetime
    capped: int = 0  # checked groups with more mention results than the page cap (spec 054)
    wait: str | None = None  # the time of a long wait that ended the checks
    miscounted: int = 0  # checked groups with a count that was too low (spec 069)
    topics_left: tuple[ChatInfo, int] | None = None  # a group cut inside, topics not checked
    period_start: datetime.datetime | None = None  # of this call, counted from the first part
    min_waiting_hours: int | None = None
    failed: int = 0
    new_messages: int = 0
    next_from: str | None = None
    since: datetime.datetime | None = None
    continued: bool = False  # asked with `continue_from`: it covers only the rest
    went_on_from: datetime.datetime | None = None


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


# Spec 053: going on in parts. Nothing is stored; `continue_from` is only a position in the
# list of open groups, which is filtered by access before the position is applied.

_CURSOR = re.compile(r"([01])\.([0-9]{1,10})\.(-?[0-9]{1,20})\.([0-9]{1,10})")


def mention_key(chat: ChatInfo) -> tuple[int, bool, int, int]:
    """The order of spec 031, functional 2.3: groups with unread mentions first, then by newest
    last message (whole seconds, none last), then chat number."""
    unread = chat.unread
    mentions = unread.mentions if unread is not None else 0
    last = unread.last_date if unread is not None else None
    seconds = int(last.timestamp()) if last is not None else 0
    return (0 if mentions > 0 else 1, not seconds, -seconds, chat.chat_id)


@dataclass(frozen=True)
class MentionCursor:
    """The sort key of the last group handled (`last` 0: no last message) and `first`, the
    moment the first part started to read the chat list; its period counts from there."""

    rank: int
    last: int
    chat_id: int
    first: int

    def text(self) -> str:
        return f"{self.rank}.{self.last}.{self.chat_id}.{self.first}"

    def is_before(self, chat: ChatInfo) -> bool:
        """Is `chat` strictly after this position, so still to be checked?"""
        return mention_key(chat) > (self.rank, not self.last, -self.last, self.chat_id)


def parse_cursor(text: str) -> MentionCursor | None:
    """`None` for a value that is not in the form `MentionCursor.text` writes."""
    found = _CURSOR.fullmatch(text)
    if found is None:
        return None
    rank, last, chat_id, first = (int(part) for part in found.groups())
    return MentionCursor(rank, last, chat_id, first)


def needs_request(chat: ChatInfo, start: datetime.datetime) -> bool:
    """False when the chat list alone shows that the group holds no unanswered mention since
    `start`: its last message is older, or it has no topics and the owner wrote last (not a
    service message). Unknown facts mean the group is searched."""
    state = chat.unread
    if state is None:
        return True
    if state.last_date is not None and state.last_date < start:
        return False
    return chat.forum or state.last_out is not True or state.last_service


def _mention_candidates(ctx: Context, chat: ChatInfo | None) -> list[ChatInfo]:
    """The open groups to check, in the order of `mention_key`; a group given by `chat` is the
    whole list. Excluded and closed chats are out before anything else."""
    if chat is not None:
        return [chat]
    return sorted(
        (
            chat
            for chat in ctx.chats
            if chat.kind in _GROUP_KINDS and ctx.access.try_check(chat) is not None
        ),
        key=mention_key,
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
    continue_from: str | None = None,
) -> MentionsResult:
    """Mentions and replies to the owner in open groups that the owner has not answered
    (spec 031, B4). At most `MAX_MENTION_GROUPS` groups that need a request (spec 053) are
    checked per call, for at most `SEARCH_BUDGET` seconds (Telegram's waits not counted); the
    first one always is. A long wait, or twice that time inside a group with topics, keeps
    what was checked. The rest count in `not_yet`, and `continue_from` takes the
    `next_from` of the result to go on with them. A call over all groups reads the chat list
    again, never the cached one, because it skips and counts groups by that list. A hit passes
    the access check and the excluded-topic rule before it is grouped, checked or counted, so
    a closed chat or topic is never searched, listed or counted. The reply path of functional
    2.7 is not built: it waits for the Phase A probe.
    """
    now = now or datetime.datetime.now(datetime.UTC)
    query = validate_mentions(limit, since_hours, since, min_waiting_hours, now)
    cursor = None
    if continue_from is not None:
        if chat is not None:
            raise InvalidInput(errors.CHAT_OR_CONTINUE)
        cursor = parse_cursor(continue_from)
        if cursor is None:
            raise InvalidInput(errors.BAD_CONTINUE_FROM)
    if chat is None and cache is not None:
        cache.drop()  # spec 053: a list from before now could hide a mention without a word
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
        # `now` was taken before the list was read, so a message the list missed is not older.
        first, start = now, query.start
        if cursor is not None:
            first = min(datetime.datetime.fromtimestamp(cursor.first, datetime.UTC), now)
            if since is None:  # a period in hours counts from the first part
                start = max(query.start - (now - first), _EPOCH)
        new_messages = 0
        if cursor is not None:
            new_messages = sum(
                1
                for one in candidates
                if not cursor.is_before(one)
                and one.unread is not None
                and one.unread.last_date is not None
                and one.unread.last_date >= first  # Telegram dates are whole seconds
                and needs_request(one, start)
            )
            candidates = [one for one in candidates if cursor.is_before(one)]
        began = clock()
        waited_at_start = waiter.waited

        def over(budget: float = SEARCH_BUDGET) -> bool:
            return clock() - began - (waiter.waited - waited_at_start) >= budget

        def over_inside() -> bool:
            """No new topic of a started group: twice the budget; never with `chat`."""
            return target is None and over(2 * SEARCH_BUDGET)

        me = ctx.me
        pending: list[tuple[ChatInfo, MessageInfo]] = []
        capped = miscounted = 0
        requested = failed = not_yet = 0
        handled: ChatInfo | None = None
        next_from = None
        wait: str | None = None
        topics_left: tuple[ChatInfo, int] | None = None

        def cursor_after(group: ChatInfo | None) -> str | None:
            if group is None:
                return None
            rank, _, last, chat_id = mention_key(group)
            return MentionCursor(rank, -last, chat_id, int(first.timestamp())).text()

        for index, group in enumerate(candidates):
            # A group given by `chat` is always searched: its list may be 60 seconds old.
            if target is None and not needs_request(group, start):
                handled = group
                continue
            if requested and (requested >= MAX_MENTION_GROUPS or over()):
                not_yet = sum(needs_request(one, start) for one in candidates[index:])
                next_from = cursor_after(handled)  # set: one group was already checked
                break
            requested += 1
            try:
                hits, cut, low = await _collect_group_mentions(ctx, waiter, group, start, me)
                if hits:
                    open_ones, complete, unchecked, wait = await _unanswered_in(
                        ctx, waiter, group, hits, over_inside
                    )
                    if unchecked:
                        topics_left = (group, unchecked)
                    if not complete:
                        failed += 1
                        cut = low = False  # the group is named once, as not checked
                    # Without topics, an answered mention means every older one is answered too.
                    if not group.forum and len(open_ones) < len(hits):
                        cut = low = False
                    pending.extend((group, m) for m in open_ones)
                capped += cut
                miscounted += low
            except LongWait as exc:
                if requested == 1:
                    raise  # nothing of this part was checked: the usual wait text
                wait = exc.time_text
                not_yet = sum(needs_request(one, start) for one in candidates[index:])
                next_from = cursor_after(handled)
                break
            except TgError as exc:
                if type(exc) is not TgError:
                    raise
                _log.warning("mention check failed: %s", exc.error_name)
                failed += 1
            handled = group
            if wait is not None:  # the wait ended this group after some of its topics
                not_yet = sum(needs_request(one, start) for one in candidates[index + 1 :])
                next_from = cursor_after(handled) if not_yet else None
                break
        eligible = sorted(
            (
                (chat_, m)
                for chat_, m in pending
                if query.min_wait is None or now - m.date >= query.min_wait
            ),
            key=lambda pair: (-pair[1].date.timestamp(), pair[0].chat_id, -pair[1].id),
        )
        chosen = eligible[: query.limit]
        lines, names_wait = await _shown_lines(ctx, waiter, by_id, chosen, ask_names=wait is None)
        wait = wait or names_wait
    limited = query.limited or chat is not None
    return MentionsResult(
        lines,
        len(eligible) - len(chosen),
        not_yet,
        limited,
        query.defaulted,
        defaults,
        now,
        capped=capped,
        miscounted=miscounted,
        wait=wait,
        topics_left=topics_left,
        period_start=start,
        min_waiting_hours=min_waiting_hours,
        failed=failed,
        new_messages=new_messages,
        next_from=next_from,
        since=first,
        continued=cursor is not None,
        went_on_from=(
            datetime.datetime.fromtimestamp(cursor.last, datetime.UTC)
            if cursor is not None and cursor.last
            else None
        ),
    )


async def _collect_group_mentions(
    ctx: Context,
    waiter: FloodWaiter,
    chat: ChatInfo,
    start: datetime.datetime,
    me: Me,
) -> tuple[list[MessageInfo], bool, bool]:
    """The mention hits of one group, newest first, at most `MAX_MENTION_PAGES_PER_GROUP`
    pages of `MENTION_PAGE`. A hit is dropped when it is older than `start` (and paging
    stops there), when it is the owner's own message or a service message, or when it is in
    an excluded topic (defence in depth: the reader already applies `chat.allows`).
    The first flag is true when the page cap ended the paging, unless Telegram counts exactly
    as many matches as the pages held. The second is true when a short page ended it although
    the pages held more than Telegram counted."""
    readable = ctx.access.check(chat)
    found: list[MessageInfo] = []
    seen: set[int] = set()
    offset = 0
    paging = Paging()
    for _ in range(MAX_MENTION_PAGES_PER_GROUP):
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
        following = paging.step(page.next_offset_id, page.received, page.total, MENTION_PAGE)
        if older:
            break
        if following is None:
            # A count below what the pages held is wrong, so more may exist.
            return found, False, paging.total is not None and paging.total < paging.received
        offset = following
    else:
        # `paging.total` is the count of the first page: a later one may count from its start.
        # A count below what the full pages held is wrong, so more may exist.
        return found, paging.total != paging.received, False
    return found, False, False


async def _unanswered_in(
    ctx: Context,
    waiter: FloodWaiter,
    chat: ChatInfo,
    mentions: list[MessageInfo],
    stop: Callable[[], bool],
) -> tuple[list[MessageInfo], bool, int, str | None]:
    """The mentions of one group after which the owner wrote no message (in the same topic in
    a group with topics), and whether the check covered everything. Message numbers grow
    inside a chat, so "after" compares numbers. The second value is False when the owner's
    scan was cut off while holding only service events: a real owner message may sit beyond
    it, so the mentions cannot be called answered or unanswered (review finding 2; the
    OWNER_SCAN window of decision 3 stays).

    In a group with topics the check can end early, after at least one topic: by `stop` or by
    a long wait. The third value counts the topics not checked, whose mentions
    are not returned; the fourth is the wait time. A wait before that is raised."""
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
            return [], False, 0, None
        return [m for m in mentions if m.id > answered], True, 0, None
    by_topic: dict[int, list[MessageInfo]] = {}
    for m in mentions:
        by_topic.setdefault(topic_of(chat, m) or 1, []).append(m)
    left: list[MessageInfo] = []
    complete = True
    for checked, (topic, ones) in enumerate(by_topic.items()):
        if checked and stop():
            return left, complete, len(by_topic) - checked, None
        try:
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
        except LongWait as exc:
            if not checked:
                raise
            return left, complete, len(by_topic) - checked, exc.time_text
        answered = _newest_real(topic_page.messages[:OWNER_SCAN])
        if answered == 0 and len(topic_page.messages) > OWNER_SCAN:
            complete = False  # only service events in the window; the topic is not checked
            continue
        left.extend(m for m in ones if m.id > answered)
    return left, complete, 0, None


def _newest_real(messages: tuple[MessageInfo, ...] | list[MessageInfo]) -> int:
    """The number of the newest message that is not a service message, or 0."""
    return next((m.id for m in messages if not m.service), 0)


class _NamesWaiter(FloodWaiter):
    """The call's waiter for the topic names requests. `label_topics` answers with numbers
    when such a request fails, so a long wait is noted here to be told."""

    def __init__(self, waiter: FloodWaiter) -> None:
        super().__init__()
        self._waiter = waiter
        self.long_wait: str | None = None

    async def call[T](self, fn: Callable[[], Awaitable[T]]) -> T:
        try:
            return await self._waiter.call(fn)
        except LongWait as exc:
            self.long_wait = exc.time_text
            raise


async def _shown_lines(
    ctx: Context,
    waiter: FloodWaiter,
    by_id: dict[int, ChatInfo],
    chosen: list[tuple[ChatInfo, MessageInfo]],
    ask_names: bool,
) -> tuple[tuple[MentionLine, ...], str | None]:
    """Hidden senders and topic labels for the shown mentions only (spec 005, spec 018).
    Without `ask_names` (after a long wait), and after a long wait at a names request, no
    names are asked: topic numbers are shown. The second value is that last wait."""
    names = _NamesWaiter(waiter)
    groups = list(dict.fromkeys(chat.chat_id for chat, _ in chosen))
    forums = [cid for cid in groups if by_id[cid].forum]
    named = set(forums[:MAX_NAMED_GROUPS])
    done: dict[tuple[int, int], MessageInfo] = {}
    for chat_id in groups:
        chat = by_id[chat_id]
        messages = hide_excluded_names(
            ctx.access, by_id, chat_id, (m for c, m in chosen if c.chat_id == chat_id)
        )
        ask = ask_names and names.long_wait is None and chat_id in named
        messages = await label_topics(ctx, names, chat, messages, named=ask)
        done.update(((chat_id, m.id), m) for m in messages)
    lines = tuple(
        MentionLine(
            chat,
            done[(chat.chat_id, m.id)],
            errors.MENTION if m.names_owner else errors.REPLY,
        )
        for chat, m in chosen
    )
    return lines, names.long_wait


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


def unanswered_mentions_answer(result: MentionsResult, with_text: bool = False) -> Answer:
    """Header, one line per mention, "<n> more mentions." and the closing lines of spec 054
    and spec 053, "Not checked yet" last; with no line a no-match text without a header.
    A later part never says that the whole period was covered. `shown` counts mention
    lines. `with_text` (spec 058): under each line, the message as `read_messages` shows it."""
    notes = _closing_notes(result)
    if not result.lines:
        unchecked = result.not_yet or result.failed or result.capped or result.miscounted
        if result.topics_left is not None:  # no "nothing found" text; the line names a group
            return Answer("\n".join([header(), *notes]), 0)
        if result.continued and not unchecked:
            text = errors.NO_MENTIONS_REMAINING
        elif unchecked:
            text = errors.NO_MENTIONS_CHECKED
        elif result.limited:
            text = errors.NO_MENTIONS_WITH_LIMITS
        else:
            text = errors.NO_MENTIONS_DEFAULT
        return Answer("\n".join([text, *notes]), 0)
    lines = [mention_line(line, result) for line in result.lines]
    if with_text:
        lines = [
            f"{line}\n{message_body(item.message, max_text=MENTION_TEXT)}"
            for line, item in zip(lines, result.lines, strict=True)
        ]
    reserve = (
        len(errors.more_mentions(result.more + len(lines)))
        + sum(len(note) + 1 for note in notes)
        + _CLOSING_MARGIN
    )
    parts = [header()]
    budget = _Budget(len(parts[0]))
    shown = budget.take(parts, lines, reserve=reserve)
    left = result.more + len(lines) - shown
    if left:
        parts.append(errors.more_mentions(left))
    return Answer("\n".join([*parts, *notes]), shown)


def _closing_notes(result: MentionsResult) -> list[str]:
    def stamp(moment: datetime.datetime) -> str:
        return f"{moment.astimezone():%Y-%m-%d %H:%M}"

    notes = []
    if result.capped:
        notes.append(errors.capped_mention_groups(result.capped))
    if result.miscounted:
        notes.append(errors.miscounted_mention_groups(result.miscounted))
    if result.failed:
        notes.append(errors.could_not_check(result.failed))
    if result.topics_left is not None and result.period_start is not None:
        group, count = result.topics_left
        name = display_name(group.name) or NO_NAME
        # Cut to the minute, so never later than the real start; the offset keeps it exact.
        since = result.period_start.astimezone().isoformat(timespec="minutes")
        notes.append(
            errors.mention_topics_left(count, name, group.chat_id, since, result.min_waiting_hours)
        )
    if result.new_messages and result.since is not None:
        notes.append(errors.new_message_groups(result.new_messages, stamp(result.since)))
    if result.continued:
        point = result.went_on_from
        notes.append(errors.went_on_after(None if point is None else stamp(point)))
    if result.wait is not None:
        notes.append(errors.mention_wait(result.wait))
    if result.not_yet and result.next_from is not None:
        notes.append(errors.not_yet_groups(result.not_yet, result.next_from))  # always last
    return notes
