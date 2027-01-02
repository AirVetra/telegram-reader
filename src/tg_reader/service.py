"""The per-call checks (tech spec 2.4) and the chat search.

Commands and the MCP server call these functions. They raise our error types and print
nothing, except flood-wait notices from the `FloodWaiter` (the caller picks where they go).
`call_context` builds and disconnects the client for one MCP tool call. A caller handles
`ApiKeysRejected` with `reject_stored_keys`.

`telegram.reader` brings Telethon in, so it is imported only inside the functions that need it:
the server answers `initialize` without it (tests/test_start_imports.py).
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import functools
import logging
import math
import re
import time
import unicodedata
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Coroutine,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

import anyio

from tg_reader import (
    access,
    analytics,
    attachment_child,
    attachment_extract,
    attachments,
    connection_lock,
    errors,
    known_chats,
    marks,
    pictures,
    secrets_store,
    video,
    voice,
)
from tg_reader import tags as tag_rules
from tg_reader.access import (
    Access,
    ExclusionList,
    FolderRule,
    Gate,
    OpenedList,
    OpenedProblem,
    Readable,
    RecordFault,
)
from tg_reader.errors import (
    AnonymousPoll,
    ApiKeysRejected,
    ChannelPoll,
    ChatNotFound,
    CommentsHidden,
    FloodWait,
    FoldersUnreadable,
    InvalidInput,
    LongWait,
    MessageNotFound,
    NoCommentSection,
    NoSuchTopic,
    NotAPoll,
    NotAReply,
    NotMember,
    NoTopicName,
    NoTopicNameInFirst,
    NoTopics,
    NotSignedIn,
    NotVoted,
    NoVotesYet,
    Offline,
    SenderHidden,
    SenderNotFound,
    SenderNotOpen,
    SenderNotPerson,
    SessionEnded,
    SignInInvalid,
    SignInNotRecognised,
    SignInRefused,
    TgError,
    TopicExcluded,
    TopicNameNotUnique,
    UpgradeCheckFailed,
    VoiceUnavailable,
)
from tg_reader.forum_unread import ForumUnread, forum_unread
from tg_reader.links import ChatTarget, chat_targets, compose, loose_reading
from tg_reader.names import SAVED_MESSAGES, comparable, display_name, fold_variants, folds
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import (
    HIDDEN_FORWARD,
    HIDDEN_SENDER,
    UNKNOWN_TOPIC,
    ActivityItem,
    AfterChunk,
    AttachmentFacts,
    CallInfo,
    CallResult,
    ChatInfo,
    ChatKind,
    Content,
    DraftInfo,
    Me,
    MessageInfo,
    MessagePage,
    NotifyDefaults,
    Paging,
    Person,
    PollVote,
    PostHit,
    PostsCursor,
    PostsPage,
    PostsQuota,
    SavedTag,
    SearchCursor,
    TopicInfo,
    TopicLabel,
    TopicsCursor,
    in_excluded_topic,
    message_link,
    topic_of,
)
from tg_reader.waits import FloodWaiter, Sleep

if TYPE_CHECKING:
    from tg_reader.telegram.reader import TelegramPort

_log = logging.getLogger(__name__)

type ClientFactory = Callable[[Credentials], TelegramPort]

CHAT_LIST_TTL_SECONDS = 60.0
MAX_FIND_RESULTS = 20
MAX_FALLBACK = 10  # chats the word fallback of find chats lists (spec 033)
MAX_READ_LIMIT = 100
MAX_PINNED_PAGES = 5  # pages of 100 pinned messages one call looks at (spec 037)
MAX_SEARCH_LIMIT = 50
MAX_SCANNED = 3000  # messages one filtered search looks at
MAX_ALL_SEARCH_LIMIT = 50
MAX_POST_WORDS_LENGTH = 100  # spec 065
# Spec 065: a search by words asks for the posts still wanted, so that a page is used up and
# the next part is a further page. A further page asks for at least this many, so that hidden
# posts do not turn into many requests of a few posts.
LATER_WORD_PAGE = 20
# A first request by words asks for no more than this: 15 posts of up to about 2,500
# characters fit in one answer, so the size limit rarely leaves a part that needs the first
# request again.
FIRST_WORD_PAGE = 15
MAX_UNREAD_LIMIT = 100
TELEGRAM_SERVICE_USER = 777000  # Telegram's own account: login codes and notices (spec 019)
MAX_HOURS = 8760
MAX_AROUND = 25  # messages before and after one message (spec 017)
# Spec 029: messages before and after each search result. Separate from MAX_AROUND, so an edit
# of one never changes the other.
MAX_WINDOW = 5
MAX_WINDOW_RESULTS = 10  # results one answer shows when a window is asked (spec 029)
MAX_REPLIES = 100  # replies one answer shows (spec 017)
REPLIES_SCAN_CAP = 3000  # messages one replies answer looks at after the message (spec 017)
MAX_MESSAGE_NUMBER = 2_147_483_647  # the largest number Telegram's requests can carry
PAGE_SIZE = 100
MAX_RANGE_DAYS = 366  # the longest period one counts request covers (spec 026)
MAX_ROWS = 100
DEFAULT_ROWS = 20
DEFAULT_COUNT_DAYS = 30
DEFAULT_READ_DAYS = 7  # the period read_period covers without any period (spec 026)
SEARCH_BUDGET = 15.0  # seconds of searching, Telegram's waits not counted
MAX_VOTERS = 500  # voters one poll answer looks at (spec 026, functional 2.4)
MAX_COUNTED = 10_000  # messages one people count reads (spec 026, functional 2.3)
COUNT_BUDGET = 120.0  # seconds of counting, Telegram's waits not counted
COUNT_PAUSE_FROM = 31  # from this request on, a pause comes before each request
COUNT_PAUSE = 0.5  # seconds
MAX_PAGES = 30
COMMON_PAGE_SIZE = 100  # shared groups asked per request (spec 014)
MAX_COMMON_PAGES = 5
MAX_SHARED_GROUPS = 30  # shared groups searched per request; the one-to-one chat is extra
_PUBLIC_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{3,31}")


@dataclass
class GroupLookup:
    """What Telegram was asked about basic groups that are not in one chat list, and what
    it answered (spec 055). Kept with that list and no longer; a failed request adds nothing."""

    asked: set[int] = field(default_factory=set)
    upgraded: dict[int, int] = field(default_factory=dict)
    unexplained: set[int] = field(default_factory=set)
    # spec 056: an upgrade was learned that the kept list does not show; the list is not to be
    # used any more. It stays so until a new list replaces the entry.
    stale: bool = False


@dataclass(frozen=True)
class CachedChats:
    """The dialog-pass result: the chat list and the peer index reads need."""

    chats: list[ChatInfo]
    peers: dict[int, Any]
    upgraded: dict[int, int] = field(default_factory=dict)  # spec 054: old group -> new
    lookup: GroupLookup = field(default_factory=GroupLookup)  # spec 055


class ChatListCache:
    """The dialog pass kept for 60 seconds, for one stored session string (tech spec 2.2).

    Only the MCP server uses it (one per `build_server`). Folders and the exclusion list are
    never cached. Peers that `resolve_public` finds are not cached either.
    """

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        ttl: float = CHAT_LIST_TTL_SECONDS,
    ) -> None:
        self._clock = clock
        self._ttl = ttl
        self._session: str | None = None
        self._expires = 0.0
        self._entry: CachedChats | None = None

    def get(self, session: str) -> CachedChats | None:
        """The entry for this session string while fresh; otherwise drop it and return `None`."""
        if self._entry is None:
            return None
        if session != self._session or self._clock() >= self._expires:
            self.drop()
            return None
        return self._entry

    def put(self, session: str, entry: CachedChats) -> None:
        self._session = session
        self._expires = self._clock() + self._ttl
        self._entry = entry

    def drop(self) -> None:
        self._session = None
        self._entry = None


@dataclass(frozen=True)
class Context:
    """What one call knows after the checks. `access.problem` may still be set (see below)."""

    client: TelegramPort
    me: Me
    exclusions: ExclusionList
    access: Access
    chats: list[ChatInfo]
    folders_unreadable: bool = False  # only with `tolerate_folders_failure=True`
    # Review mode with no list mistake: what the record says (spec 015), else `None`.
    record: known_chats.Record | known_chats.RecordProblem | None = None
    # Review mode on a cached pass: the one fresh pass this call may make (tech spec 2.6).
    refresher: _Refresher | None = field(default=None, compare=False)
    # Spec 024: the owner's folders, set only with `read_folders=True` (never cached).
    rules: tuple[FolderRule, ...] = ()
    lookup: GroupLookup = field(default_factory=GroupLookup, compare=False)  # spec 055
    upgrade_unchecked: bool = False  # only with `tolerate_folders_failure=True`


@dataclass
class _Refresher:
    """The call-level flag of tech spec 2.6: at most one fresh dialog pass per call."""

    waiter: FloodWaiter
    cache: ChatListCache
    session: str
    fresh: Context | None = None


async def follow_upgrades(
    client: TelegramPort,
    waiter: FloodWaiter,
    checker: Access,
    chats: list[ChatInfo],
    lookup: GroupLookup,
    *,
    kept: bool = False,
) -> Access:
    """`checker` with what became of the listed basic groups that are not in `chats` (spec
    055). Only numbers that `lookup` does not hold yet are asked; `lookup` is changed only
    after an answer. With `kept`, `chats` is a list of an earlier call, which may be older
    than an upgrade (spec 056): every listed basic group is asked, also one that the list
    shows or that was asked before, unless it is known as upgraded or unexplained. Raises
    `UpgradeCheckFailed`, `LongWait`, `Offline`, `ApiKeysRejected` and `SignInInvalid`: without
    the answer nothing may be read."""
    if kept:
        settled = lookup.upgraded.keys() | lookup.unexplained
        numbers = tuple(n for n in checker.missing_groups(()) if n not in settled)
    else:
        numbers = tuple(n for n in checker.missing_groups(chats) if n not in lookup.asked)
    if numbers:
        try:
            found = await waiter.call(functools.partial(client.group_successors, numbers))
        except SessionEnded as exc:
            raise SignInInvalid("SignInInvalid") from exc
        except (ApiKeysRejected, LongWait, Offline, SignInInvalid):
            raise
        except TgError as exc:
            raise UpgradeCheckFailed("UpgradeCheckFailed") from exc
        lookup.asked.update(numbers)
        if kept and not {chat.chat_id for chat in chats}.issuperset(found.upgraded.values()):
            lookup.stale = True
        lookup.upgraded.update(found.upgraded)
        lookup.unexplained.update(found.unexplained)
    return checker.with_upgrades(lookup.upgraded).with_unexplained(lookup.unexplained)


async def refresh_context(ctx: Context) -> Context:
    """In review mode on a cached pass: one new dialog pass and a new `Context` (tech spec 2.6).

    The new pass goes to the cache; the gate keeps its record and opened list, only
    `account_ids` (and `chats`) change. A second use in the same call returns the same context.
    Anywhere else (mode A, a gate problem, a call that made a fresh pass) `ctx` is returned.
    """
    refresher = ctx.refresher
    gate = ctx.access.gate
    if refresher is None or gate is None:
        return ctx
    if refresher.fresh is not None:
        return refresher.fresh
    chats = await refresher.waiter.call(ctx.client.list_dialogs)
    upgraded = ctx.client.upgraded_groups()
    # A new list: ask again. An upgrade stays one, also when this list does not show it.
    lookup = GroupLookup(upgraded=dict(ctx.lookup.upgraded))
    checker = await follow_upgrades(
        ctx.client, refresher.waiter, ctx.access.with_upgrades(upgraded), chats, lookup
    )
    fresh_gate = replace(gate, account_ids=frozenset(chat.chat_id for chat in chats))
    fresh_access = checker.with_gate(fresh_gate)
    peers = ctx.client.export_peers()
    entry = CachedChats(_kept_chats(fresh_access, chats), peers, upgraded, lookup)
    refresher.cache.put(refresher.session, entry)
    refresher.fresh = replace(ctx, access=fresh_access, chats=chats, lookup=lookup)
    return refresher.fresh


def current(ctx: Context) -> Context:
    """The refreshed context of this call if `refresh_context` ran, else `ctx`."""
    if ctx.refresher is not None and ctx.refresher.fresh is not None:
        return ctx.refresher.fresh
    return ctx


def load_signed_in() -> Credentials:
    """Step 1: the stored sign-in. Raises `NotSignedIn` (keys only = not signed in)."""
    creds = secrets_store.load()
    if creds is None or creds.session is None:
        raise NotSignedIn("NotSignedIn")
    return creds


@contextlib.contextmanager
def clearing_ended_session(session: str | None) -> Iterator[None]:
    """A `SignInInvalid` raised inside removes `session`, the session the call signed in with,
    from the store (app keys stay). A newer sign-in stored since then stays. A store that
    refuses the change raises `KeychainSaveFailed` instead."""
    try:
        yield
    except SignInInvalid:
        secrets_store.clear_session(session)
        raise


def load_exclusions(path: Path | None = None) -> ExclusionList:
    """Step 2: parse the list (no network). A mistake is in `.problem`; use `require_list_ok`."""
    return access.load(path)


def require_list_ok(exclusions: ExclusionList) -> None:
    """Raise `ExclusionListProblem` when the list has a mistake, `ExclusionListMissing`
    when the file does not exist."""
    if exclusions.problem is not None:
        raise exclusions.problem.error()


async def sign_in_check(client: TelegramPort, waiter: FloodWaiter) -> Me:
    """Steps 3 and 4: connect, then `get_me`.

    A sign-in that was ended elsewhere raises `SignInInvalid`; the caller's
    `clearing_ended_session` removes it from the store.
    """
    try:
        await waiter.call(client.connect)
        me = await waiter.call(client.get_me)
    except SessionEnded as exc:
        raise SignInInvalid("SignInInvalid") from exc
    if me is None:
        raise SignInInvalid("SignInInvalid")
    return me


def _opened_rules(
    opened: OpenedList, rules: list[FolderRule]
) -> tuple[tuple[FolderRule, ...], OpenedProblem | None]:
    """The owner's folders the opened list names, or the first folder name that is missing."""
    titles = {access.nfc(rule.title) for rule in rules}
    missing = [(line, name) for name, line in opened.folders.items() if name not in titles]
    if missing:
        line, name = min(missing)
        return (), OpenedProblem(line, errors.exclusion_unknown_folder(name))
    return tuple(r for r in rules if access.nfc(r.title) in opened.folders), None


async def _build_gate(
    opened: OpenedList,
    record: Path | None,
    me: Me,
    rules: list[FolderRule],
    folders_read: bool,
    chats: list[ChatInfo],
) -> tuple[Gate, known_chats.Record | known_chats.RecordProblem | None]:
    """The gate of tech spec 2.5, after the dialog pass; seeds or reads the record."""
    account_ids = frozenset(chat.chat_id for chat in chats)
    if opened.problem is not None:
        return Gate(opened.mode, account_ids=account_ids, problem=opened.problem), None
    opened_rules: tuple[FolderRule, ...] = ()
    if folders_read:  # unreadable folders (owner mode only): no opened rules, no check
        opened_rules, missing = _opened_rules(opened, rules)
        if missing is not None:
            return Gate(opened.mode, account_ids=account_ids, problem=missing), None
    if record is None:
        result: known_chats.Record | known_chats.RecordProblem = known_chats.RecordProblem(
            known_chats.REASON_NOT_SAVED
        )
    else:
        result = await known_chats.ensure_record(
            record, me.user_id, account_ids, datetime.datetime.now(datetime.UTC)
        )
    if isinstance(result, known_chats.RecordProblem):
        fault = RecordFault(result.reason)
        return Gate(opened.mode, account_ids=account_ids, problem=fault), result
    gate = Gate(
        opened.mode,
        opened_numbers=frozenset(opened.numbers),
        opened_rules=opened_rules,
        baseline=result.chats,
        account_ids=account_ids,
    )
    return gate, result


async def build_context(
    client: TelegramPort,
    me: Me,
    exclusions: ExclusionList,
    waiter: FloodWaiter,
    *,
    tolerate_folders_failure: bool = False,
    cached: CachedChats | None = None,
    opened: OpenedList | None = None,
    record: Path | None = None,
    read_folders: bool = False,
    known_upgrades: Mapping[int, int] | None = None,
) -> Context:
    """Step 5 and the dialog pass (skipped with `cached`: its peers are loaded into the client).

    Folders are read only when the list names one (or the opened list does, in review mode).
    If that fails, `FoldersUnreadable` is raised, or with `tolerate_folders_failure` (owner
    mode) a context with an empty-list `Access` (no marks) and `folders_unreadable=True` is
    returned. A folder name the owner does not have gives `access.problem` (the unknown-folder
    problem), not an exception.

    With `opened` not in mode "open" (spec 015), the gate is built after the dialog pass and
    the record at `record` is seeded or read; mode A builds no gate.

    With `read_folders` (spec 024, the folder tools only) the folders are read even when no
    list names one, and kept in `Context.rules`.

    `known_upgrades` (spec 056, without `cached`): upgrades learned before this pass. They hold
    also when the new chat list does not show them, and are not asked again.
    """
    gated = opened is not None and opened.mode != "open"
    wants_opened_folders = (
        gated and opened is not None and opened.problem is None and bool(opened.folders)
    )
    rules: list[FolderRule] = []
    unreadable = False
    folders_read = False
    names_folder = bool(exclusions.folders) or read_folders
    if (exclusions.problem is None and names_folder) or wants_opened_folders:
        try:
            rules = await waiter.call(client.list_folders)
            folders_read = True
        except (ApiKeysRejected, LongWait):
            raise
        except TgError as exc:
            if not tolerate_folders_failure:
                raise FoldersUnreadable("FoldersUnreadable") from exc
            unreadable = True
    checker = Access(ExclusionList() if unreadable else exclusions, rules)
    kept = tuple(rules) if read_folders else ()
    if cached is not None:
        client.load_peers(cached.peers)
        chats = cached.chats
        checker = checker.with_upgrades(cached.upgraded)
        lookup = cached.lookup
    else:
        chats = await waiter.call(client.list_dialogs)
        lookup = GroupLookup(upgraded=dict(known_upgrades or {}))
        checker = checker.with_upgrades(lookup.upgraded).with_upgrades(client.upgraded_groups())
    unchecked_upgrades = False
    if not unreadable and checker.problem is None:
        try:  # before the topic check, the gate and any read
            checker = await follow_upgrades(
                client, waiter, checker, chats, lookup, kept=cached is not None
            )
        except UpgradeCheckFailed:
            if not tolerate_folders_failure:
                raise
            checker = Access(ExclusionList(), rules)  # owner's `dialogs`: no marks
            unchecked_upgrades = True
    if not (unreadable or unchecked_upgrades) and checker.problem is None and exclusions.topics:
        checker = checker.with_topics(
            await _check_topics(client, waiter, exclusions, checker, chats)
        )
    if not gated or opened is None or checker.problem is not None:
        # mode A, or an exclusion mistake (it closes everything and wins): no gate, no seed
        return Context(
            client,
            me,
            exclusions,
            checker,
            chats,
            unreadable,
            rules=kept,
            lookup=lookup,
            upgrade_unchecked=unchecked_upgrades,
        )
    gate, result = await _build_gate(
        opened, record, me, rules, folders_read or not opened.folders, chats
    )
    return Context(
        client,
        me,
        exclusions,
        checker.with_gate(gate),
        chats,
        unreadable,
        result,
        rules=kept,
        lookup=lookup,
        upgrade_unchecked=unchecked_upgrades,
    )


async def _check_topics(
    client: TelegramPort,
    waiter: FloodWaiter,
    exclusions: ExclusionList,
    checker: Access,
    chats: Iterable[ChatInfo],
) -> access.TopicState:
    """The topic check of one call (spec 018, tech spec 2.3), one request per topic group.

    A wholly excluded group is skipped (no request). A group outside the chat list, not a
    forum supergroup, or whose request fails is unchecked. A listed topic Telegram does not
    return as live is a list problem (the lowest line wins). Raises `ApiKeysRejected`,
    `LongWait`, `Offline`, and `SignInInvalid` for an ended sign-in.
    """
    by_id = {chat.chat_id: chat for chat in chats}
    checked: dict[int, frozenset[int]] = {}
    unchecked: set[int] = set()
    missing: list[tuple[int, int, int]] = []
    groups = sorted(exclusions.topics.items(), key=lambda item: min(item[1].values()))
    for group, lines in groups:
        chat = by_id.get(group)
        if group in exclusions.notes or (chat is not None and checker.is_excluded(chat)):
            continue
        if chat is None or chat.kind is not ChatKind.SUPERGROUP or not chat.forum:
            unchecked.add(group)
            continue
        numbers = tuple(lines)
        try:
            existing = await waiter.call(functools.partial(client.topic_titles, group, numbers))
        except SessionEnded as exc:
            raise SignInInvalid("SignInInvalid") from exc
        except (ApiKeysRejected, LongWait, Offline):
            raise
        except TgError as exc:
            _log.warning("topics cannot be checked (%s)", exc.error_name)
            unchecked.add(group)
            continue
        missing += [(line, group, n) for n, line in lines.items() if n not in existing]
        checked[group] = frozenset(numbers)
    problem = None
    if missing:
        line, group, number = min(missing)
        problem = access.ListProblem(line, errors.exclusion_unknown_topic(group, number))
    return access.TopicState(checked, frozenset(unchecked), problem)


async def prepare(
    client: TelegramPort,
    waiter: FloodWaiter,
    exclusions: ExclusionList,
    *,
    tolerate_folders_failure: bool = False,
    cached: CachedChats | None = None,
    opened: OpenedList | None = None,
    record: Path | None = None,
    read_folders: bool = False,
) -> Context:
    """Steps 3 to 5 and the dialog pass, after `require_list_ok` (or a tolerant caller)."""
    me = await sign_in_check(client, waiter)
    return await build_context(
        client,
        me,
        exclusions,
        waiter,
        tolerate_folders_failure=tolerate_folders_failure,
        cached=cached,
        opened=opened,
        record=record,
        read_folders=read_folders,
    )


def problem_text(ctx: Context) -> str | None:
    """The text for `ctx.folders_unreadable` or `ctx.access.problem`, else `None`."""
    if ctx.folders_unreadable:
        return errors.FOLDERS_UNREADABLE
    if ctx.upgrade_unchecked:
        return errors.UPGRADE_CHECK_FAILED
    if ctx.access.problem is not None:
        return ctx.access.problem.message
    return None


def reject_stored_keys(rejected: Credentials | None) -> str:
    """Delete the whole Keychain item that holds the `rejected` app keys (they can never work)
    and return the text. An item with other keys, stored since then, stays; so does the item
    when the rejected keys are not known.

    If the Keychain refuses the delete, the item stays and the Keychain-failure text is returned.
    """
    if rejected is None:
        return errors.API_KEYS_REJECTED
    try:
        kept = secrets_store.delete(rejected)
    except secrets_store.STORE_ERRORS as exc:
        return errors.message_for(exc)
    return errors.API_KEYS_STORED_REJECTED if kept is None else errors.API_KEYS_REJECTED_NEWER_KEPT


def shown_draft(access: Access, chat: ChatInfo) -> DraftInfo | None:
    """The draft of `chat` that may be shown (spec 060), else None: none for an excluded or
    closed chat; in a group with an excluded topic none of that topic or of an unknown one.
    The only place where the draft of a chat is read."""
    draft = chat.draft
    if draft is None:
        return None
    readable = access.try_check(chat)
    if readable is None or in_excluded_topic(draft.topic_id, readable.skip_topics):
        return None
    return draft


def _kept_chats(access: Access, chats: list[ChatInfo]) -> list[ChatInfo]:
    """The chat list as it is kept for 60 seconds: with no draft that may not be shown."""

    def kept(chat: ChatInfo) -> ChatInfo:
        if chat.draft is None:
            return chat
        try:
            draft = shown_draft(access, chat)
        except TgError:
            draft = None  # a list problem: the call fails with its own text; keep no draft
        return replace(chat, draft=draft)

    return [kept(chat) for chat in chats]


def _entry(ctx: Context, client: TelegramPort) -> CachedChats:
    return CachedChats(
        _kept_chats(ctx.access, ctx.chats),
        client.export_peers(),
        client.upgraded_groups(),
        ctx.lookup,
    )


@contextlib.asynccontextmanager
async def call_context(
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    *,
    read_folders: bool = False,
) -> AsyncIterator[Context]:
    """One MCP tool call: steps 1 to 5 and the dialog pass, then disconnect in `finally`.

    With a `cache`, a fresh entry for the stored session string replaces the dialog pass; every
    other step still runs. An ended sign-in drops the entry. `read_folders` (the folder tools
    only): the folders are read on every call; a failure raises `FoldersUnreadable`.
    Raises our error types, including `ExclusionListProblem` for an unknown folder name.

    The connection lock is held from before `connect` to after `disconnect` (spec 063); the
    checks that need no Telegram answer before it.
    """
    checked = _checks_before_connecting(exclusion_path)
    async with connection_lock.held() as waited:
        if waited:  # a sign-in or a list may have changed meanwhile
            checked = _checks_before_connecting(exclusion_path)
        async with _connected(
            checked, client_factory, waiter, cache, read_folders=read_folders
        ) as ctx:
            yield ctx


type _Checked = tuple[Credentials, ExclusionList, Path | None, OpenedList]


def _checks_before_connecting(exclusion_path: Path | None) -> _Checked:
    creds = load_signed_in()
    exclusions = load_exclusions(exclusion_path)
    require_list_ok(exclusions)
    list_path = exclusion_path if exclusion_path is not None else access.default_path()
    opened = access.load_opened(access.opened_path(list_path))  # read on every call
    if opened.problem is not None and opened.problem.missing:
        raise opened.problem.error()  # no opened list file: refuse before any connection
    return creds, exclusions, list_path, opened


@contextlib.asynccontextmanager
async def _connected(
    checked: _Checked,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    cache: ChatListCache | None,
    *,
    read_folders: bool,
) -> AsyncIterator[Context]:
    """The part of `call_context` that has a client."""
    creds, exclusions, list_path, opened = checked
    session = creds.session or ""
    cached = cache.get(session) if cache is not None else None
    client = client_factory(creds)
    try:
        with clearing_ended_session(creds.session):
            ctx = await prepare(
                client,
                waiter,
                exclusions,
                cached=cached,
                opened=opened,
                record=access.record_path(list_path),
                read_folders=read_folders,
            )
            if cache is not None and cached is None:
                cache.put(session, _entry(ctx, client))
            elif cache is not None and cached is not None and cached.lookup.stale:
                # spec 056: the kept list turned out to be older than an upgrade, so it is read
                # again, once: the list read here is not asked whether it is stale. A failure
                # raises and leaves the entry stale: nothing is read with that list, and the
                # next call tries again. No lock: the server runs one tool call at a time, and
                # calls that did run together would each read the list for themselves.
                known = {**cached.upgraded, **cached.lookup.upgraded}
                ctx = await build_context(
                    client,
                    ctx.me,
                    exclusions,
                    waiter,
                    opened=opened,
                    record=access.record_path(list_path),
                    read_folders=read_folders,
                    known_upgrades=known,
                )
                cache.put(session, _entry(ctx, client))
                cached = None
            if ctx.access.problem is not None:
                raise ctx.access.problem.error()
            gate = ctx.access.gate
            if gate is not None and gate.problem is not None:
                # Functional 2.1: an opened-list or record mistake answers every tool with its
                # text, as an exclusion mistake does (which wins, raised just above).
                raise gate.problem.error()
            if (
                cache is not None
                and cached is not None
                and gate is not None
                and gate.problem is None
            ):
                ctx = replace(ctx, refresher=_Refresher(waiter, cache, session))
            yield ctx
    except SignInInvalid:
        if cache is not None:
            cache.drop()
        raise
    except ApiKeysRejected as exc:
        exc.keys = creds.without_session()  # `reject_stored_keys` deletes only these
        raise
    finally:
        # Shielded: a cancelled call must not give up the connection lock while connected.
        with anyio.CancelScope(shield=True), contextlib.suppress(TgError):
            await client.disconnect()  # a failure must not hide the real outcome


@dataclass(frozen=True)
class FindResult:
    """`chats`: at most 20, in Telegram order. `more`: matches beyond them.
    `by_words` (spec 033): the whole text matched nothing and `chats` hold some of its
    words instead; `more` counts the chats beyond the fallback cap."""

    chats: list[ChatInfo]
    more: int
    by_words: bool = False


def _shown(chat: ChatInfo) -> str:
    # The name shown in the answer: Saved Messages has the owner's own name in Telegram.
    return SAVED_MESSAGES if chat.kind is ChatKind.SAVED_MESSAGES else display_name(chat.name)


def _matches(chat: ChatInfo, needle: str, forms: frozenset[str]) -> bool:
    """Today's comparison OR the folded one (spec 033): nothing that matched before is lost."""
    shown = _shown(chat)
    handle = needle.removeprefix("@")
    if needle in shown.casefold():
        return True
    if handle and chat.username is not None and handle in chat.username.casefold():
        return True
    return any(n in f for n in forms for f in folds(shown))


def _exact(chat: ChatInfo, forms: frozenset[str]) -> bool:
    """A folded form of the chat name equals a folded form of the whole text (spec 033)."""
    return bool(forms & folds(_shown(chat)))


_FALLBACK_EDGE = re.compile(r"^[^a-z0-9]+|[^a-z0-9]+$")
_FALLBACK_LETTERS = frozenset("abcdefghijklmnopqrstuvwxyz")


def _fallback_words(needle: str) -> list[tuple[str, ...]]:
    """The folded variants of each word of `needle` that has 4 or more folded letters.

    A word is a part between spaces; its edges are stripped of what is not a letter or a
    digit, so "кино," still gives "kino". Each entry is the variant tuple of one distinct
    word, primary first.
    """
    words: list[tuple[str, ...]] = []
    seen: set[tuple[str, ...]] = set()
    for word in needle.split():
        # The word as typed, then composed (NFC): an accent typed as its own sign equals the
        # composed letter, and no earlier match is lost.
        readings = (word, unicodedata.normalize("NFC", word))
        kept: list[str] = []
        for reading in dict.fromkeys(readings):
            forms = [_FALLBACK_EDGE.sub("", form) for form in fold_variants(reading)]
            if forms and sum(ch in _FALLBACK_LETTERS for ch in forms[0]) >= 4:
                kept += (form for form in forms if form)
        stripped = tuple(dict.fromkeys(kept))
        if stripped and stripped not in seen:
            seen.add(stripped)
            words.append(stripped)
    return words


def _word_scores(pool: list[ChatInfo], needle: str) -> list[tuple[ChatInfo, int]]:
    """The access-filtered chats holding at least one fallback word, with the count of
    their matching words (spec 033). The same folded comparison as `_matches`, variants
    included; the @username test does not apply to words."""
    words = _fallback_words(needle)
    if not words:
        return []
    scored = []
    for chat in pool:
        name_forms = folds(_shown(chat))
        count = sum(1 for variants in words if any(n in f for n in variants for f in name_forms))
        if count:
            scored.append((chat, count))
    return scored


async def find_chats(
    text: str,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
) -> FindResult:
    """Chats whose name or @name contains `text` (functional spec 2.2).

    Excluded chats are removed before matching, so they are not listed and not counted.
    """
    async with call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        needle = display_name(text).casefold()
        forms = folds(text)
        # A text empty after the rule matches no chat (`"" in name` would match every chat).
        pool = ctx.access.filter(ctx.chats)
        matches = [chat for chat in pool if _matches(chat, needle, forms)] if needle else []
        # Exact folded matches first; the sort is stable, so the chat-list order stays inside
        # each group (spec 033).
        if forms:
            matches.sort(key=lambda chat: not _exact(chat, forms))
        # The word fallback (spec 033): only when the whole text matched nothing, the text
        # holds two or more words and is not an @name.
        by_words = False
        fallback_more = 0
        if not matches and needle and not text.startswith("@") and len(needle.split()) >= 2:
            scored = _word_scores(pool, needle)
            if scored:
                # More matching words first; the sort is stable, so the chat-list order
                # stays inside each count.
                scored.sort(key=lambda item: -item[1])
                by_words = True
                fallback_more = max(0, len(scored) - MAX_FALLBACK)
                matches = [chat for chat, _count in scored[:MAX_FALLBACK]]
        handle = text.removeprefix("@")
        known = {chat.username.casefold() for chat in ctx.chats if chat.username}
        if (
            text.startswith("@")
            and _PUBLIC_NAME.fullmatch(handle)
            and handle.casefold() not in known
        ):
            public = await waiter.call(lambda: ctx.client.resolve_public(handle))
            seen = {chat.chat_id for chat in ctx.chats}
            if public is not None and public.chat_id not in seen:
                fresh = await refresh_context(ctx)  # it may be a chat joined a moment ago
                joined = {chat.chat_id: chat for chat in fresh.chats}
                matches.extend(fresh.access.filter([joined.get(public.chat_id, public)]))
    if by_words:
        return FindResult(matches, fallback_more, by_words=True)
    return FindResult(matches[:MAX_FIND_RESULTS], max(0, len(matches) - MAX_FIND_RESULTS))


@dataclass(frozen=True)
class ReadResult:
    """`period`: the answer was limited to a period (changes the empty-answer text)."""

    page: MessagePage
    period: bool
    # Spec 037: an answer of pinned messages; `before` and `topic` say whether those inputs
    # were given (they change the empty-answer text).
    pinned: bool = False
    before: bool = False
    topic: bool = False
    # A pinned answer of a group with an excluded topic: pins without topic information are
    # not in it, and the answer says so.
    unlabelled_left_out: bool = False
    fixed_since: datetime.datetime | None = None  # the start, when `since_hours` was given


def parse_period(
    since_hours: int | None, since: str | None, now: datetime.datetime | None = None
) -> datetime.datetime | None:
    """The start of the period as an aware datetime, or `None`. Raises `InvalidInput`.

    `since` is ISO 8601 (a date or a date-time); without an offset it is the computer's local time.
    """
    if since_hours is not None and since is not None:
        raise InvalidInput(errors.BOTH_PERIOD_ARGUMENTS)
    if since_hours is not None:
        return (now or datetime.datetime.now(datetime.UTC)) - datetime.timedelta(hours=since_hours)
    if since is None:
        return None
    try:
        return datetime.datetime.fromisoformat(since.strip()).astimezone()
    except (ValueError, OverflowError, OSError) as exc:  # year 9999; before 1970 on Windows
        raise InvalidInput(errors.bad_since(since)) from exc


def parse_moment(text: str) -> datetime.datetime:
    """A date or date-time (ISO 8601) as an aware datetime; no offset means the computer's local
    time and a date alone means local midnight. Raises `InvalidInput` with the "before" text.
    """
    try:
        return datetime.datetime.fromisoformat(text.strip()).astimezone()
    except (ValueError, OverflowError, OSError) as exc:
        raise InvalidInput(errors.BAD_BEFORE) from exc


async def resolve_chat(ctx: Context, waiter: FloodWaiter, chat: str | int) -> ChatInfo:
    """A chat number from the dialog index, or an @name (dialogs first, then a public chat).

    Raises `ChatNotFound`. The access check is the caller's next step.
    """
    text = str(chat).strip()
    if re.fullmatch(r"-?[0-9]{1,19}", text):
        number = int(text)
        found = next((c for c in ctx.chats if c.chat_id == number), None)
    elif text.startswith("@"):
        handle = text[1:]
        found = next(
            (c for c in ctx.chats if c.username and c.username.casefold() == handle.casefold()),
            None,
        )
        if found is None and _PUBLIC_NAME.fullmatch(handle):
            public = await waiter.call(lambda: ctx.client.resolve_public(handle))
            if public is not None and public.kind in (ChatKind.CHANNEL, ChatKind.SUPERGROUP):
                fresh = await refresh_context(ctx)  # it may be a chat joined a moment ago
                found = next((c for c in fresh.chats if c.chat_id == public.chat_id), public)
    else:
        found = None
    if found is None:
        raise ChatNotFound(text)
    return found


def _name_hidden(access: Access, by_number: dict[int, ChatInfo], source: ChatInfo) -> bool:
    """Does the name of `source` stay hidden? The dialog-pass chat with the same number wins.

    A source known only by number with kind CHANNEL may be a supergroup (no entity, so
    `megagroup` is unknown): it hides when either reading hides (lean closed).
    """
    known = by_number.get(source.chat_id)
    if known is not None:
        return access.hides_name(known)
    if source.kind is ChatKind.CHANNEL and not source.kind_known:
        return access.hides_name(source) or access.hides_name(
            replace(source, kind=ChatKind.SUPERGROUP)
        )
    return access.hides_name(source)


_MARKED_CHANNEL = -1_000_000_000_000  # marked numbers at or below are channels and supergroups


def _numbered(chat_id: int) -> tuple[ChatInfo, ...]:
    """The chats a bare marked number can stand for: every reading of it (lean closed)."""
    if chat_id <= _MARKED_CHANNEL:
        kinds: tuple[ChatKind, ...] = (ChatKind.CHANNEL, ChatKind.SUPERGROUP)
    elif chat_id < 0:
        kinds = (ChatKind.GROUP,)
    else:
        kinds = (ChatKind.PERSON, ChatKind.BOT)
    return tuple(ChatInfo(chat_id, kind, "", None, False) for kind in kinds)


def _chat_hidden(access: Access, by_number: dict[int, ChatInfo], chats: Iterable[ChatInfo]) -> bool:
    """True when one of the chats is excluded or closed (spec 040, functional C). The
    dialog-pass chat with the same number wins."""
    return any(
        chat.kind is not ChatKind.SAVED_MESSAGES
        and (access.hides_name(chat) or access.is_unavailable(chat))
        for chat in (by_number.get(c.chat_id, c) for c in chats)
    )


def _address_hidden(access: Access, by_number: dict[int, ChatInfo], address: str) -> bool:
    """True when an address names an excluded or closed chat or an excluded topic, as far as
    the exclusion list and the chat list of this call tell, or cannot be decided. No request
    is made."""
    if any(_target_hidden(access, by_number, t) for t in chat_targets(address)):
        return True
    return _loosely_hidden(access, by_number, address)


def _loosely_hidden(access: Access, by_number: dict[int, ChatInfo], address: str) -> bool:
    """True when the name or number of an excluded or closed chat stands in `address` in a
    form that `chat_targets` does not read (spec 056)."""
    names, numbers = loose_reading(address)
    # The names are compared first: the access check is made only for a chat that is named.
    named = (
        chat
        for chat in (by_number.values() if names else ())
        if any(name and name.casefold() in names for name in (chat.username, *chat.usernames))
    )
    if _chat_hidden(access, by_number, named):
        return True
    return _chat_hidden(access, by_number, (c for n in numbers for c in _numbered(n)))


def _target_hidden(access: Access, by_number: dict[int, ChatInfo], target: ChatTarget) -> bool:
    if target.chat_id is not None:
        chats = _numbered(target.chat_id)
        if target.channel_id is not None:
            chats += _numbered(target.channel_id)
    elif target.username is not None:
        chats = tuple(
            c
            for c in by_number.values()
            if target.username in {n.casefold() for n in (c.username, *c.usernames) if n}
        )
    else:
        return True  # it cannot be decided: show less
    if _chat_hidden(access, by_number, chats):
        return True
    return any(access.listed_topics(c.chat_id) & target.topics for c in chats)


def _hide_in_links(
    access: Access, by_number: dict[int, ChatInfo], message: MessageInfo
) -> MessageInfo:
    """The hidden-chat rule of spec 040 on a message's links and on the guarded parts of its
    rich post; the text of the post is built again with what may be shown."""
    hidden = {
        number
        for number, ref in enumerate(message.rich_refs)
        if (ref.chat is not None and _chat_hidden(access, by_number, (ref.chat,)))
        or (ref.address is not None and _address_hidden(access, by_number, ref.address))
    }
    links = tuple(
        replace(
            link,
            checked=True,
            chat_hidden=_address_hidden(access, by_number, link.address),
            refs=(),
        )
        for link in message.links
        if not hidden.intersection(link.refs)
    )
    text = message.text
    if message.rich_lines:
        text = compose(message.plain, message.rich_lines, message.rich_refs, hidden)
    return replace(message, text=text, links=links, rich_lines=(), rich_refs=())


def _comments_hidden(access: Access, by_number: dict[int, ChatInfo], group: int) -> bool:
    """True when the discussion group of a post is excluded, closed, holds an excluded topic
    or could not be checked (spec 043). A group not among the owner's chats is checked by its
    number and by the excluded folders; the gate closes the owner's chats only."""
    chat = ChatInfo(group, ChatKind.SUPERGROUP, "", None, False)
    return _chat_hidden(access, by_number, (chat,)) or bool(access.listed_topics(group))


def draft_message(
    access: Access, by_number: dict[int, ChatInfo], chat_id: int, draft: DraftInfo
) -> MessageInfo:
    """A draft as a message, so its links pass the same hiding rules as message text."""
    message = MessageInfo(
        id=0,
        date=draft.date or datetime.datetime.fromtimestamp(0, datetime.UTC),
        sender_name="",
        sender_username=None,
        text=draft.text,
        media_label="[media]" if draft.media and not draft.text.strip() else None,
        reply_to=draft.reply_to,
        links=draft.links,
    )
    (message,) = hide_excluded_names(access, by_number, chat_id, [message])
    return message


def hide_excluded_names(
    access: Access,
    by_number: dict[int, ChatInfo],
    chat_id: int,
    messages: Iterable[MessageInfo],
    *,
    extras: bool = False,
) -> tuple[MessageInfo, ...]:
    """Replace the names of excluded chats in forward lines (spec 005, tech spec 2.4), let
    the name of a shared contact show only when it is not hidden (spec 048), apply
    the hidden-chat rule to links and rich posts (spec 040), and let the comment count of a
    post show only when its discussion group is not hidden (spec 043).

    `chat_id` is the chat the messages belong to: a sender equal to it is never hidden.
    A message with nothing to hide is returned as the same object.
    `extras` (the four tools that read one chat, spec 077): make the quote, preview and button
    lines. Without it the raw values are dropped.
    """
    lookup = None
    if extras:
        from tg_reader import message_extras  # late: it uses `chat_facts`, which uses this

        lookup = message_extras.Lookup(access, by_number)

    def one(message: MessageInfo) -> MessageInfo:
        if message.comments_group is not None and not _comments_hidden(
            access, by_number, message.comments_group
        ):
            message = replace(message, comments_shown=True)
        if message.links or message.rich_lines:
            message = _hide_in_links(access, by_number, message)
        if message.quote or message.preview or message.buttons:
            if lookup is None:
                message = replace(message, quote=None, preview=None, buttons=())
            else:
                message = message_extras.apply(lookup, chat_id, message)
        source = message.forward_source
        if (
            source is not None
            and message.forward is not None
            and message.forward != HIDDEN_FORWARD
            and _name_hidden(access, by_number, source)
        ):
            message = replace(message, forward=HIDDEN_FORWARD)
        sender = message.sender_source
        if (
            sender is not None
            and sender.chat_id != chat_id
            and _name_hidden(access, by_number, sender)
        ):
            message = replace(message, sender_name=HIDDEN_SENDER, sender_username=None)
        contact = message.contact
        if (
            contact is not None
            and contact.source is not None
            and not _name_hidden(access, by_number, contact.source)
        ):
            message = replace(message, contact=replace(contact, shown=True))
        event = message.event
        if event is not None:
            people = tuple(
                Person(HIDDEN_SENDER, None)
                if person.source is not None and _name_hidden(access, by_number, person.source)
                else person
                for person in event.people
            )
            if any(new is not old for new, old in zip(people, event.people, strict=True)):
                message = replace(message, event=replace(event, people=people))
        return message

    return tuple(one(message) for message in messages)


def _hidden_page(
    ctx: Context, chat_id: int, page: MessagePage, *, extras: bool = False
) -> MessagePage:
    by_number = {chat.chat_id: chat for chat in ctx.chats}
    messages = hide_excluded_names(ctx.access, by_number, chat_id, page.messages, extras=extras)
    return replace(page, messages=messages)


# --- Topic labels (spec 018, tech spec 2.6) ----------------------------------

MAX_NAMED_FORUMS = 10  # forum groups whose topic names one search of all chats asks for
TOPICS_PER_REQUEST = 100  # Telegram's limit of topic numbers per names request


async def _topic_names(
    ctx: Context, waiter: FloodWaiter, chat_id: int, numbers: tuple[int, ...]
) -> dict[int, str]:
    """The names of live topics among `numbers`; `{}` when the request fails, so a label never
    turns a good answer into an error. Only the error name is logged."""
    try:
        return await waiter.call(lambda: ctx.client.topic_titles(chat_id, numbers))
    except SessionEnded as exc:
        raise SignInInvalid("SignInInvalid") from exc
    except (ApiKeysRejected, Offline):
        raise
    except TgError as exc:
        _log.warning("topic names unavailable (%s)", exc.error_name)
        return {}


async def label_topics(
    ctx: Context,
    waiter: FloodWaiter,
    chat: ChatInfo,
    messages: Iterable[MessageInfo],
    *,
    named: bool = True,
) -> tuple[MessageInfo, ...]:
    """The messages with their topic label when `chat` is a forum group (else unchanged): one
    names request for the topic numbers shown; `named=False` shows the numbers only."""
    messages = tuple(messages)
    if not chat.forum:
        return messages
    topics = [topic_of(chat, m) for m in messages]
    numbers = tuple(dict.fromkeys(n for n in topics if n is not None))
    names: dict[int, str] = {}
    if named and numbers:
        names = await _topic_names(ctx, waiter, chat.chat_id, numbers[:TOPICS_PER_REQUEST])
    return tuple(
        m if n is None else replace(m, topic=TopicLabel(n, names.get(n)))
        for m, n in zip(messages, topics, strict=True)
    )


async def _labelled_shown(
    ctx: Context, waiter: FloodWaiter, shown: tuple[Shown, ...]
) -> tuple[Shown, ...]:
    """Topic labels for search in all chats: names for the first 10 forum groups only."""
    forums = list(dict.fromkeys(i.readable.chat.chat_id for i in shown if i.readable.chat.forum))
    named = set(forums[:MAX_NAMED_FORUMS])
    labels: dict[tuple[int, int], MessageInfo] = {}
    for chat_id in forums:
        items = [i for i in shown if i.readable.chat.chat_id == chat_id]
        chat = items[0].readable.chat
        done = await label_topics(
            ctx, waiter, chat, (i.message for i in items), named=chat_id in named
        )
        labels.update(((chat_id, m.id), m) for m in done)
    return tuple(
        replace(i, message=labels.get((i.readable.chat.chat_id, i.message.id), i.message))
        for i in shown
    )


class ChatNote(Protocol):
    """What the chat-taking calls fill for the call log (spec 020): the chat number once found.
    The server's `CallNote` has it; this module never imports the log."""

    chat: int | None


async def read_messages(
    chat: str | int,
    limit: int,
    before_message: int | None,
    since_hours: int | None,
    since: str | None,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    note: ChatNote | None = None,
    topic: str | int | None = None,
    pinned_only: bool = False,
) -> ReadResult:
    """Newest messages of one chat that is not excluded (functional spec 2.3).

    The period arguments are checked before any connection. `limit` above 100 is read as 100.
    """
    start = parse_period(since_hours, since)
    async with call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        target = await resolve_chat(ctx, waiter, chat)
        if note is not None:
            note.chat = target.chat_id
        ctx = current(ctx)
        readable = ctx.access.check(target)
        # A topic is passed only when given: without one the call is exactly the old one.
        topic_arg: dict[str, int] = {}
        if topic is not None:
            topic_arg["topic"] = await resolve_topic(ctx, waiter, readable, topic)
        if pinned_only:
            page = await _pinned_messages(
                ctx,
                waiter,
                chat,
                readable,
                min(limit, MAX_READ_LIMIT),
                before_message,
                start,
                topic_arg.get("topic"),
            )
        else:
            try:
                page = await waiter.call(
                    lambda: ctx.client.read_messages(
                        readable,
                        limit=min(limit, MAX_READ_LIMIT),
                        before=before_message,
                        since=start,
                        **topic_arg,
                    )
                )
            except SessionEnded as exc:
                raise SignInInvalid("SignInInvalid") from exc
            except TgError as exc:
                if type(exc) is TgError and exc.error_name == "ChatNotFound":
                    raise ChatNotFound(str(chat).strip()) from exc
                raise
        page = _hidden_page(ctx, target.chat_id, page, extras=True)
        page = replace(page, messages=await label_topics(ctx, waiter, target, page.messages))
    return ReadResult(
        page,
        start is not None,
        pinned=pinned_only,
        before=before_message is not None,
        topic=topic is not None,
        unlabelled_left_out=pinned_only and bool(readable.skip_topics),
        fixed_since=None if since_hours is None else start,
    )


async def _pinned_messages(
    ctx: Context,
    waiter: FloodWaiter,
    chat: str | int,
    readable: Readable,
    limit: int,
    before_message: int | None,
    start: datetime.datetime | None,
    topic: int | None,
) -> MessagePage:
    """Up to `limit` pinned messages, newest first (spec 037): one `waiter.call` per page of
    the pinned search, at most `MAX_PINNED_PAGES`. The topic is chosen here.

    A group with an excluded topic drops every pin without topic information: it would count
    as General, and Telegram may have left the topic off a pin of the excluded one."""
    found: list[MessageInfo] = []
    offset_id = before_message or 0
    paging = Paging(offset_id)
    for _ in range(MAX_PINNED_PAGES):
        page = await _reader_call(
            chat,
            waiter,
            functools.partial(ctx.client.pinned_page, readable, offset_id=offset_id),
        )
        for message in page.messages:
            if start is not None and message.date < start:
                return MessagePage(tuple(found), False)
            if topic is not None and topic_of(readable.chat, message) != topic:
                continue
            if not readable.allows(message):  # never a pin of an excluded topic
                continue
            if readable.skip_topics and message.topic_id is None:
                continue
            if len(found) == limit:
                return MessagePage(tuple(found), True)
            found.append(message)
        following = paging.step(page.next_offset_id, page.received, page.total)
        if following is None:
            return MessagePage(tuple(found), False)
        offset_id = following
    # The cap stopped the loop: the next part starts at the oldest message looked at.
    return MessagePage(tuple(found), True, scanned_to=offset_id)


@dataclass(frozen=True)
class AroundResult:
    """The window around one message (spec 017): `older` and `newer` newest first, without the
    target. `at_start`: no message is older than the window. `at_newest`: none is newer."""

    target: MessageInfo
    older: tuple[MessageInfo, ...]
    newer: tuple[MessageInfo, ...]
    at_start: bool
    at_newest: bool


def _whole_count(value: int | float, low: int, high: int, text: str) -> int:
    """A whole number from `low` to `high` as a plain `int`, else `InvalidInput(text)`.

    A `bool` is refused first (it passes `int | float`); a float must be finite and whole.
    """
    if isinstance(value, bool):
        raise InvalidInput(text)
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise InvalidInput(text)
        value = int(value)
    if not low <= value <= high:
        raise InvalidInput(text)
    return value


def validate_around(messages_before: int | float, messages_after: int | float) -> tuple[int, int]:
    """The two counts of `read_around` as plain ints; checked before any connection."""
    text = errors.ASK_AROUND_COUNTS
    return (
        _whole_count(messages_before, 0, MAX_AROUND, text),
        _whole_count(messages_after, 0, MAX_AROUND, text),
    )


async def _reader_call[T](
    chat: str | int, waiter: FloodWaiter, request: Callable[[], Awaitable[T]]
) -> T:
    """One reader request through the waiter, with the errors of `read_messages`."""
    try:
        return await waiter.call(request)
    except SessionEnded as exc:
        raise SignInInvalid("SignInInvalid") from exc
    except TgError as exc:
        if type(exc) is TgError and exc.error_name == "ChatNotFound":
            raise ChatNotFound(str(chat).strip()) from exc
        raise


reader_call = _reader_call  # for the modules beside this one (`file_search`)


async def read_around(
    chat: str | int,
    message: int,
    messages_before: int | float,
    messages_after: int | float,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    note: ChatNote | None = None,
) -> AroundResult:
    """The messages just before and after one message of a chat that is not excluded and not
    closed (functional 2.1, tech spec 2.3). The counts are checked before any connection; the
    message number only after the access check. Two requests, each in its own `waiter.call`.
    """
    before, after = validate_around(messages_before, messages_after)
    async with call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        target_chat = await resolve_chat(ctx, waiter, chat)
        if note is not None:
            note.chat = target_chat.chat_id
        ctx = current(ctx)
        readable = ctx.access.check(target_chat)
        if not 1 <= message <= MAX_MESSAGE_NUMBER:
            raise MessageNotFound("MessageNotFound")
        found = await _neighbours(ctx, waiter, chat, readable, message, before, after)
        if found.target is None:
            raise MessageNotFound("MessageNotFound")
        if found.target_excluded:
            raise TopicExcluded("TopicExcluded")
        wanted = found.target
        if wanted.rich_part:  # spec 040: only the asked message, at most one request
            wanted = await _whole_rich(ctx, waiter, chat, readable, wanted)
        older_found, newer_found = found.older, found.newer
        at_start, at_newest = found.at_start, found.at_newest
        by_number = {c.chat_id: c for c in ctx.chats}
        target, *older = hide_excluded_names(
            ctx.access, by_number, target_chat.chat_id, (wanted, *older_found), extras=True
        )
        newer = hide_excluded_names(
            ctx.access, by_number, target_chat.chat_id, reversed(newer_found), extras=True
        )
        target, *rest = await label_topics(ctx, waiter, target_chat, (target, *older, *newer))
        older, newer = rest[: len(older)], tuple(rest[len(older) :])
    return AroundResult(target, tuple(older), newer, at_start=at_start, at_newest=at_newest)


async def _whole_rich(
    ctx: Context,
    waiter: FloodWaiter,
    chat: str | int,
    readable: Readable,
    part: MessageInfo,
) -> MessageInfo:
    """The partial rich post `part` with the rest read (spec 040, functional A3), or `part`
    with `rich_rest_failed`. Only the rich fields are taken from the second answer. A lost
    sign-in, refused API keys and no connection stay errors."""
    try:
        full = await _reader_call(
            chat,
            waiter,
            functools.partial(ctx.client.full_rich, readable, message=part.id),
        )
    except (SignInInvalid, ApiKeysRejected, Offline):
        raise
    except TgError as exc:
        _log.warning("the rest of a rich post is unavailable (%s)", exc.error_name)
        full = None
    if (
        full is None
        or full.id != part.id
        or not full.rich
        or full.rich_part
        or not readable.allows(full)
    ):
        return replace(part, rich_rest_failed=True)
    return replace(
        part,
        text=full.text,
        plain=full.plain,
        links=full.links,
        rich_part=False,
        rich_incomplete=full.rich_incomplete,
        has_rich_files=full.has_rich_files,
        rich_lines=full.rich_lines,
        rich_refs=full.rich_refs,
    )


@dataclass(frozen=True, slots=True)
class Neighbours:
    """The window around one message (spec 017, shared with the search windows of spec 029).

    `target` is `None` when the message is not there (deleted, or never was); `target_excluded`
    when it belongs to an excluded topic. Both are known after the first request, so the second
    is then not made. `older` is newest first and `newer` oldest first, each at most the asked
    count. `next_older` / `next_newer`: the next kept message past each side, if one was read;
    `None` only means "nothing past this side was kept" (never derived from `at_start`).
    """

    target: MessageInfo | None
    older: tuple[MessageInfo, ...] = ()
    newer: tuple[MessageInfo, ...] = ()
    at_start: bool = False
    at_newest: bool = False
    next_older: int | None = None
    next_newer: int | None = None
    target_excluded: bool = False


async def _neighbours(
    ctx: Context,
    waiter: FloodWaiter,
    chat: str | int,
    readable: Readable,
    message: int,
    before: int,
    after: int,
) -> Neighbours:
    """Read the window around `message`: `messages_up_to` (`before + 2`), then `messages_after`
    (`after + 1`), each in its own `waiter.call`; past excluded topics with `_open_window`.
    The early outcomes return before the second request (the request count of `read_around`).
    """
    up_to = await _reader_call(
        chat,
        waiter,
        lambda: ctx.client.messages_up_to(readable, message=message, limit=before + 2),
    )
    if not up_to or up_to[0].id != message:
        return Neighbours(None)
    if not readable.allows(up_to[0]):
        return Neighbours(up_to[0], target_excluded=True)
    chunk = await _reader_call(
        chat,
        waiter,
        lambda: ctx.client.messages_after(readable, after=message, limit=after + 1),
    )
    older_found = up_to[1:]
    newer_found = chunk.messages
    at_start = len(older_found) < before + 1
    at_newest = len(chunk.messages) < after + 1
    if readable.skip_topics:
        older_found, newer_found, at_start, at_newest = await _open_window(
            ctx, waiter, chat, readable, up_to, chunk, before, after
        )
    return Neighbours(
        up_to[0],
        tuple(older_found[:before]),
        tuple(newer_found[:after]),
        at_start=at_start,
        at_newest=at_newest,
        next_older=older_found[before].id if len(older_found) > before else None,
        next_newer=newer_found[after].id if len(newer_found) > after else None,
    )


AROUND_SCAN_CAP = 3000  # messages one window looks at when it skips excluded topics (spec 018)


async def _open_window(
    ctx: Context,
    waiter: FloodWaiter,
    chat: str | int,
    readable: Readable,
    up_to: tuple[MessageInfo, ...],
    chunk: AfterChunk,
    before: int,
    after: int,
) -> tuple[tuple[MessageInfo, ...], tuple[MessageInfo, ...], bool, bool]:
    """The window of `read_around` past messages of excluded topics (spec 018, tech spec 2.6):
    such neighbours are left out and use no place; each side reads more, at most 100 per
    request, until it has enough, reaches the end, or the window looked at 3,000 messages.
    `at_start` and `at_newest` come from the raw answers. Returns older (newest first), newer
    (oldest first), `at_start`, `at_newest`."""
    looked = len(up_to) - 1 + len(chunk.messages)
    older = [m for m in up_to[1:] if readable.allows(m)]
    oldest = up_to[-1].id
    raw_end = len(up_to) < before + 2 or oldest <= 1  # message 1 is the first of every chat
    while len(older) < before + 1 and not raw_end and looked < AROUND_SCAN_CAP:
        ask = min(PAGE_SIZE, AROUND_SCAN_CAP - looked)
        start = oldest - 1
        raw = await _reader_call(
            chat,
            waiter,
            functools.partial(ctx.client.messages_up_to, readable, message=start, limit=ask),
        )
        looked += len(raw)
        older.extend(m for m in raw if readable.allows(m))
        raw_end = len(raw) < ask
        if raw:
            oldest = raw[-1].id
            raw_end = raw_end or oldest <= 1
    newer = [m for m in chunk.messages if readable.allows(m)]
    newer_end = chunk.end
    newest = chunk.messages[-1].id if chunk.messages else None
    while (
        len(newer) < after + 1 and not newer_end and newest is not None and looked < AROUND_SCAN_CAP
    ):
        ask = min(PAGE_SIZE, AROUND_SCAN_CAP - looked)
        last = newest
        more = await _reader_call(
            chat,
            waiter,
            functools.partial(ctx.client.messages_after, readable, after=last, limit=ask),
        )
        looked += len(more.messages)
        newer.extend(m for m in more.messages if readable.allows(m))
        newer_end = more.end
        if more.messages:
            newest = more.messages[-1].id
    at_start = raw_end and len(older) < before + 1
    at_newest = newer_end and len(newer) < after + 1
    return tuple(older), tuple(newer), at_start, at_newest


@dataclass(frozen=True)
class RepliesResult:
    """The direct replies to one message (spec 017), newest first. `more`: more replies were
    found than shown. `window_end`: the scan cap stopped the look at this message number."""

    target: MessageInfo
    replies: tuple[MessageInfo, ...]
    more: bool
    window_end: int | None
    comments: bool = False  # spec 043: the replies are the comments under a channel post
    note: str | None = None  # spec 043: the whole answer, when there are no comments to show
    next_before: int | None = None  # spec 043: where the next part of the comments starts


def validate_replies(limit: int | float) -> int:
    """The `read_replies` limit as a plain int; checked before any connection."""
    return _whole_count(limit, 1, MAX_REPLIES, errors.ASK_REPLIES)


_THREAD_REFUSED = frozenset({"MsgIdInvalid", "PeerIdInvalid", "TopicIdInvalid"})


def _replies_thread(kind: ChatKind, answered: MessageInfo) -> int | None:
    """The reply thread to ask for (tech spec 2.4 step 5): in a supergroup only, the thread's
    first message (`reply_top`, else the parent, else the message itself); `None` (the
    history) for every other kind of chat. Never a thread in a channel: there it would
    return the comments of the discussion group, another chat.
    """
    if kind is not ChatKind.SUPERGROUP:
        return None
    if answered.reply_top is not None:
        return answered.reply_top
    if answered.reply_to is not None:
        return answered.reply_to
    # A plain message of a forum topic: its replies are part of the topic's thread.
    if answered.topic_id == UNKNOWN_TOPIC:
        return None
    if answered.topic_id is not None and answered.topic_id > 0:
        return answered.topic_id
    return answered.id


async def read_replies(
    chat: str | int,
    message: int,
    limit: int | float,
    before_message: int | None,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    note: ChatNote | None = None,
) -> RepliesResult:
    """The direct replies to one message of a chat that is not excluded and not closed
    (functional 2.2, tech spec 2.4). The limit is checked before any connection; the message
    and paging numbers only after the access check. The scan goes up from the message in
    chunks of at most 100, each chunk in its own `waiter.call`.
    """
    shown = validate_replies(limit)
    async with call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        target_chat = await resolve_chat(ctx, waiter, chat)
        if note is not None:
            note.chat = target_chat.chat_id
        ctx = current(ctx)
        readable = ctx.access.check(target_chat)
        if not 1 <= message <= MAX_MESSAGE_NUMBER:
            raise MessageNotFound("MessageNotFound")
        found = await _reader_call(
            chat, waiter, lambda: ctx.client.messages_up_to(readable, message=message, limit=1)
        )
        if not found or found[0].id != message:
            raise MessageNotFound("MessageNotFound")
        if not readable.allows(found[0]):
            raise TopicExcluded("TopicExcluded")
        if target_chat.kind is ChatKind.CHANNEL:  # spec 043: the comments under the post
            return await _comments(ctx, waiter, chat, readable, found[0], shown, before_message)
        stop_at = before_message
        if stop_at is not None:
            if not message < stop_at <= MAX_MESSAGE_NUMBER:
                raise NotAReply("NotAReply")
            paging = await _reader_call(
                chat,
                waiter,
                lambda: ctx.client.messages_up_to(readable, message=stop_at, limit=1),
            )
            if not paging or paging[0].id != stop_at or paging[0].reply_to != message:
                raise NotAReply("NotAReply")
        thread = _replies_thread(target_chat.kind, found[0])
        replies: list[MessageInfo] = []
        cursor = message
        looked_at = 0
        window_end: int | None = None
        thread_worked = False
        while True:
            try:
                chunk = await _reader_call(
                    chat,
                    waiter,
                    functools.partial(
                        ctx.client.messages_after,
                        readable,
                        after=cursor,
                        limit=min(PAGE_SIZE, REPLIES_SCAN_CAP - looked_at),
                        thread=thread,
                    ),
                )
            except TgError as exc:
                # Once, at the first thread request only: Telegram refused the thread, so the
                # history is checked instead, again from the message (tech spec 2.4 step 5).
                if thread is None or thread_worked or exc.error_name not in _THREAD_REFUSED:
                    raise
                _log.warning("reply thread refused (%s); checking the history", exc.error_name)
                thread = None
                continue
            thread_worked = True
            reached_stop = False
            for msg in chunk.messages:
                if stop_at is not None and msg.id >= stop_at:
                    reached_stop = True
                    break
                looked_at += 1
                cursor = msg.id
                if msg.reply_to == message and readable.allows(msg):
                    replies.append(msg)
            if reached_stop or chunk.end:
                break
            if looked_at >= REPLIES_SCAN_CAP:
                window_end = cursor
                break
        replies.reverse()
        by_number = {c.chat_id: c for c in ctx.chats}
        target, *kept = hide_excluded_names(
            ctx.access, by_number, target_chat.chat_id, (found[0], *replies[:shown]), extras=True
        )
        target, *kept = await label_topics(ctx, waiter, target_chat, (target, *kept))
    return RepliesResult(target, tuple(kept), len(replies) > shown, window_end)


async def _comments(
    ctx: Context,
    waiter: FloodWaiter,
    chat: str | int,
    readable: Readable,
    post: MessageInfo,
    shown: int,
    before_message: int | None,
) -> RepliesResult:
    """The comments under `post` of a channel (spec 043). The group is the one the post names;
    a group the chat list says is hidden ends the call before any request for comments, and only
    the post request has been made then. A group the list does not hold is checked again after
    that request, unless the answer says the owner is outside it. When the answer says the
    owner is a member, the group is checked as one of the owner's chats (the review gate); when
    it says neither, the chat list is read once. So a group joined a moment ago is not read as
    "not joined". A paging number is used as given: Telegram limits the thread to the post.
    """
    if before_message is not None and not 1 <= before_message <= MAX_MESSAGE_NUMBER:
        raise NotAReply("NotAReply")

    def empty(note: str) -> RepliesResult:
        return RepliesResult(post, (), False, None, comments=True, note=note)

    group = post.comments_group
    if group is None:
        return empty(errors.NO_COMMENT_SECTION)
    by_number = {c.chat_id: c for c in ctx.chats}
    if _comments_hidden(ctx.access, by_number, group):
        raise CommentsHidden("CommentsHidden")
    if post.comments == 0:
        return empty(errors.NO_COMMENTS)
    try:
        page = await _reader_call(
            chat,
            waiter,
            functools.partial(
                ctx.client.comments_page,
                readable,
                post=post.id,
                group=group,
                before=before_message,
                limit=shown,
            ),
        )
    except NoCommentSection:
        return empty(errors.NO_COMMENT_SECTION)
    if group not in by_number and page.member is not False:  # nothing is shown before this
        gate = ctx.access.gate
        if page.member is None:
            ctx = await refresh_context(ctx)
            by_number = {c.chat_id: c for c in ctx.chats}
        elif gate is not None:  # a member: one of the owner's chats, without a list read
            account = replace(gate, account_ids=gate.account_ids | {group})
            ctx = replace(ctx, access=ctx.access.with_gate(account))
        if _comments_hidden(ctx.access, by_number, group):
            raise CommentsHidden("CommentsHidden")
    if not page.messages and not page.more:
        return empty(errors.NO_COMMENTS if before_message is None else errors.NO_OLDER_COMMENTS)
    (header,) = hide_excluded_names(
        ctx.access, by_number, readable.chat.chat_id, (post,), extras=True
    )
    base = post.link
    comments = []
    for message in hide_excluded_names(ctx.access, by_number, group, page.messages, extras=True):
        # A direct comment answers the copy of the post: no reply line (spec 043, tech 2.4).
        nested = message.reply_top is not None and message.reply_to != message.reply_top
        comments.append(
            replace(
                message,
                reply_to=message.reply_to if nested else None,
                link=None if base is None else f"{base}?comment={message.id}",
            )
        )
    return RepliesResult(
        header, tuple(comments), page.more, None, comments=True, next_before=page.next_before
    )


@dataclass(frozen=True)
class SearchResult:
    """`words`: what was searched for (`None` with only a sender; used in the no-match text).
    `limited`: a period or "before" was given. `has_sender`: a sender was given. Both change
    the no-match text.
    """

    page: MessagePage
    words: str | None
    limited: bool = False
    has_sender: bool = False
    groups: tuple[Group, ...] | None = None  # spec 029: `None` = no window asked
    content: Content | None = None  # spec 042
    higher_limit: bool = False  # spec 042: a higher `limit` would show more
    fixed_since: datetime.datetime | None = None  # the start, when `since_hours` was given


@dataclass(frozen=True)
class SearchQuery:
    """The checked arguments of `search_chat`: `start`, `before_at` and `sender_text` are
    `None` when not given; `words` is `None` when empty or only spaces.
    """

    words: str | None
    start: datetime.datetime | None
    before_at: datetime.datetime | None
    sender_text: str | None = None
    content: Content | None = None  # spec 042


def _sender_text(sender: str | int | None) -> str | None:
    """The sender as given, trimmed; `None` when not given or only spaces."""
    return None if sender is None or not str(sender).strip() else str(sender).strip()


def parse_content(content: str | None) -> Content | None:
    """The type of content asked for (spec 042): `None` when not given or only spaces."""
    text = (content or "").strip().casefold()
    if not text:
        return None
    try:
        kind = Content(text)
    except ValueError:
        raise InvalidInput(errors.BAD_CONTENT) from None
    if kind is Content.VOICE:  # spec 057: not a type the searches offer
        raise InvalidInput(errors.BAD_CONTENT)
    return kind


def validate_search_chat(
    words: str | None,
    since_hours: int | None,
    since: str | None,
    before: str | None,
    now: datetime.datetime | None = None,
    sender: str | int | None = None,
    content: str | None = None,
) -> SearchQuery:
    """Check the arguments before any connection, in the order of functional spec 2.6 step 1."""
    if (content or "").strip().casefold() in ("voice", "audio"):
        raise InvalidInput(errors.SPOKEN_CONTENT)
    kind = parse_content(content)
    sender_text = _sender_text(sender)
    has_words = words is not None and bool(words.strip())
    if not has_words and sender_text is None and kind is None:
        raise InvalidInput(errors.GIVE_A_WORD)
    start = parse_period(since_hours, since, now)
    before_at = None if before is None else parse_moment(before)
    return SearchQuery(words if has_words else None, start, before_at, sender_text, kind)


async def resolve_sender(
    ctx: Context, waiter: FloodWaiter, text: str, *, allow_owner: bool = False
) -> ChatInfo:
    """The person or bot named by a chat number (the dialog pass) or an @name (functional 2.2).

    With `allow_owner` the owner (Saved Messages, by number or own @name) is a sender too.

    Raises `SenderNotFound`, `SenderNotPerson`, `SenderHidden` (excluded), the gate's problem,
    or `SenderNotOpen` (closed by the review gate), in that order of checks.
    A display name is not a sender name. Never hands a number or a name to Telethon.
    """
    found: ChatInfo | None = None
    # A longer number is no chat number (as in `person_info`), and `int` cannot read thousands
    # of digits.
    if re.fullmatch(r"-?[0-9]{1,19}", text):
        found = next((c for c in ctx.chats if c.chat_id == int(text)), None)
    else:
        handle = text.removeprefix("@")
        if _PUBLIC_NAME.fullmatch(handle):
            found = next(
                (c for c in ctx.chats if c.username and c.username.casefold() == handle.casefold()),
                None,
            )
            if found is None:
                found = await waiter.call(lambda: ctx.client.resolve_sender(handle))
                if found is not None:
                    ctx = await refresh_context(ctx)  # a chat started a moment ago
    if found is None:
        raise SenderNotFound(text)
    allowed: tuple[ChatKind, ...] = (ChatKind.PERSON, ChatKind.BOT)
    if allow_owner:
        allowed += (ChatKind.SAVED_MESSAGES,)
    if found.kind not in allowed:
        raise SenderNotPerson("SenderNotPerson")
    by_number = {chat.chat_id: chat for chat in ctx.chats}
    known = by_number.get(found.chat_id, found)
    if ctx.access.hides_name_by_exclusion(known):
        raise SenderHidden("SenderHidden")  # the excluded text wins (spec 015, tech spec 2.7)
    gate = ctx.access.gate
    if gate is not None and gate.problem is not None:
        raise gate.problem.error()  # as `try_check`: a gate problem lets no sender through
    if _name_hidden(ctx.access, by_number, found):
        raise SenderNotOpen("SenderNotOpen")
    return found


async def search_chat(
    chat: str | int,
    words: str | None,
    limit: int,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    since_hours: int | None = None,
    since: str | None = None,
    before: str | None = None,
    clock: Callable[[], float] = time.monotonic,
    now: datetime.datetime | None = None,
    sender: str | int | None = None,
    note: ChatNote | None = None,
    topic: str | int | None = None,
    messages_before: int | float = 0,
    messages_after: int | float = 0,
    content: str | None = None,
) -> SearchResult:
    """Messages of one chat that is not excluded that contain `words` (functional spec 2.4),
    optionally written by one person or bot or by the owner (`sender`; `words` are then optional).

    `limit` above 50 is read as 50. With a period, `before` or a sender, the reader searches at
    most `SEARCH_BUDGET` seconds (waits not counted) and `MAX_SCANNED` messages.
    With `messages_before` or `messages_after` (spec 029) at most 10 results, each with the
    messages around it, joined into groups after the search.
    """
    now = now or datetime.datetime.now(datetime.UTC)
    query = validate_search_chat(words, since_hours, since, before, now, sender, content)
    window_before, window_after = validate_window(messages_before, messages_after)
    windowed = window_before + window_after > 0
    if windowed:
        limit = min(limit, MAX_WINDOW_RESULTS)
    limited = query.start is not None or query.before_at is not None
    has_sender = query.sender_text is not None
    fixed = None if since_hours is None else query.start
    async with call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        target = await resolve_chat(ctx, waiter, chat)
        if note is not None:
            note.chat = target.chat_id
        ctx = current(ctx)
        readable = ctx.access.check(target)
        topic_number = None if topic is None else await resolve_topic(ctx, waiter, readable, topic)
        if query.content is not None and topic_number is not None:
            limited = True  # spec 042: the empty text of a type counts a topic as a limit
        sender_number: int | None = None
        if query.sender_text is not None:
            sender_number = (
                await resolve_sender(ctx, waiter, query.sender_text, allow_owner=True)
            ).chat_id
            ctx = current(ctx)
        if (
            (query.start is not None and query.start > now)
            or (
                query.start is not None
                and query.before_at is not None
                and query.before_at <= query.start
            )
            or (has_sender and target.kind is ChatKind.CHANNEL)  # posts have no person as sender
        ):
            # The answer is known: nothing can match. Every refusal above still came first.
            nothing = MessagePage((), False)
            return SearchResult(nothing, query.words, limited, has_sender, content=query.content)
        began = clock()
        waited_at_start = waiter.waited

        def should_stop() -> bool:
            return clock() - began - (waiter.waited - waited_at_start) >= SEARCH_BUDGET

        def firm_stop() -> bool:  # spec 042
            return clock() - began - (waiter.waited - waited_at_start) >= 2 * SEARCH_BUDGET

        # Spec 018: a skip of excluded topics runs with the budget and the cap too.
        bounded = limited or has_sender or bool(readable.skip_topics)
        extra: dict[str, Any] = (
            {"should_stop": should_stop, "scan_limit": MAX_SCANNED} if bounded else {}
        )
        higher = limit < (MAX_WINDOW_RESULTS if windowed else MAX_SEARCH_LIMIT)
        if query.content is not None:
            page = await _search_content(
                ctx,
                waiter,
                readable,
                query.content,
                query,
                sender_number,
                topic_number,
                min(limit, MAX_SEARCH_LIMIT),
                should_stop,
                firm_stop,
            )
            page = _hidden_page(ctx, target.chat_id, page)
            if windowed:
                result = await _search_chat_windows(
                    ctx, waiter, readable, page, query, window_before, window_after, limited
                )
                return replace(result, higher_limit=higher, fixed_since=fixed)
            page = replace(page, messages=await label_topics(ctx, waiter, target, page.messages))
            return SearchResult(
                page,
                query.words,
                limited,
                has_sender,
                content=query.content,
                higher_limit=higher,
                fixed_since=fixed,
            )
        if topic_number is not None:
            page = await _search_topic(
                ctx,
                waiter,
                readable,
                topic_number,
                query,
                sender_number,
                min(limit, MAX_SEARCH_LIMIT),
                should_stop if bounded else None,
            )
            page = _hidden_page(ctx, target.chat_id, _end_of_words_page(page, query.before_at))
            if windowed:
                result = await _search_chat_windows(
                    ctx, waiter, readable, page, query, window_before, window_after
                )
                return replace(result, higher_limit=higher, fixed_since=fixed)
            page = replace(page, messages=await label_topics(ctx, waiter, target, page.messages))
            return SearchResult(
                page, query.words, limited, has_sender, higher_limit=higher, fixed_since=fixed
            )
        try:
            page = await waiter.call(
                lambda: ctx.client.search_messages(
                    readable,
                    words=query.words,
                    limit=min(limit, MAX_SEARCH_LIMIT),
                    sender=sender_number,
                    since=query.start,
                    before=query.before_at,
                    **extra,
                )
            )
        except SessionEnded as exc:
            raise SignInInvalid("SignInInvalid") from exc
        except TgError as exc:
            if type(exc) is TgError and exc.error_name == "ChatNotFound":
                raise ChatNotFound(str(chat).strip()) from exc
            if type(exc) is TgError and exc.error_name == "SenderNotFound":
                raise SenderNotFound(query.sender_text or "") from exc
            raise
        page = _hidden_page(ctx, target.chat_id, _end_of_words_page(page, query.before_at))
        if windowed:
            result = await _search_chat_windows(
                ctx, waiter, readable, page, query, window_before, window_after
            )
            return replace(result, higher_limit=higher, fixed_since=fixed)
        page = replace(page, messages=await label_topics(ctx, waiter, target, page.messages))
    return SearchResult(
        page, query.words, limited, has_sender, higher_limit=higher, fixed_since=fixed
    )


async def _search_chat_windows(
    ctx: Context,
    waiter: FloodWaiter,
    readable: Readable,
    page: MessagePage,
    query: SearchQuery,
    before: int,
    after: int,
    limited: bool | None = None,
) -> SearchResult:
    """The `search_chat` result with windows (spec 029): the results as the search gave them
    (hidden names applied; topic labels come with the groups, one names request)."""
    results = [Shown(readable, message) for message in page.messages]
    groups = await _windows(ctx, waiter, results, before, after)
    if limited is None:  # without a type a topic is not a limit
        limited = query.start is not None or query.before_at is not None
    has_sender = query.sender_text is not None
    return SearchResult(page, query.words, limited, has_sender, groups, query.content)


@dataclass(frozen=True)
class Shown:
    """One result that passed the access check: the readable chat and its message."""

    readable: Readable
    message: MessageInfo


@dataclass(frozen=True)
class SearchAllResult:
    """`shown`: only results that passed `Access.try_check`. `words`: for the no-match text.

    `more`: the loop stopped early (limit, page cap or budget), never a guess from unchecked
    hits. `earliest_checked`: the earliest date of every checked hit, shown or dropped.
    """

    shown: tuple[Shown, ...]
    words: str | None  # None: a sender with no words (spec 014)
    more: bool = False
    earliest_checked: datetime.datetime | None = None
    continue_before: datetime.datetime | None = None
    limited: bool = False
    has_sender: bool = False
    not_searched: tuple[int, ...] = ()  # chat numbers, in search order (spec 014)
    groups: tuple[Group, ...] | None = None  # spec 029: `None` = no window asked
    content: Content | None = None  # spec 042
    not_looked_at: datetime.datetime | None = None  # spec 042, as in `MessagePage`
    not_shown_at: datetime.datetime | None = None  # spec 042, as in `MessagePage`
    higher_limit: bool = False  # spec 042: a higher `limit` would show more
    fixed_since: datetime.datetime | None = None  # the start, when `since_hours` was given


# --- Windows around search results (spec 029, tech spec 2.3) -----------------


def validate_window(messages_before: int | float, messages_after: int | float) -> tuple[int, int]:
    """The two window counts of a search as plain ints (functional 2.1); checked before any
    connection, after the search's own checks."""
    text = errors.ASK_WINDOW_COUNTS
    return (
        _whole_count(messages_before, 0, MAX_WINDOW, text),
        _whole_count(messages_after, 0, MAX_WINDOW, text),
    )


@dataclass(frozen=True, slots=True)
class _Window:
    """One result and the messages around it (hidden names applied), with the next kept
    message past each side, which decides whether two windows touch."""

    result: Shown
    messages: tuple[MessageInfo, ...]
    next_older: int | None
    next_newer: int | None


@dataclass(frozen=True, slots=True)
class Group:
    """Results of one chat and their windows shown as one run (functional 2.2): `messages`
    newest first, no message twice (a result keeps its search form); `found` the result
    numbers; `results` their positions in the search's result order."""

    chat: ChatInfo
    messages: tuple[MessageInfo, ...]
    found: frozenset[int]
    results: tuple[int, ...]


async def _result_window(
    ctx: Context, waiter: FloodWaiter, item: Shown, before: int, after: int
) -> _Window:
    """The window of one result, read from the result's own readable chat. A result deleted
    since the search is shown alone (tech spec 2.3 step 2); so is one of an excluded topic,
    which the search's own topic check makes impossible."""
    chat = item.readable.chat
    found = await _neighbours(
        ctx, waiter, chat.chat_id, item.readable, item.message.id, before, after
    )
    if found.target is None or found.target_excluded:
        return _Window(item, (), None, None)
    by_number = {c.chat_id: c for c in ctx.chats}
    around = hide_excluded_names(ctx.access, by_number, chat.chat_id, (*found.older, *found.newer))
    return _Window(item, around, found.next_older, found.next_newer)


def _join_windows(windows: Sequence[_Window]) -> tuple[Group, ...]:
    """Join windows of one chat that overlap or touch (functional 2.2): they share a message, or
    one's next kept message past a side is a message of the other. Transitive (union-find);
    groups ordered by their first result in `windows` (the search's result order)."""
    parent: dict[int, int] = {i: i for i in range(len(windows))}

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    numbers = [frozenset({w.result.message.id, *(m.id for m in w.messages)}) for w in windows]
    for i, one in enumerate(windows):
        for j in range(i + 1, len(windows)):
            other = windows[j]
            if one.result.readable.chat.chat_id != other.result.readable.chat.chat_id:
                continue
            touch = (
                bool(numbers[i] & numbers[j])
                or one.next_older in numbers[j]
                or one.next_newer in numbers[j]
                or other.next_older in numbers[i]
                or other.next_newer in numbers[i]
            )
            if touch:
                parent[root(j)] = root(i)
    members: dict[int, list[int]] = {}
    for i in range(len(windows)):
        members.setdefault(root(i), []).append(i)
    groups: list[Group] = []
    for positions in sorted(members.values(), key=min):
        by_id: dict[int, MessageInfo] = {}
        for i in positions:
            by_id.update((m.id, m) for m in windows[i].messages)
        for i in positions:  # a result keeps the form the search gave it
            by_id[windows[i].result.message.id] = windows[i].result.message
        groups.append(
            Group(
                windows[positions[0]].result.readable.chat,
                tuple(by_id[n] for n in sorted(by_id, reverse=True)),
                frozenset(windows[i].result.message.id for i in positions),
                tuple(positions),
            )
        )
    return tuple(groups)


async def _label_groups(
    ctx: Context, waiter: FloodWaiter, groups: tuple[Group, ...]
) -> tuple[Group, ...]:
    """Topic labels after joining: one names request per forum chat over all its messages,
    names for the first `MAX_NAMED_FORUMS` forum chats only (as `_labelled_shown`)."""
    forums = list(dict.fromkeys(g.chat.chat_id for g in groups if g.chat.forum))
    named = set(forums[:MAX_NAMED_FORUMS])
    labels: dict[tuple[int, int], MessageInfo] = {}
    for chat_id in forums:
        mine = [g for g in groups if g.chat.chat_id == chat_id]
        done = await label_topics(
            ctx,
            waiter,
            mine[0].chat,
            (m for g in mine for m in g.messages),
            named=chat_id in named,
        )
        labels.update(((chat_id, m.id), m) for m in done)
    return tuple(
        replace(g, messages=tuple(labels.get((g.chat.chat_id, m.id), m) for m in g.messages))
        for g in groups
    )


async def _windows(
    ctx: Context, waiter: FloodWaiter, results: Sequence[Shown], before: int, after: int
) -> tuple[Group, ...]:
    """Windows for every result in order, joined per chat and labelled (tech spec 2.3). Two
    reader requests per result, each its own `waiter.call`; no time budget."""
    windows = [await _result_window(ctx, waiter, item, before, after) for item in results]
    return await _label_groups(ctx, waiter, _join_windows(windows))


SEARCH_CHAT_TYPES: dict[str, frozenset[ChatKind]] = {
    "people": frozenset({ChatKind.PERSON, ChatKind.BOT, ChatKind.SAVED_MESSAGES}),
    "groups": frozenset({ChatKind.GROUP, ChatKind.SUPERGROUP}),
    "channels": frozenset({ChatKind.CHANNEL}),
}


def _has_words(words: str | None) -> bool:
    return words is not None and bool(words.strip())


def validate_search_all(
    words: str | None,
    limit: int,
    chat_type: str | None = None,
    sender: str | int | None = None,
    content: Content | None = None,
) -> int:
    """Check the arguments before any connection; return the limit (above 50 is read as 50).

    Words may be left out only with a sender (spec 014) or a type of content (spec 042); the
    owner as sender without words or type is refused later, when the sender is known.
    """
    if not _has_words(words) and _sender_text(sender) is None and content is None:
        raise InvalidInput(errors.GIVE_A_WORD)
    if limit < 1:
        raise InvalidInput(errors.ASK_FOR_ONE_RESULT)
    if chat_type is not None and chat_type not in SEARCH_CHAT_TYPES:
        raise InvalidInput(errors.BAD_CHAT_TYPE)
    return min(limit, MAX_ALL_SEARCH_LIMIT)


async def search_all_chats(
    words: str | None,
    limit: int,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    clock: Callable[[], float] = time.monotonic,
    since: datetime.datetime | str | None = None,
    before: str | None = None,
    chat_type: str | None = None,
    since_hours: int | None = None,
    sender: str | int | None = None,
    messages_before: int | float = 0,
    messages_after: int | float = 0,
    folder: str | None = None,
    content: str | None = None,
) -> SearchAllResult:
    """Pages of Telegram's global search, reduced to results from readable chats (tech spec 2.4).

    A hit whose chat is not in the dialog pass (left, migrated, unknown) or is excluded is
    dropped here, before anything can format it. The loop reads pages of 100 until it has
    `limit` results, Telegram has no more, 15 s of searching passed (waits not counted) or 30
    pages were read. The first page is always requested. `since` (a datetime, or text read like
    `read_messages`, with `since_hours`), `before` and `chat_type` are sent to Telegram as hints
    and applied locally (`date >= since`, `date < before`, `ChatInfo.kind`), which is the contract.
    A `sender` (a person or bot, resolved before the clock starts) is applied locally too, on
    `MessageInfo.sender_source`: Telegram's global search has no sender field (spec 011).
    With windows (spec 029) at most 10 results, each with the messages around it. With a
    `folder` (spec 029) only results of that folder's chats are kept, in both paths.
    """
    kind = parse_content(content)
    wanted = validate_search_all(words, limit, chat_type, sender, kind)
    if kind is not None and not _has_words(words):
        words = None
    if isinstance(since, datetime.datetime) and since_hours is None:
        since_at: datetime.datetime | None = since
    else:
        since_at = parse_period(
            since_hours, None if isinstance(since, datetime.datetime) else since
        )
    before_at = None if before is None else parse_moment(before)
    window_before, window_after = validate_window(messages_before, messages_after)
    windowed = window_before + window_after > 0
    if windowed:
        wanted = min(wanted, MAX_WINDOW_RESULTS)  # the one limit of both paths
    fixed = None if since_hours is None else since_at
    limited = (
        since_hours is not None
        or since is not None
        or chat_type is not None
        or before is not None
        or folder is not None
    )
    kinds = None if chat_type is None else SEARCH_CHAT_TYPES[chat_type]
    min_date = (
        None
        if since_at is None
        else (since_at - datetime.timedelta(seconds=1)).astimezone(datetime.UTC)
    )
    started_at = datetime.datetime.now().astimezone()
    sender_text = _sender_text(sender)
    async with call_context(
        client_factory, waiter, exclusion_path, cache, read_folders=folder is not None
    ) as ctx:
        sender_number: int | None = None
        found: ChatInfo | None = None
        if sender_text is not None:
            found = await resolve_sender(ctx, waiter, sender_text, allow_owner=True)
            ctx = current(ctx)
            sender_number = found.chat_id
            if not _has_words(words) and kind is None and found.kind is ChatKind.SAVED_MESSAGES:
                # The owner writes in every chat: no words would mean searching all of them.
                raise InvalidInput(errors.GIVE_A_WORD)
        # Spec 029: the folder after every other check; members only when a folder is given
        # (without `read_folders`, `ctx.rules` is empty and every folder would be empty).
        members = None if folder is None else await _folder_member_ids(ctx, waiter, folder)
        if (
            found is not None
            and sender_text is not None
            and not _has_words(words)
            and found.kind is not ChatKind.SAVED_MESSAGES
        ):
            result = await _search_sender_chats(
                ctx,
                waiter,
                found,
                sender_text,
                wanted,
                chat_type,
                since_at,
                before_at,
                since_hours is not None
                or since is not None
                or before is not None
                or folder is not None
                or (kind is not None and chat_type is not None),
                clock,
                members,
                kind,
            )
            higher = wanted < (MAX_WINDOW_RESULTS if windowed else MAX_SEARCH_LIMIT)
            result = replace(result, content=kind, higher_limit=higher, fixed_since=fixed)
            if windowed:
                return replace(
                    result,
                    groups=await _windows(ctx, waiter, result.shown, window_before, window_after),
                )
            return replace(result, shown=await _labelled_shown(ctx, waiter, result.shown))
        if words is None and kind is None:  # unreachable: validation refused it
            raise InvalidInput(errors.GIVE_A_WORD)
        by_type: dict[str, Any] = {} if kind is None else {"content": kind}
        start = clock()
        waited_at_start = waiter.waited
        by_id = {chat.chat_id: chat for chat in ctx.chats}
        gated = ctx.access.gate is not None  # mode A has no gate: unchanged (spec 015)
        shown: list[Shown] = []
        seen: set[tuple[int, int]] = set()
        earliest: datetime.datetime | None = None
        cursor: SearchCursor | None = None
        pages = 0
        more = False
        # Spec 042: the second a part by type starts in, and the oldest hit it has read.
        first_second = None if kind is None or before_at is None else _starting_second(before_at)
        oldest_read: datetime.datetime | None = None
        stopped_inside: datetime.datetime | None = None
        cut = False  # the time or the page limit ended the part
        split: datetime.datetime | None = None
        # Spec 042: one result more shows whether the last second is complete.
        target = wanted + 1
        extra_page = False  # by words: the one page asked after `wanted` results are held

        def full() -> bool:
            """By words, the answer has all it was asked for: what follows only tells whether
            the second of its last result is whole."""
            return kind is None and len(shown) == wanted

        while True:
            if full():
                if extra_page:
                    break
                extra_page = True
            if pages > 0:
                spent = clock() - start - (waiter.waited - waited_at_start)
                # Spec 042: a part that has read nothing older than that second may go on,
                # up to twice the time. Every hit counts here, closed and excluded too.
                inside = first_second is not None and (
                    oldest_read is None or oldest_read >= first_second
                )
                if pages >= MAX_PAGES or spent >= SEARCH_BUDGET * (2 if inside else 1):
                    more = cut = True
                    stopped_inside = first_second if inside else None
                    break
            try:
                page = await waiter.call(
                    functools.partial(
                        ctx.client.search_global_page,
                        words or "",
                        chat_type=chat_type,
                        min_date=min_date,
                        max_date=None if before_at is None else before_at.astimezone(datetime.UTC),
                        cursor=cursor,
                        limit=PAGE_SIZE,
                        **by_type,
                    )
                )
            except SessionEnded as exc:
                raise SignInInvalid("SignInInvalid") from exc
            except ApiKeysRejected:
                raise
            except TgError:
                if not full():
                    raise
                break  # the answer is complete: a long wait or no connection does not lose it
            pages += 1
            fresh = 0
            complete = False  # an older hit was read: the last second has no more results
            for hit in page.hits:
                key = (hit.chat_id, hit.message.id)
                if key in seen:
                    continue
                seen.add(key)
                fresh += 1
                if full() and hit.date < shown[-1].message.date.replace(microsecond=0):
                    complete = True  # any hit counts; nothing of it is kept or named
                    break
                oldest_read = hit.date if oldest_read is None else min(oldest_read, hit.date)
                if before_at is not None and hit.date >= before_at:
                    # Not "checked": Telegram's hint may let newer hits through, and a date at
                    # or after `before` as the continue point would make the next call repeat
                    # results. Skipped before the earliest date is recorded.
                    continue
                chat = by_id.get(hit.chat_id)
                if gated and (
                    chat is None
                    or (ctx.access.is_closed(chat) and not ctx.access.is_excluded(chat))
                ):
                    # Spec 015 (tech spec 2.7 row 4): with the review gate, a hit outside the
                    # pass or from a closed chat is not "checked" either, so the answer equals
                    # one where that chat does not exist. A list problem still raises here.
                    if chat is not None:
                        ctx.access.try_check(chat)
                    continue
                if chat is not None and _of_excluded_topic(ctx.access, chat, hit.message):
                    continue  # spec 018: never counted, never moves the continue date
                if earliest is None or hit.date < earliest:
                    earliest = hit.date
                # Dropped by `since` or by kind: still "checked" (same as excluded hits), so
                # the continue date moves past it and a follow-up never repeats shown results.
                if since_at is not None and hit.date < since_at:
                    continue
                if chat is None or (kinds is not None and chat.kind not in kinds):
                    continue
                if members is not None and chat.chat_id not in members:
                    continue  # spec 029: outside the folder, still "checked"
                if sender_number is not None and not (
                    hit.message.sender_source is not None
                    and hit.message.sender_source.chat_id == sender_number
                ):
                    continue  # another sender, a channel post or an anonymous admin: "checked"
                readable = ctx.access.try_check(chat)
                if readable is None:
                    continue
                link = message_link(chat, hit.message.id)
                message = replace(hit.message, link=link)
                (message,) = hide_excluded_names(ctx.access, by_id, chat.chat_id, [message])
                shown.append(Shown(readable, message))
                if len(shown) == target:
                    break
            if len(shown) == target:
                more = True
                break
            if complete:
                break
            older = since_at is not None and all(h.date < since_at for h in page.hits)
            no_more = (
                page.exhausted
                or not page.hits
                or page.next_cursor is None
                or page.next_cursor == cursor
                or fresh == 0
                or older
            )
            if no_more:
                break
            cursor = page.next_cursor
        if stopped_inside is not None:  # spec 042: the next part leaves that second
            earliest = stopped_inside
        elif kind is not None or len(shown) > wanted:  # by words only the limit's cut
            shown, more, earliest, split = _end_of_part(shown, wanted, more, earliest, before_at)
        elif full():  # never the date of a hit that was read and dropped
            more, earliest = True, shown[-1].message.date
        groups: tuple[Group, ...] | None = None
        if windowed:
            labelled = tuple(shown)
            groups = await _windows(ctx, waiter, labelled, window_before, window_after)
        else:
            labelled = await _labelled_shown(ctx, waiter, tuple(shown))
    # Nothing checked (budget or page cap with only skipped hits): `before`, else the start.
    resume = earliest
    if resume is None and cut and kind is not None and oldest_read is not None:
        # Spec 042: only hits of closed chats or excluded topics were read. Their date (and
        # nothing else of them) moves the search on.
        resume = _after_second(oldest_read.replace(microsecond=0), before_at)
    continue_before = resume or before_at or started_at
    return SearchAllResult(
        labelled,
        words,
        more,
        earliest,
        continue_before,
        limited,
        sender_text is not None,
        groups=groups,
        content=kind,
        not_looked_at=stopped_inside,
        not_shown_at=split,
        higher_limit=wanted < (MAX_WINDOW_RESULTS if windowed else MAX_SEARCH_LIMIT),
        fixed_since=fixed,
    )


def _end_of_part(
    shown: list[Shown],
    wanted: int,
    more: bool,
    earliest: datetime.datetime | None,
    before_at: datetime.datetime | None,
) -> tuple[list[Shown], bool, datetime.datetime | None, datetime.datetime | None]:
    """The end of a part of the all-chats search (spec 042; by words only when the limit ended
    it): the results, whether more
    may exist, the moment the next part starts before, and the second the limit cut in two.
    Only that last case ends a part inside a second."""

    def date(item: Shown) -> datetime.datetime:
        return item.message.date

    if len(shown) > wanted:
        extra = shown[wanted]
        shown = _before_second(shown[:wanted], extra.message.date, date)
        edge = extra.message.date.replace(microsecond=0)
        split = shown[-1].message.date.replace(microsecond=0) == edge
        return shown, True, shown[-1].message.date, edge if split else None
    if not more or earliest is None:
        return shown, more, earliest, None
    second = earliest.replace(microsecond=0)
    moment = _after_second(second, before_at)
    if moment == second:  # the part started in this second and has read all of it
        return shown, True, second, None
    kept = [item for item in shown if item.message.date.replace(microsecond=0) != second]
    return kept, True, moment, None


def _after_second(
    second: datetime.datetime, before_at: datetime.datetime | None
) -> datetime.datetime:
    """The `before` of a next part that starts with the whole of `second`. When this part
    already started there, `second` itself, so that the search moves on."""
    following = second + datetime.timedelta(seconds=1)
    return second if before_at is not None and following >= before_at else following


async def _folder_member_ids(ctx: Context, waiter: FloodWaiter, folder: str) -> frozenset[int]:
    """The numbers of the chats Claude may see in `folder` (spec 029, the rule of spec 024),
    from the context as it is now (a sender step may have refreshed it). Raises the folder
    texts of `_pick_folder`. The mute defaults are read only when the folder leaves out muted
    chats."""
    ctx = current(ctx)
    rule = _pick_folder(ctx, folder)
    defaults = await waiter.call(ctx.client.notify_defaults) if rule.exclude_muted else None
    pool = ctx.access.filter(ctx.chats)
    return frozenset(chat.chat_id for chat in _folder_members(rule, pool, defaults))


def _of_excluded_topic(access: Access, chat: ChatInfo, message: MessageInfo) -> bool:
    """True for a message of an excluded topic of a checked topic group (spec 018)."""
    if not access.excluded_topics(chat):
        return False
    readable = access.try_check(chat)
    return readable is not None and not readable.allows(message)


async def _shared_chats(
    ctx: Context,
    waiter: FloodWaiter,
    sender: ChatInfo,
    chat_type: str | None,
    members: frozenset[int] | None = None,
) -> list[ChatInfo]:
    """The chats to search for a sender with no words, in search order (tech spec 2.3): the
    one-to-one chat, then the shared groups with the newest message first. Excluded chats, chats
    outside the dialog pass and channels never enter the list; with `members` (a folder, spec
    029) neither do chats outside it.
    """
    by_id = {chat.chat_id: chat for chat in ctx.chats}
    chats: list[ChatInfo] = []
    one_to_one = by_id.get(sender.chat_id)
    if (
        chat_type in (None, "people")
        and one_to_one is not None
        and (members is None or one_to_one.chat_id in members)
        and ctx.access.try_check(one_to_one) is not None
    ):
        chats.append(one_to_one)
    if chat_type not in (None, "groups"):
        return chats
    return chats + await shared_groups(ctx, waiter, sender.chat_id, members)


async def shared_groups(
    ctx: Context, waiter: FloodWaiter, user: int, members: frozenset[int] | None = None
) -> list[ChatInfo]:
    """The groups shared with `user` that may be read, the newest message first (specs 014 and
    071). Only groups of the dialog pass; excluded, closed and unchecked groups never enter the
    list, and at most `MAX_COMMON_PAGES` pages are asked for.
    """
    by_id = {chat.chat_id: chat for chat in ctx.chats}
    groups: dict[int, ChatInfo] = {}
    max_id = 0
    for _ in range(MAX_COMMON_PAGES):
        page = await waiter.call(
            functools.partial(
                ctx.client.common_chats_page, user, max_id=max_id, limit=COMMON_PAGE_SIZE
            )
        )
        before = len(groups)
        for number in page.chat_ids:
            chat = by_id.get(number)
            if (
                chat is not None
                and number not in groups
                and chat.kind in SEARCH_CHAT_TYPES["groups"]
                and (members is None or number in members)
                and ctx.access.try_check(chat) is not None
            ):
                groups[number] = chat
        if page.next_max_id is None or (len(groups) == before and not page.chat_ids):
            break
        max_id = page.next_max_id
    epoch = datetime.datetime.min.replace(tzinfo=datetime.UTC)

    def newest_first(chat: ChatInfo) -> tuple[bool, float, int]:
        last = chat.unread.last_date if chat.unread is not None else None
        return (last is None, -(last or epoch).timestamp(), chat.chat_id)

    return sorted(groups.values(), key=newest_first)


def _end_before_shared_second(
    shown: tuple[Shown, ...],
    edge: datetime.datetime,
    left_out: list[datetime.datetime],
    unfinished_oldest: list[datetime.datetime],
) -> tuple[tuple[Shown, ...], datetime.datetime]:
    """Keep messages of the edge second from being lost between two parts.

    `before` is exclusive to the second, so a message not shown here (left out by the asked
    number, or not yet given by a chat with more) in the second of the oldest shown message
    would fall between the parts. Then the part ends before that second and the next part starts
    with it. A part all in one second stays as it is (more messages in one second than asked).
    """
    second = edge.replace(microsecond=0)

    def same(date: datetime.datetime) -> bool:
        return date.replace(microsecond=0) == second

    if not any(same(date) for date in [*left_out, *unfinished_oldest]):
        return shown, edge
    kept = tuple(item for item in shown if not same(item.message.date))
    if not kept:
        return shown, edge
    return kept, second + datetime.timedelta(seconds=1)


async def _search_sender_chats(
    ctx: Context,
    waiter: FloodWaiter,
    sender: ChatInfo,
    sender_text: str,
    wanted: int,
    chat_type: str | None,
    since_at: datetime.datetime | None,
    before_at: datetime.datetime | None,
    limited: bool,
    clock: Callable[[], float],
    members: frozenset[int] | None = None,
    content: Content | None = None,
) -> SearchAllResult:
    """A sender with no words: search each shared chat for the sender, merge, keep the newest
    `wanted` (tech spec 2.4). Sequential; the 15 seconds start before the shared list.
    `members`: only chats of a folder (spec 029), dropped before the 30-group cap.
    """
    began = clock()
    waited_at_start = waiter.waited

    def should_stop() -> bool:
        return clock() - began - (waiter.waited - waited_at_start) >= SEARCH_BUDGET

    def firm_stop() -> bool:  # spec 042
        return clock() - began - (waiter.waited - waited_at_start) >= 2 * SEARCH_BUDGET

    not_looked_at: datetime.datetime | None = None
    split_seconds: set[datetime.datetime] = set()  # seconds a chat's limit cut in two
    pool: list[tuple[Shown, int]] = []
    unfinished_oldest: list[datetime.datetime] = []  # oldest given date of a chat with more
    not_searched: list[int] = []
    try:
        chats = await _shared_chats(ctx, waiter, sender, chat_type, members)
        groups_taken = 0
        stopped = False  # time ran out or a long wait: every later chat is not reached
        for rank, chat in enumerate(chats):
            is_group = chat.kind in SEARCH_CHAT_TYPES["groups"]
            if stopped or (is_group and groups_taken >= MAX_SHARED_GROUPS):
                not_searched.append(chat.chat_id)
                continue
            if rank > 0 and should_stop():
                stopped = True
                not_searched.append(chat.chat_id)
                continue
            if is_group:
                groups_taken += 1
            readable = ctx.access.check(chat)
            try:
                if content is not None:  # spec 042: the same chats, asked for one type
                    query = SearchQuery(None, since_at, before_at, sender_text, content)
                    page = await _search_content(
                        ctx,
                        waiter,
                        readable,
                        content,
                        query,
                        sender.chat_id,
                        None,
                        wanted,
                        should_stop,
                        firm_stop,
                        whole_seconds=False,
                    )
                else:
                    page = await waiter.call(
                        functools.partial(
                            ctx.client.search_messages,
                            readable,
                            words=None,
                            limit=wanted,
                            sender=sender.chat_id,
                            since=since_at,
                            before=before_at,
                            should_stop=should_stop,
                            scan_limit=MAX_SCANNED,
                        )
                    )
            except LongWait:
                # Asking again right after a long wait only gives more waits.
                stopped = True
                not_searched.append(chat.chat_id)
                continue
            except TgError as exc:
                if type(exc) is not TgError or exc.error_name == "SenderNotFound":
                    raise  # a refused type of content too: no chat would answer it
                not_searched.append(chat.chat_id)  # one broken group must not hide the rest
                continue
            page = _hidden_page(ctx, chat.chat_id, page)
            pool.extend((Shown(readable, message), rank) for message in page.messages)
            if page.more and page.messages:
                unfinished_oldest.append(page.messages[-1].date)
            not_looked_at = page.not_looked_at or not_looked_at
            if page.not_shown_at is not None:
                split_seconds.add(page.not_shown_at)
            if page.scanned_until is not None:  # budget or the 3,000-message limit
                not_searched.append(chat.chat_id)
    except SessionEnded as exc:
        raise SignInInvalid("SignInInvalid") from exc
    except TgError as exc:
        if type(exc) is TgError and exc.error_name == "SenderNotFound":
            raise SenderNotFound(sender_text) from exc
        raise
    # Newest first; ties by search order, then by message number (only to be deterministic).
    pool.sort(key=lambda item: (item[0].message.date, -item[1], item[0].message.id), reverse=True)
    shown = tuple(item for item, _ in pool[:wanted])
    more = len(pool) >= wanted
    continue_before = shown[-1].message.date if shown else None
    not_shown_at: datetime.datetime | None = None
    if more and continue_before is not None:
        edge = continue_before.replace(microsecond=0)
        left_out = [item.message.date for item, _ in pool[wanted:]]
        shown, continue_before = _end_before_shared_second(
            shown, continue_before, left_out, unfinished_oldest
        )
        # Spec 042: the part is all in one second, and more of that second was left out.
        if (
            content is not None
            and continue_before.replace(microsecond=0) == edge
            and (edge in split_seconds or any(d.replace(microsecond=0) == edge for d in left_out))
        ):
            not_shown_at = edge
    return SearchAllResult(
        shown,
        None,
        more,
        None,
        continue_before,
        limited,
        has_sender=True,
        not_searched=tuple(not_searched),
        not_looked_at=not_looked_at if more else None,
        not_shown_at=not_shown_at,
    )


@dataclass(frozen=True)
class UnreadQuery:
    """The checked arguments of `unread_chats`. `kinds` and `start` are `None` without a limit."""

    limit: int
    kinds: frozenset[ChatKind] | None
    start: datetime.datetime | None
    include_muted: bool = False
    chat: str | int | None = None  # spec 033: the other inputs do not apply then


@dataclass(frozen=True)
class UnreadResult:
    """`chats`: at most `limit`. `more`: eligible chats beyond them. `limited`: a type or a
    period was given (changes the nothing-unread text). `defaults`: Telegram's mute defaults
    by type of chat, used to show `muted`. `muted_left_out`: muted chats that fit every rule but
    were left out (always 0 with `include_muted`).
    """

    chats: tuple[ChatInfo, ...]
    more: int
    limited: bool
    defaults: NotifyDefaults = NotifyDefaults(False, False, False)  # noqa: RUF009 - frozen value
    muted_left_out: int = 0
    # Spec 018: chats with an excluded topic; their line gets `errors.TOPIC_COUNT_NOTE`.
    topic_notes: frozenset[int] = frozenset()
    # Spec 039: by chat number, the topic counters of the listed forum groups.
    forums: Mapping[int, ForumUnread] = field(default_factory=dict)


@dataclass(frozen=True)
class UnreadChatResult:
    """`unread_chats(chat=…)` (spec 033): the matched chats, `more` beyond 20, `defaults`
    for the muted word and `topic_notes` for the excluded-topic note."""

    chats: tuple[ChatInfo, ...]
    more: int
    defaults: NotifyDefaults
    topic_notes: frozenset[int] = frozenset()
    forums: Mapping[int, ForumUnread] = field(default_factory=dict)  # spec 039


def validate_unread(
    limit: int,
    chat_type: str | None,
    since_hours: int | None,
    since: str | None,
    now: datetime.datetime | None = None,
    *,
    include_muted: bool = False,
    chat: str | int | None = None,
) -> UnreadQuery:
    """Check the arguments before any connection, in the order of functional spec 2.4.

    With `chat` (spec 033) the overview inputs do not apply — functional 2.3 says they are
    ignored, not refused — so their checks are skipped and only `chat` is kept.
    """
    if chat is not None:
        return UnreadQuery(min(limit, MAX_UNREAD_LIMIT), None, None, include_muted, chat)
    if limit < 1:
        raise InvalidInput(errors.ASK_FOR_ONE_CHAT)
    if chat_type is not None and chat_type not in SEARCH_CHAT_TYPES:
        raise InvalidInput(errors.BAD_CHAT_TYPE)
    if since_hours is not None and since is not None:
        raise InvalidInput(errors.BOTH_PERIOD_ARGUMENTS)
    if since_hours is not None and not 1 <= since_hours <= MAX_HOURS:
        raise InvalidInput(errors.BAD_HOURS)
    start = parse_period(since_hours, since, now)  # an unreadable `since` fails here
    kinds = None if chat_type is None else SEARCH_CHAT_TYPES[chat_type]
    return UnreadQuery(min(limit, MAX_UNREAD_LIMIT), kinds, start, include_muted, chat)


def is_muted(chat: ChatInfo, defaults: NotifyDefaults) -> bool:
    """The chat's own setting wins when it is set (also False over a silent default); when it
    is unset, the default of the chat's type decides (tech spec 2.4).
    """
    if chat.unread is None:
        return False
    if chat.unread.mute is not None:
        return chat.unread.mute
    match chat.kind:
        case ChatKind.PERSON | ChatKind.BOT | ChatKind.SAVED_MESSAGES:
            return defaults.users
        case ChatKind.GROUP | ChatKind.SUPERGROUP:
            return defaults.groups
        case ChatKind.CHANNEL:
            return defaults.channels


def _is_unread(chat: ChatInfo, query: UnreadQuery) -> bool:
    state = chat.unread
    if state is None or not (state.count >= 1 or state.marked_unread):
        return False
    if query.kinds is not None and chat.kind not in query.kinds:
        return False
    return query.start is None or (state.last_date is not None and state.last_date >= query.start)


def _overview_part(kind: ChatKind) -> int:
    """0 person and Saved Messages, 1 bot, 2 group, supergroup and channel (spec 009)."""
    match kind:
        case ChatKind.PERSON | ChatKind.SAVED_MESSAGES:
            return 0
        case ChatKind.BOT:
            return 1
        case _:
            return 2


def _overview_order(chat: ChatInfo) -> tuple[int, bool, float, int]:
    state = chat.unread
    last = None if state is None else state.last_date
    # Person and Saved Messages first, then bots, then the rest; inside each part no date
    # last, then newest first; ties by chat number.
    return (
        _overview_part(chat.kind),
        last is None,
        0.0 if last is None else -last.timestamp(),
        chat.chat_id,
    )


async def _named_unread(ctx: Context, waiter: FloodWaiter, chat: str | int) -> UnreadChatResult:
    """The unread state of the chats `chat` names (spec 033).

    Matching runs inside the access filter only, so an excluded or closed chat gives the
    same no-match as an unknown text — the answer never shows that it exists. There is no
    word fallback here: the answer names only the chats Claude asked about.
    """
    defaults = await waiter.call(ctx.client.notify_defaults)
    pool = ctx.access.filter(ctx.chats)
    text = str(chat).strip()
    needle = display_name(text).casefold()
    forms = folds(text) if needle else frozenset()
    matched: list[tuple[ChatInfo, bool]] = []
    if re.fullmatch(r"-?[0-9]{1,19}", text):  # longer: no chat number, and `int` may fail
        number = int(text)
        found = next((c for c in pool if c.chat_id == number), None)
        if found is not None:
            matched.append((found, True))
        elif needle:  # the digits are also a name: a chat named "777777" is still found
            matched = [(c, _exact(c, forms)) for c in pool if _matches(c, needle, forms)]
    elif text.startswith("@"):
        handle = text[1:].casefold()
        matched = [
            (c, True) for c in pool if c.username is not None and c.username.casefold() == handle
        ]
    elif needle:
        matched = [(c, _exact(c, forms)) for c in pool if _matches(c, needle, forms)]
    # Exact matches first; the overview order inside each group (spec 033).
    matched.sort(key=lambda item: (not item[1], _overview_order(item[0])))
    chats = [chat for chat, _exact_flag in matched]
    shown = chats[:MAX_FIND_RESULTS]
    topic_notes = frozenset(c.chat_id for c in shown if ctx.access.excluded_topics(c))
    return UnreadChatResult(
        tuple(shown), max(0, len(chats) - MAX_FIND_RESULTS), defaults, topic_notes
    )


async def unread_chats(
    limit: int,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    chat_type: str | None = None,
    since_hours: int | None = None,
    since: str | None = None,
    now: datetime.datetime | None = None,
    include_muted: bool = False,
    folder: str | None = None,
    chat: str | int | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> UnreadResult | UnreadChatResult:
    """The owner's chats with unread messages, newest last message first (tech spec 2.5).

    Excluded chats are removed first, by number and folder, so they are neither listed nor
    counted in `more`. Nothing here sends a message request; a listed forum group gets the
    topic list request of spec 039.
    With a `folder` (spec 029) only that folder's chats (the rule of spec 024, its own settings
    included) are listed and counted, before the muted split. With `chat` (spec 033) the
    answer is the unread state of the named chats only; the other inputs do not apply.
    """
    query = validate_unread(
        limit, chat_type, since_hours, since, now, include_muted=include_muted, chat=chat
    )
    async with call_context(
        client_factory,
        waiter,
        exclusion_path,
        cache,
        read_folders=folder is not None and chat is None,
    ) as ctx:
        if chat is not None:
            named = await _named_unread(ctx, waiter, chat)
            return replace(named, forums=await forum_unread(ctx, waiter, named.chats, clock=clock))
        # The folder after the list checks; without `read_folders`, `ctx.rules` is empty, so
        # the members are computed only when a folder is given (spec 029).
        rule = None if folder is None else _pick_folder(ctx, folder)
        # After the checks of functional spec 2.4, so their texts win over a defaults error.
        # A failure here fails the call: there is no fallback to "not muted".
        defaults = await waiter.call(ctx.client.notify_defaults)
        pool = ctx.access.filter(ctx.chats)
        topic_notes = frozenset(c.chat_id for c in pool if ctx.access.excluded_topics(c))
        members = (
            None
            if rule is None
            else frozenset(c.chat_id for c in _folder_members(rule, pool, defaults))
        )
        eligible = [
            chat
            for chat in pool
            if _is_unread(chat, query) and (members is None or chat.chat_id in members)
        ]
        muted_left_out = 0
        if not query.include_muted:
            # Split after the access filter, so an excluded muted chat is in no number.
            shown = [chat for chat in eligible if not is_muted(chat, defaults)]
            muted_left_out = len(eligible) - len(shown)
            eligible = shown
        eligible.sort(key=_overview_order)
        chats = tuple(eligible[: query.limit])
        # Spec 039, still inside the connection: only the chats of the answer are asked.
        forums = await forum_unread(ctx, waiter, chats, clock=clock)
    limited = (
        chat_type is not None or since_hours is not None or since is not None or folder is not None
    )
    return UnreadResult(
        chats, len(eligible) - len(chats), limited, defaults, muted_left_out, topic_notes, forums
    )


@dataclass(frozen=True)
class UnansweredQuery:
    """The checked arguments of `unanswered_chats`. `start` and `min_wait` are `None` unless given;
    `limited`: any of the three limits was given."""

    limit: int
    start: datetime.datetime | None = None
    min_wait: datetime.timedelta | None = None
    limited: bool = False


@dataclass(frozen=True)
class UnansweredResult:
    """`chats`: at most `limit`. `more`: eligible chats beyond them. `limited`: a period or a
    waiting limit was given (changes the no-match text). `defaults`: Telegram's mute defaults
    by type of chat. `now`: the one moment the waiting times are counted from.
    """

    chats: tuple[ChatInfo, ...]
    more: int
    limited: bool
    defaults: NotifyDefaults
    now: datetime.datetime


def validate_unanswered(
    limit: int,
    since_hours: int | None = None,
    since: str | None = None,
    min_waiting_hours: int | None = None,
    now: datetime.datetime | None = None,
) -> UnansweredQuery:
    """Check the arguments before any connection (tech spec 2.3): `limit`, both period inputs,
    `since_hours` range, `min_waiting_hours` range, then `since` parsed."""
    if limit < 1:
        raise InvalidInput(errors.ASK_FOR_ONE_CHAT)
    if since_hours is not None and since is not None:
        raise InvalidInput(errors.BOTH_PERIOD_ARGUMENTS)
    if since_hours is not None and not 1 <= since_hours <= MAX_HOURS:
        raise InvalidInput(errors.BAD_HOURS)
    if min_waiting_hours is not None and not 1 <= min_waiting_hours <= MAX_HOURS:
        raise InvalidInput(errors.BAD_HOURS)
    start = parse_period(since_hours, since, now)  # an unreadable `since` fails here
    min_wait = None if min_waiting_hours is None else datetime.timedelta(hours=min_waiting_hours)
    limited = since_hours is not None or since is not None or min_waiting_hours is not None
    return UnansweredQuery(min(limit, MAX_UNREAD_LIMIT), start, min_wait, limited)


def _is_answered_incoming_call(call: CallInfo | None) -> bool:
    """The owner and the person talked: nobody waits (spec 025, functional 2.2)."""
    return call is not None and not call.outgoing and call.result == CallResult.ANSWERED


def _is_unanswered(chat: ChatInfo) -> bool:
    """A person whose last message is theirs (tech spec 2.3, step 3)."""
    state = chat.unread
    return (
        chat.kind == ChatKind.PERSON
        and not chat.deleted
        and chat.chat_id != TELEGRAM_SERVICE_USER
        and state is not None
        and state.last_out is False
        and not state.last_signup
        and not _is_answered_incoming_call(state.last_call)
        and state.last_date is not None
    )


def _within_limits(chat: ChatInfo, query: UnansweredQuery, now: datetime.datetime) -> bool:
    """The period and the waiting limit, both on `last_date` (tech spec 2.3, step 4)."""
    last = None if chat.unread is None else chat.unread.last_date
    if last is None:  # `_is_unanswered` already needs a date
        return False
    if query.start is not None and last < query.start:
        return False
    return query.min_wait is None or now - last >= query.min_wait


def _unanswered_order(chat: ChatInfo) -> tuple[float, int]:
    last = None if chat.unread is None else chat.unread.last_date
    return (0.0 if last is None else -last.timestamp(), chat.chat_id)  # last is set here


async def unanswered_chats(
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
) -> UnansweredResult:
    """One-to-one chats whose last message is not the owner's, newest first (spec 019).

    Excluded and closed chats are removed first, so they are neither listed nor counted in
    `more`. Nothing here creates a `Readable` or sends a message request.
    """
    now = now or datetime.datetime.now(datetime.UTC)
    query = validate_unanswered(limit, since_hours, since, min_waiting_hours, now)
    async with call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        defaults = await waiter.call(ctx.client.notify_defaults)
        pool = ctx.access.filter(ctx.chats)
    eligible = sorted(
        (chat for chat in pool if _is_unanswered(chat) and _within_limits(chat, query, now)),
        key=_unanswered_order,
    )
    chats = tuple(eligible[: query.limit])
    return UnansweredResult(chats, len(eligible) - len(chats), query.limited, defaults, now)


MAX_SENT_LIMIT = 50


@dataclass(frozen=True)
class SentQuery:
    """The checked arguments of `sent_chats` (spec 022, tech spec 2.3). `start`: the period
    start (aware) or `None`. `limited`: `since_hours`, `since` or `not_read_only` was given
    (changes the no-match text)."""

    limit: int
    start: datetime.datetime | None = None
    not_read_only: bool = False
    limited: bool = False


class ReadState(StrEnum):
    """Whether the other person has read the owner's last message (functional 2.2)."""

    NOT_READ = "not read yet"
    READ = "read"
    READ_NO_TIME = "read, time not available"


@dataclass(frozen=True)
class SentLine:
    """One listed chat; `read_at` (aware UTC) only for `READ`."""

    chat: ChatInfo
    state: ReadState
    read_at: datetime.datetime | None = None


@dataclass(frozen=True)
class SentResult:
    """`lines`: at most `limit`. `more`: sent chats beyond them, counted before any read time
    request. `limited`: see `SentQuery`. `defaults`: Telegram's mute defaults. `now`: the one
    moment of the call."""

    lines: tuple[SentLine, ...]
    more: int
    limited: bool
    defaults: NotifyDefaults
    now: datetime.datetime


def validate_sent(
    limit: int,
    since_hours: int | None = None,
    since: str | None = None,
    not_read_only: bool = False,
    now: datetime.datetime | None = None,
) -> SentQuery:
    """Check the arguments before any connection (tech spec 2.3): `limit`, both period inputs,
    `since_hours` range, then `since` parsed."""
    if not 1 <= limit <= MAX_SENT_LIMIT:
        raise InvalidInput(errors.ASK_SENT_CHATS)
    if since_hours is not None and since is not None:
        raise InvalidInput(errors.BOTH_PERIOD_ARGUMENTS)
    if since_hours is not None and not 1 <= since_hours <= MAX_HOURS:
        raise InvalidInput(errors.BAD_HOURS)
    start = parse_period(since_hours, since, now)  # an unreadable `since` fails here
    limited = since_hours is not None or since is not None or not_read_only
    return SentQuery(limit, start, not_read_only, limited)


def _is_sent(chat: ChatInfo) -> bool:
    """A person whose last message is the owner's, with a read marker (tech spec 2.3, step 3)."""
    state = chat.unread
    return (
        chat.kind == ChatKind.PERSON
        and not chat.deleted
        and state is not None
        and state.last_out is True
        and not state.last_service
        and state.last_date is not None
        and state.last_id is not None
        and state.outbox_read_max is not None
    )


def _is_read(chat: ChatInfo) -> bool:
    """Read is `last_id <= outbox_read_max` (tech spec 2.3, step 4); both set for sent chats."""
    state = chat.unread
    if state is None or state.last_id is None or state.outbox_read_max is None:
        return False
    return state.last_id <= state.outbox_read_max


def _within_sent_limits(chat: ChatInfo, query: SentQuery) -> bool:
    """The period (`last_date >= start`) and "not read only", before the cut (tech spec 2.3,
    step 4); `_is_sent` already needs a date."""
    last = None if chat.unread is None else chat.unread.last_date
    if query.start is not None and (last is None or last < query.start):
        return False
    return not (query.not_read_only and _is_read(chat))


async def sent_chats(
    limit: int,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    now: datetime.datetime | None = None,
    *,
    since_hours: int | None = None,
    since: str | None = None,
    not_read_only: bool = False,
) -> SentResult:
    """One-to-one chats whose last message is the owner's, newest first, with the read state
    (spec 022). Excluded and closed chats are removed first, so they are neither listed nor
    counted in `more`. No `Readable` is made and no message request is sent.
    """
    now = now or datetime.datetime.now(datetime.UTC)
    query = validate_sent(limit, since_hours, since, not_read_only, now)
    async with call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        defaults = await waiter.call(ctx.client.notify_defaults)
        pool = ctx.access.filter(ctx.chats)
        eligible = sorted(
            (chat for chat in pool if _is_sent(chat) and _within_sent_limits(chat, query)),
            key=_unanswered_order,
        )
        chosen = eligible[: query.limit]
        more = len(eligible) - len(chosen)  # before any read time request
        lines = await _with_read_times(ctx.client, waiter, chosen, now)
    return SentResult(lines, more, query.limited, defaults, now)


READ_TIME_WINDOW = datetime.timedelta(days=7)  # Telegram keeps the read time this long


async def _with_read_times(
    client: TelegramPort,
    waiter: FloodWaiter,
    chosen: list[ChatInfo],
    now: datetime.datetime,
) -> tuple[SentLine, ...]:
    """The read state of each chosen chat, asking Telegram one chat after the other (tech
    spec 2.3, step 6). No request for a not-read chat, a message older than
    `READ_TIME_WINDOW`, or any chat after the owner's own setting blocked one.
    """
    lines: list[SentLine] = []
    owner_blocked = False
    for chat in chosen:
        state = chat.unread
        if not _is_read(chat) or state is None or state.last_id is None:
            lines.append(SentLine(chat, ReadState.NOT_READ))
            continue
        too_old = state.last_date is None or now - state.last_date > READ_TIME_WINDOW
        if owner_blocked or too_old:
            lines.append(SentLine(chat, ReadState.READ_NO_TIME))
            continue
        try:
            answer = await waiter.call(
                functools.partial(client.outbox_read_date, chat.chat_id, state.last_id)
            )
        except TgError as exc:
            if type(exc) is not TgError:
                raise
            _log.warning("read time request failed: %s", exc.error_name)
            lines.append(SentLine(chat, ReadState.READ_NO_TIME))
            continue
        owner_blocked = owner_blocked or answer.owner_blocked
        if answer.date is None:
            lines.append(SentLine(chat, ReadState.READ_NO_TIME))
        else:
            lines.append(SentLine(chat, ReadState.READ, answer.date))
    return tuple(lines)


# --- The list of topics (spec 018, tech spec 2.6, 2.7) ------------------------

MAX_TOPICS_LIMIT = 100  # topics one answer shows
MAX_TOPIC_PAGES = 10  # pages of 100 topics one call reads (1,000 topics)


@dataclass(frozen=True)
class TopicsResult:
    """`topics`: at most `limit`, newest last message first. `more`: live topics not shown.
    Spec 037: `unread_only` (only topics with unread messages or mentions, or unknown counts);
    `capped`: the group has more topics than one call checks; `not_joined`: `unread_only` in a
    group the owner is not in, so nothing was asked."""

    topics: tuple[TopicInfo, ...]
    more: int
    unread_only: bool = False
    capped: bool = False
    not_joined: bool = False
    # Spec 060, only with `draft_text`: topic number -> when it was typed and the draft.
    drafts: dict[int, tuple[datetime.datetime | None, MessageInfo]] = field(
        default_factory=dict, repr=False
    )


def validate_topics_limit(limit: int | float) -> int:
    """The `list_topics` limit, checked before any connection: below 1 refused, above 100 read
    as 100; a `bool` or a number that is not whole is refused like spec 017's counts."""
    text = errors.ASK_FOR_ONE_TOPIC
    if isinstance(limit, bool):
        raise InvalidInput(text)
    if isinstance(limit, float):
        if not math.isfinite(limit) or not limit.is_integer():
            raise InvalidInput(text)
        limit = int(limit)
    if limit < 1:
        raise InvalidInput(text)
    return min(limit, MAX_TOPICS_LIMIT)


def _topics_order(topic: TopicInfo) -> tuple[bool, float, int]:
    last = topic.last_date
    return (last is None, 0.0 if last is None else -last.timestamp(), topic.number)


def _open_topics(readable: Readable, topics: list[TopicInfo]) -> list[TopicInfo]:
    """The topics the answer may show: excluded topics are dropped."""
    return [topic for topic in topics if topic.number not in readable.skip_topics]


async def list_topics(
    chat: str | int,
    limit: int | float,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    note: ChatNote | None = None,
    unread_only: bool = False,
    draft_text: bool = False,
) -> TopicsResult:
    """The live topics of one forum group that is not excluded, newest last message first."""
    count = validate_topics_limit(limit)
    async with call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        target = await resolve_chat(ctx, waiter, chat)
        if note is not None:
            note.chat = target.chat_id
        ctx = current(ctx)
        readable = ctx.access.check(target)
        if not readable.chat.forum:
            raise NoTopics("NoTopics")
        if unread_only and not readable.chat.joined:
            return TopicsResult((), 0, unread_only=True, not_joined=True)
        found: list[TopicInfo] = []
        cursor: TopicsCursor | None = None
        for _ in range(MAX_TOPIC_PAGES):
            page = await _reader_call(
                chat,
                waiter,
                functools.partial(ctx.client.forum_topics, readable.chat.chat_id, cursor=cursor),
            )
            found.extend(page.topics)
            cursor = page.next
            if cursor is None:
                break
    if not readable.chat.joined:  # no counts of the owner's in a group they are not in
        found = [replace(topic, unread=0, mentions=0) for topic in found]
    topics = sorted(_open_topics(readable, found), key=_topics_order)
    if unread_only:  # after the excluded topics, so they are in no number
        topics = [t for t in topics if t.unread is None or t.unread > 0 or t.mentions]
    shown = tuple(topics[:count])
    # A full last page still gives a cursor, so only the total says that topics were not checked.
    capped = cursor is not None and page.total > MAX_TOPIC_PAGES * 100
    drafts = {}
    if draft_text:  # the excluded topics are gone, so their drafts are never read
        by_number = {c.chat_id: c for c in ctx.chats}
        chat_id = readable.chat.chat_id
        for topic in shown:
            if (draft := topic.draft) is not None:
                message = draft_message(ctx.access, by_number, chat_id, draft)
                drafts[topic.number] = (draft.date, message)
    return TopicsResult(
        shown, len(topics) - len(shown), unread_only=unread_only, capped=capped, drafts=drafts
    )


# --- One topic of a forum group (spec 018, tech spec 2.6 "Topic input") --------

_TOPIC_DIGITS = re.compile(r"[0-9]+")  # ASCII digits only: `str.isdigit` accepts "²"


def _refuse_excluded_topics(readable: Readable, numbers: Iterable[int]) -> None:
    """Raises `TopicExcluded` when one of `numbers` is an excluded topic of the chat (a number
    input, or every topic a name input matches)."""
    if any(number in readable.skip_topics for number in numbers):
        raise TopicExcluded("TopicExcluded")


async def resolve_topic(
    ctx: Context, waiter: FloodWaiter, readable: Readable, topic: str | int
) -> int:
    """The topic number of a `topic` input, after `check` (functional 2.3 refusal order).

    Raises `NoTopics` (not a forum group), `NoSuchTopic` (a number that is not a live topic;
    out of range without a request), `NoTopicName` (no live topic has the name; also a
    `bool`, which the SDK passes as a number) or `TopicNameNotUnique`.
    """
    chat = readable.chat
    if not chat.forum:
        raise NoTopics("NoTopics")
    if isinstance(topic, bool):
        raise NoTopicName("NoTopicName")  # refused like a name that matches no topic
    number: int | None = topic if isinstance(topic, int) else None
    text = str(topic).strip()
    if number is None and _TOPIC_DIGITS.fullmatch(text):
        if len(text) > 19:  # no topic number, and `int` cannot read thousands of digits
            raise NoSuchTopic("NoSuchTopic")
        number = int(text)
    if number is not None:
        _refuse_excluded_topics(readable, (number,))
        if not 1 <= number <= MAX_MESSAGE_NUMBER:
            raise NoSuchTopic("NoSuchTopic")
        titles = await _reader_call(
            chat.chat_id, waiter, lambda: ctx.client.topic_titles(chat.chat_id, (number,))
        )
        if number not in titles:
            raise NoSuchTopic("NoSuchTopic")
        return number
    wanted = comparable(text)
    matches: list[int] = []
    cursor: TopicsCursor | None = None
    total = 0
    for _ in range(MAX_TOPIC_PAGES):
        page = await _reader_call(
            chat.chat_id,
            waiter,
            functools.partial(ctx.client.forum_topics, chat.chat_id, cursor=cursor),
        )
        matches += [t.number for t in page.topics if comparable(t.name) == wanted]
        cursor = page.next
        total = page.total
        if cursor is None:
            break
    _refuse_excluded_topics(readable, matches)
    if not matches:
        if cursor is not None and total > MAX_TOPIC_PAGES * 100:  # the cap, as for the list
            raise NoTopicNameInFirst("NoTopicNameInFirst")
        raise NoTopicName("NoTopicName")
    if len(set(matches)) > 1:
        raise TopicNameNotUnique("TopicNameNotUnique")
    return matches[0]


def _starting_second(before_at: datetime.datetime) -> datetime.datetime:
    """The last second before `before_at`: where a part of a search by type starts."""
    return (before_at - datetime.timedelta(microseconds=1)).replace(microsecond=0)


def _before_second[T](
    items: list[T], edge: datetime.datetime, date: Callable[[T], datetime.datetime]
) -> list[T]:
    """`items` without those of the second of `edge`, so that "before" never skips the rest of
    an album (spec 042). All of `items` when nothing else would be left."""
    second = edge.replace(microsecond=0)
    kept = [item for item in items if date(item).replace(microsecond=0) != second]
    return kept or items


def _message_date(message: MessageInfo) -> datetime.datetime:
    return message.date


def _end_of_words_page(page: MessagePage, before: datetime.datetime | None = None) -> MessagePage:
    """A part of a one-chat search that ended inside one second. When the limit ended it, that
    second goes whole to the next part, or, when the part holds nothing else, a line names it
    (the rule of spec 042, which `_search_content` applies to a type). When the time or the cap
    of messages looked at ended it (spec 059), the next part starts one second later, so that
    it asks for the whole second again; when the part then holds nothing, `moved` says that it
    saw a match. When that moment is not earlier than `before`, the second cannot be asked
    again: the part keeps what it found, a line says that some of the second may not have been
    looked at, and the next part starts before it. So every part moves back in time."""
    if page.scanned_until is not None:
        stop = page.scanned_until.replace(microsecond=0)
        later = stop + datetime.timedelta(seconds=1)
        if before is not None and later >= before:
            return replace(page, not_looked_at=stop)
        kept = tuple(m for m in page.messages if m.date.replace(microsecond=0) != stop)
        moved = bool(page.messages) and not kept
        return replace(page, messages=kept, scanned_until=later, moved=moved)
    second = page.not_shown_at
    if second is None:
        return page
    kept = tuple(_before_second(list(page.messages), second, _message_date))
    split = kept[-1].date.replace(microsecond=0) == second
    return replace(page, messages=kept, not_shown_at=second if split else None)


async def _search_content(
    ctx: Context,
    waiter: FloodWaiter,
    readable: Readable,
    content: Content,
    query: SearchQuery,
    sender: int | None,
    topic: int | None,
    limit: int,
    should_stop: Callable[[], bool],
    firm_stop: Callable[[], bool],
    whole_seconds: bool = True,
) -> MessagePage:
    """One chat's messages of `content` (spec 042), with the period, `before`
    (exclusive), the topic (selected here) and the budget. At most `MAX_SCANNED` messages.

    The time of `should_stop` does not end a part that has read nothing older than the last
    second before `before`; `firm_stop` does. A part that ends there leaves that second."""
    min_date = (
        None
        if query.start is None
        else (query.start - datetime.timedelta(seconds=1)).astimezone(datetime.UTC)
    )
    found: list[MessageInfo] = []
    offset_id = 0
    oldest: datetime.datetime | None = None
    start = None if query.before_at is None else _starting_second(query.before_at)

    def inside() -> bool:
        return start is not None and (oldest is None or oldest >= start)

    paging = Paging()
    for number in range(MAX_SCANNED // PAGE_SIZE):
        if number > 0 and (firm_stop() if inside() else should_stop()):
            break
        page = await _reader_call(
            readable.chat.chat_id,
            waiter,
            functools.partial(
                ctx.client.content_page,
                readable,
                content=content,
                words=query.words,
                sender=sender,
                offset_id=offset_id,
                min_date=min_date,
                max_date=query.before_at,
            ),
        )
        for message in page.messages:
            if query.before_at is not None and message.date >= query.before_at:
                continue  # Telegram's `max_date` is inclusive; `before` is not
            if query.start is not None and message.date < query.start:
                return MessagePage(tuple(found), False)
            if topic is not None and topic_of(readable.chat, message) != topic:
                continue
            if not readable.allows(message):  # never an excluded topic
                continue
            if len(found) == limit:
                if whole_seconds:
                    found = _before_second(found, message.date, _message_date)
                second = message.date.replace(microsecond=0)
                split = bool(found) and found[-1].date.replace(microsecond=0) == second
                return MessagePage(tuple(found), True, not_shown_at=second if split else None)
            found.append(message)
        oldest = page.oldest or oldest
        following = paging.step(page.next_offset_id, page.received, page.total)
        if following is None:
            return MessagePage(tuple(found), False)
        offset_id = following
    # The time or the page cap stopped the loop: the next part starts before what was read.
    if inside():  # reading that second again would end here again
        return MessagePage(tuple(found), True, start, not_looked_at=start)
    moved = False
    if oldest is not None and whole_seconds:
        # The next page can hold more of this second: the next part starts with it.
        second = oldest.replace(microsecond=0)
        # Nothing of that second is shown, even when nothing else is left.
        kept = [m for m in found if m.date.replace(microsecond=0) != second]
        moved, found = bool(found) and not kept, kept
        oldest = _after_second(second, query.before_at)
    if oldest is not None and query.before_at is not None:
        oldest = min(oldest, query.before_at)
    return MessagePage(tuple(found), True, oldest, moved=moved)


async def _search_topic(
    ctx: Context,
    waiter: FloodWaiter,
    readable: Readable,
    topic: int,
    query: SearchQuery,
    sender: int | None,
    limit: int,
    should_stop: Callable[[], bool] | None,
) -> MessagePage:
    """`search_chat` inside one topic: pages of `search_topic_page` (one `waiter.call` each),
    with the period, `before` (exclusive), the budget and the cap of the normal path. At most
    `MAX_SCANNED` messages: `MAX_SCANNED // PAGE_SIZE` pages."""
    found: list[MessageInfo] = []
    offset_id = 0
    scanned = 0
    last_seen: datetime.datetime | None = None
    paging = Paging()
    for _ in range(MAX_SCANNED // PAGE_SIZE):
        try:
            page = await _reader_call(
                readable.chat.chat_id,
                waiter,
                functools.partial(
                    ctx.client.search_topic_page,
                    readable,
                    topic=topic,
                    words=query.words,
                    sender=sender,
                    offset_id=offset_id,
                    max_date=query.before_at,
                ),
            )
        except TgError as exc:
            if type(exc) is TgError and exc.error_name == "SenderNotFound":
                raise SenderNotFound(query.sender_text or "") from exc
            raise
        for message in page.messages:
            last_seen = message.date
            if query.before_at is not None and message.date >= query.before_at:
                continue  # Telegram's `max_date` is inclusive; `before` is not
            if query.start is not None and message.date < query.start:
                return MessagePage(tuple(found), False)
            scanned += 1
            if readable.allows(message):  # defence in depth: never an excluded topic
                if len(found) == limit:
                    second = message.date.replace(microsecond=0)
                    split = bool(found) and found[-1].date.replace(microsecond=0) == second
                    return MessagePage(tuple(found), True, not_shown_at=second if split else None)
                found.append(message)
            if should_stop is not None and (should_stop() or scanned >= MAX_SCANNED):
                return MessagePage(tuple(found), True, message.date)
        following = paging.step(page.next_offset_id, page.received, page.total)
        if following is None:
            return MessagePage(tuple(found), False)
        offset_id = following
    # The cap stopped the loop: the next part starts at the oldest message looked at. When
    # nothing older than `before` was read, reading again would end here again: the next part
    # leaves the last second before `before`, and a line names it.
    if last_seen is not None and query.before_at is not None and last_seen >= query.before_at:
        second = _starting_second(query.before_at)
        return MessagePage(tuple(found), True, second, not_looked_at=second)
    return MessagePage(tuple(found), True, last_seen)


@dataclass(frozen=True)
class PostsResume:
    """The position right after one consumed hit: the page start and how many of its hits
    are consumed (shown or dropped). `start` is `None` for the first page of a search."""

    start: PostsCursor | None
    skip: int


@dataclass(frozen=True)
class PostShown:
    """One public post that passed the access check."""

    readable: Readable
    chat: ChatInfo
    message: MessageInfo
    resume: PostsResume


def _no_seal(_: PostsResume) -> str:
    return ""


@dataclass(frozen=True)
class SearchPostsResult:
    """`shown`: only posts that passed `Access.try_check`. `tag`: "#" plus the hashtag as given,
    or "" for a search by words (`by_words`; its texts never repeat the words). `free`: the free
    word searches left, the daily number and whether they are from before the search, only as
    Telegram gave them; `stopped`: why a later page was not read (spec 065).

    `more`: the loop stopped early (limit, time limit or page cap), never a guess from unchecked
    hits. `continue_from`: where a next part starts. `seal` turns a position into the mark text.
    `next_part_given`: the call continued an earlier answer (for the "No more" text).
    """

    shown: tuple[PostShown, ...]
    tag: str
    more: bool = False
    continue_from: PostsResume | None = None
    seal: Callable[[PostsResume], str] = _no_seal
    next_part_given: bool = False
    by_words: bool = False
    free: tuple[int, int, bool] | None = None
    stopped: str | None = None


def _parse_next_part(
    tag: str, next_part: str | None, *, words: bool = False
) -> marks.ParsedMark | None:
    if next_part is None:
        return None
    try:
        return marks.parse(next_part, tag, words=words)
    except marks.MarkOtherSearch as exc:
        raise InvalidInput(errors.MARK_OTHER_SEARCH) from exc
    except marks.MarkInvalid as exc:
        raise InvalidInput(errors.MARK_INVALID) from exc


def validate_public_posts(
    hashtag: str | None, limit: int, next_part: str | None = None, words: str | None = None
) -> tuple[str, int]:
    """Check the arguments before any connection (tech spec 2.5; spec 065).

    Exactly one of `hashtag` and `words`. Returns that one (the hashtag without "#", as given,
    NFC; the words trimmed, NFC) and the limit (above 50 is read as 50). The mark is checked
    last, without the session key (its seal is checked after sign-in).
    """
    if hashtag is None and words is not None:
        return _validate_post_words(words, limit, next_part)
    if hashtag is None or words is not None:
        raise InvalidInput(errors.POSTS_HASHTAG_OR_WORDS)
    text = unicodedata.normalize("NFC", hashtag.strip())
    if not text:
        raise InvalidInput(errors.GIVE_ONE_HASHTAG)
    tag = text.removeprefix("#")
    if not tag or not all(
        c.isalnum() or c == "_" or unicodedata.category(c).startswith("M") for c in tag
    ):
        raise InvalidInput(errors.GIVE_ONE_HASHTAG_NO_WORDS)
    if limit < 1:
        raise InvalidInput(errors.ASK_FOR_ONE_RESULT)
    _parse_next_part(tag, next_part)
    return tag, min(limit, MAX_ALL_SEARCH_LIMIT)


def _validate_post_words(words: str, limit: int, next_part: str | None) -> tuple[str, int]:
    text = unicodedata.normalize("NFC", words.strip())
    if (
        not 1 <= len(text) <= MAX_POST_WORDS_LENGTH
        or len(text.splitlines()) > 1
        or any(unicodedata.category(c) == "Cs" for c in text)  # cannot be sent
    ):
        raise InvalidInput(errors.POSTS_WORDS)
    if limit < 1:
        raise InvalidInput(errors.ASK_FOR_ONE_RESULT)
    _parse_next_part(text, next_part, words=True)
    return text, min(limit, MAX_ALL_SEARCH_LIMIT)


def _cursor_from_mark(data: marks.MarkData) -> PostsCursor | None:
    from tg_reader.telegram.reader import channel_peer, empty_peer

    if data.peer_channel_id is None:
        if data.rate == 0 and data.offset_id == 0:
            return None
        peer: Any = empty_peer()
    else:
        peer = channel_peer(data.peer_channel_id, data.peer_access_hash or 0)
    return PostsCursor(data.rate, peer, data.offset_id)


def _mark_from_resume(tag: str, resume: PostsResume, words: bool = False) -> marks.MarkData:
    cursor = resume.start
    if cursor is None:
        return marks.MarkData(tag, 0, 0, resume.skip, words=words)
    from tg_reader.telegram.reader import peer_ids

    ids = peer_ids(cursor.peer)
    if ids is not None:
        return marks.MarkData(tag, cursor.rate, cursor.offset_id, resume.skip, *ids, words=words)
    return marks.MarkData(tag, cursor.rate, cursor.offset_id, resume.skip, words=words)


async def _free_word_search(ctx: Context, words: str, *, repeat: bool) -> tuple[int, int, bool]:
    """The question before a first request of a word search (spec 065). Returns the numbers
    Telegram gave, marked as from before the search; raises `InvalidInput` when the search must
    not be sent. `repeat`: a next part that needs the first request again, sent only when
    Telegram says that it is free.
    """
    quota = await ctx.client.posts_quota(words)
    if quota is None:
        raise InvalidInput(errors.POSTS_QUOTA_UNCLEAR)
    if not quota.free:
        if repeat:
            raise InvalidInput(errors.repeat_would_count(quota.remains, quota.total_daily))
        if quota.remains == 0:
            when = quota.next_free_at
            text = None if when is None else when.astimezone().strftime("%Y-%m-%d %H:%M")
            raise InvalidInput(errors.no_free_word_searches(text))
    return quota.remains, quota.total_daily, True


# Errors of the sign-in or of the API keys: never turned into a note under the posts found, so
# their usual handling runs (such as removing rejected keys).
_SIGN_IN_ERRORS = (SignInInvalid, SignInNotRecognised, SignInRefused, ApiKeysRejected)


class _MayCountAsSearch(Exception):  # handled here only, so not an error of the product
    """A request of a word search that was not sent: Telegram does not call it free."""

    def __init__(self, quota: PostsQuota | None, refused: TgError | None = None) -> None:
        super().__init__()
        self.quota = quota
        self.refused = refused  # Telegram refused the question itself


async def _later_word_page(
    ctx: Context,
    words: str,
    *,
    cursor: PostsCursor,
    limit: int,
    called_free: list[PostsCursor],
) -> tuple[PostsPage, PostsQuota | None]:
    """A request with a position (spec 065). A position that names no channel (a partial channel,
    or a page of only empty messages) may not count as a further page, so it is sent only after
    Telegram says that the search is free. Returns the page and the answer of that question.
    `called_free` takes each such position that Telegram called free.
    """
    from tg_reader.telegram.reader import peer_ids

    quota = None
    if peer_ids(cursor.peer) is None:
        try:
            quota = await ctx.client.posts_quota(words)
        except (FloodWait, Offline, SessionEnded, *_SIGN_IN_ERRORS):
            raise
        except TgError as exc:  # it is not asked a second time
            raise _MayCountAsSearch(None, exc) from exc
        if quota is None or not quota.free:
            raise _MayCountAsSearch(quota)
        called_free.append(cursor)
    page = await ctx.client.search_posts_words_page(words, cursor=cursor, limit=limit)
    return page, quota


def _gate_closed(checker: Access, chat: ChatInfo, joined: set[int]) -> bool:
    """A public-post hit's chat closed by the review gate only (not excluded)."""
    chat = replace(chat, joined=chat.chat_id in joined)
    return checker.is_closed(chat) and not checker.is_excluded(chat)


def _word_page_size(start: PostsCursor | None, skip: int, missing: int) -> int:
    """The posts to ask for in a search by words. A first request (no cursor) asks for what is
    missing and no more; `skip` posts of the page were consumed by the earlier answer."""
    size = skip + missing
    if start is None:
        return min(size, FIRST_WORD_PAGE)
    return min(max(size, LATER_WORD_PAGE), PAGE_SIZE)


def _no_open_post(ctx: Context, hits: Iterable[PostHit], joined: set[int]) -> bool:
    """True when none of `hits` could be shown: excluded or closed."""
    for hit in hits:
        readable = ctx.access.try_check(replace(hit.chat, joined=hit.chat.chat_id in joined))
        if readable is not None and readable.allows(hit.message):
            return False
    return True


async def _part_may_count(
    ctx: Context,
    waiter: FloodWaiter,
    words: str,
    cursor: PostsCursor,
    called_free: list[PostsCursor],
) -> tuple[bool, str | None]:
    """Spec 069: whether to name no next part at `cursor`, and the line that says why the
    answer ends. A position that names no channel needs Telegram's "free", as
    `_later_word_page` asks before it sends such a request. The question is asked here only
    when this call has not had that answer for the position; it searches nothing and uses no
    free search. After a long wait or a lost connection the part stays: the person can go on
    later, and that call asks the question itself.
    """
    from tg_reader.telegram.reader import peer_ids

    if peer_ids(cursor.peer) is not None or cursor in called_free:
        return False, None
    try:
        quota = await waiter.call(functools.partial(ctx.client.posts_quota, words))
    except SessionEnded as exc:
        raise SignInInvalid("SignInInvalid") from exc
    except _SIGN_IN_ERRORS:
        raise
    except (LongWait, Offline) as exc:
        return False, errors.stopped_early(exc)
    except TgError:
        return True, errors.STOPPED_MAY_COUNT  # no answer: no part is promised
    if quota is None or not quota.free:
        return True, errors.STOPPED_MAY_COUNT
    return False, None


async def _more_after_closed(
    ctx: Context,
    waiter: FloodWaiter,
    words: str,
    cursor: PostsCursor,
    joined: set[int],
    called_free: list[PostsCursor],
) -> bool | None:
    """Spec 065, review mode: the closing lines must not show posts of closed chats, also
    when they are just beyond a small page. One further page (no free search) says whether
    anything but closed posts follows; when it cannot say, there may be more. `None` when the
    page may not be asked for because it may count as a search (spec 069): the next part
    would be refused. Raises `LongWait` and `Offline`: the question is not asked again.
    """
    try:
        page, _ = await waiter.call(
            functools.partial(
                _later_word_page,
                ctx,
                words,
                cursor=cursor,
                limit=PAGE_SIZE,
                called_free=called_free,
            )
        )
    except SessionEnded as exc:
        raise SignInInvalid("SignInInvalid") from exc
    except _SIGN_IN_ERRORS:
        raise
    except _MayCountAsSearch:
        return None
    except (LongWait, Offline):
        raise
    except TgError:
        return True  # the posts found stay; the next part can look again
    closed = all(_gate_closed(ctx.access, hit.chat, joined) for hit in page.hits)
    return not (closed and (page.exhausted or page.next_cursor in (None, cursor)))


async def search_public_posts(
    hashtag: str | None,
    limit: int,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    clock: Callable[[], float] = time.monotonic,
    next_part: str | None = None,
    words: str | None = None,
) -> SearchPostsResult:
    """Public posts with one hashtag or with `words`, reduced to readable chats (tech spec 2.6).

    A search by words (spec 065) asks Telegram for the free searches left before each request
    with no cursor, also before a repeat after a wait: a new search, or a next part that must
    repeat the first request, which is sent only when Telegram says it is free. The question
    counts in the 15 s. A next part is usually a further page and does not ask: the first
    request asks for no more than `FIRST_WORD_PAGE` posts, so the size limit does not cut it,
    and a mark whose page was used up points to the next page. An error on a later page keeps
    the posts found and gives a next part for that page.

    A hit from an excluded chat is dropped here and takes no place. The loop reads pages of 100
    until it has `limit` posts, Telegram has no more, 15 s of searching passed (waits not
    counted) or 30 pages were read. The first page is always requested. `next_part` resumes at
    the page start of an earlier answer and ignores the hits of that page already consumed.
    """
    tag, wanted = validate_public_posts(hashtag, limit, next_part, words)
    by_words = words is not None
    parsed = _parse_next_part(tag, next_part, words=by_words)
    async with call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        session = load_signed_in().session or ""
        start_cursor: PostsCursor | None = None
        to_skip = 0
        if parsed is not None:
            try:
                data = marks.unseal(parsed, session)
            except marks.MarkInvalid as exc:
                raise InvalidInput(errors.MARK_INVALID) from exc
            start_cursor = _cursor_from_mark(data)
            to_skip = data.skip

        def seal(resume: PostsResume) -> str:
            return marks.seal(_mark_from_resume(tag, resume, by_words), session)

        started = clock()
        waited_at_start = waiter.waited
        free: tuple[int, int, bool] | None = None
        stopped: str | None = None
        called_free: list[PostsCursor] = []  # positions with no channel
        broke_off = False  # a long wait or a lost connection: nothing more is asked

        async def first_word_page(size: int) -> PostsPage:
            # Asked again each time the request is sent, so also after a wait.
            nonlocal free
            free = await _free_word_search(ctx, tag, repeat=parsed is not None)
            return await ctx.client.search_posts_words_page(tag, cursor=None, limit=size)

        async def next_word_page(cursor: PostsCursor, size: int) -> PostsPage:
            nonlocal free
            page, quota = await _later_word_page(
                ctx, tag, cursor=cursor, limit=size, called_free=called_free
            )
            if quota is not None and free is None:  # nothing newer than the question
                free = (quota.remains, quota.total_daily, True)
            return page

        joined = {chat.chat_id for chat in ctx.chats}
        by_number = {chat.chat_id: chat for chat in ctx.chats}
        shown: list[PostShown] = []
        seen: set[tuple[int, int]] = set()
        pages = 0
        more = False
        continue_from: PostsResume | None = None
        while True:
            if pages > 0:
                spent = clock() - started - (waiter.waited - waited_at_start)
                if pages >= MAX_PAGES or spent >= SEARCH_BUDGET:
                    more = True
                    continue_from = PostsResume(start_cursor, to_skip)
                    break
            try:
                missing = wanted - len(shown)
                size = _word_page_size(start_cursor, to_skip, missing) if by_words else PAGE_SIZE
                if not by_words:
                    request = functools.partial(
                        ctx.client.search_posts_page, tag, cursor=start_cursor, limit=size
                    )
                elif start_cursor is None:  # it may use a free search
                    request = functools.partial(first_word_page, size)
                else:
                    request = functools.partial(next_word_page, start_cursor, size)
                page = await waiter.call(request)
            except errors.NextPartExpired:
                if pages == 0 and parsed is not None:
                    raise  # the given mark is the cause: say so
                if by_words and pages > 0:
                    stopped = errors.STOPPED_EXPIRED  # no mark: that position is gone
                break  # a later page was refused: keep what was found, nothing more
            except SessionEnded as exc:
                raise SignInInvalid("SignInInvalid") from exc
            except _SIGN_IN_ERRORS:
                raise
            except _MayCountAsSearch as exc:
                quota = exc.quota
                if pages == 0:  # a next part from a mark
                    if exc.refused is not None:
                        raise exc.refused from exc
                    if quota is None:
                        raise InvalidInput(errors.POSTS_QUOTA_UNCLEAR) from exc
                    text = errors.position_would_count(quota.remains, quota.total_daily)
                    raise InvalidInput(text) from exc
                if quota is not None:
                    free = (quota.remains, quota.total_daily, False)
                stopped = errors.STOPPED_MAY_COUNT
                break
            except TgError as exc:
                if not by_words or pages == 0:
                    raise
                stopped = errors.stopped_early(exc)
                broke_off = isinstance(exc, (LongWait, Offline))
                more = True
                continue_from = PostsResume(start_cursor, to_skip)
                break
            pages += 1
            if by_words and page.quota is not None:  # the answer's numbers are the newest
                free = (page.quota.remains, page.quota.total_daily, False)
            skip = to_skip
            # By words a page may come shorter than what was consumed: skip the rest later.
            to_skip = max(0, skip - len(page.hits)) if by_words else 0
            ends = page.exhausted or page.next_cursor is None
            if by_words:
                ends = ends or page.next_cursor == start_cursor
            held = len(shown)
            fresh = 0
            reached = False
            for index, hit in enumerate(page.hits):
                key = (hit.chat.chat_id, hit.message.id)
                if key in seen:
                    continue
                seen.add(key)
                fresh += 1
                if index < skip:
                    continue  # consumed by the earlier answer
                if (
                    hit.chat.chat_id not in joined
                    and ctx.refresher is not None
                    and ctx.refresher.fresh is None
                ):
                    ctx = await refresh_context(ctx)  # it may be a channel joined a moment ago
                    joined = {chat.chat_id for chat in ctx.chats}
                    by_number = {chat.chat_id: chat for chat in ctx.chats}
                chat = replace(hit.chat, joined=hit.chat.chat_id in joined)
                readable = ctx.access.try_check(chat)
                if readable is None or not readable.allows(hit.message):  # one rule everywhere
                    continue
                link = message_link(chat, hit.message.id)
                # Spec 2.2 and 2.4: a post shows the channel or signature only, no reply line.
                message = replace(hit.message, link=link, sender_username=None, reply_to=None)
                (message,) = hide_excluded_names(ctx.access, by_number, chat.chat_id, [message])
                resume = PostsResume(start_cursor, index + 1)
                shown.append(PostShown(readable, chat, message, resume))
                if len(shown) == wanted:
                    reached = True
                    # Functional 2.5: the closing lines depend only on open chats, so the hits
                    # left on this page count as absent when the review gate closes each one
                    # (an excluded hit keeps the spec 004 behaviour; mode A has no gate).
                    last_of_page = all(
                        _gate_closed(ctx.access, rest.chat, joined)
                        for rest in page.hits[index + 1 :]
                    )
                    more = not (last_of_page and ends)
                    continue_from = resume
                    break
            # Spec 065: a page with nothing more to show is used up, so the mark points to
            # the next page and the next part does not repeat this request.
            if by_words and len(shown) > held and not ends:
                last = shown[-1]
                if _no_open_post(ctx, page.hits[last.resume.skip :], joined):
                    following = PostsResume(page.next_cursor, 0)
                    shown[-1] = replace(last, resume=following)
                    if reached:
                        continue_from = following
            if reached and by_words and more and last_of_page and not ends:
                gate = ctx.access.gate
                spent = clock() - started - (waiter.waited - waited_at_start)
                in_time = pages < MAX_PAGES and spent < SEARCH_BUDGET
                reviewed = gate is not None and gate.mode == "review"
                if reviewed and in_time and page.next_cursor is not None:
                    try:
                        behind = await _more_after_closed(
                            ctx, waiter, tag, page.next_cursor, joined, called_free
                        )
                    except (LongWait, Offline):
                        broke_off = True  # the part stays; it can look again
                    else:
                        if behind is None:  # as without review mode; says nothing of the posts
                            more, continue_from = False, None
                            stopped = errors.STOPPED_MAY_COUNT
                        else:
                            more = behind
            if reached:
                break
            no_more = (
                page.exhausted
                or page.next_cursor is None  # never page 1 again
                or page.next_cursor == start_cursor
                # By words a page with no post can have posts behind it (spec 065).
                or (not page.hits and not by_words)
                or (fresh == 0 and (bool(page.hits) or not by_words))
            )
            if no_more:
                break
            start_cursor = page.next_cursor
        # The position after the first page (no cursor) is left to the next part (spec 065, 4.3).
        position = None if continue_from is None else continue_from.start
        if by_words and more and position is not None and not broke_off:
            drop, line = await _part_may_count(ctx, waiter, tag, position, called_free)
            if drop:
                more, continue_from = False, None
            stopped = stopped or line
    return SearchPostsResult(
        tuple(shown),
        "" if by_words else "#" + tag,
        more,
        continue_from,
        seal,
        parsed is not None,
        by_words,
        free,
        stopped,
    )


@dataclass(frozen=True)
class SavedTagsResult:
    """The tags of Saved Messages (spec 024), most messages first; ties keep Telegram's order."""

    tags: tuple[SavedTag, ...]


def _tags_in_answer_order(tags: Iterable[SavedTag]) -> tuple[SavedTag, ...]:
    """Most messages first; stable, so ties keep Telegram's order (decision 5 (v))."""
    return tuple(sorted(tags, key=lambda tag: -tag.count))


async def saved_tags(
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    note: ChatNote | None = None,
) -> SavedTagsResult:
    """The tags of Saved Messages with their counts (spec 024, tech spec 2.4).

    Saved Messages follows the access rules of reading it: the check runs before the tag
    request, so an excluded Saved Messages sends none. No Saved Messages chat in the pass:
    no tags and no request.
    """
    async with call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        saved = next((c for c in ctx.chats if c.kind == ChatKind.SAVED_MESSAGES), None)
        if saved is None:
            return SavedTagsResult(())
        if note is not None:
            note.chat = saved.chat_id
        ctx.access.check(saved)
        tags = await waiter.call(ctx.client.list_saved_tags)
    return SavedTagsResult(_tags_in_answer_order(tags))


@dataclass(frozen=True)
class TaggedResult:
    """The saved messages that carry one tag (spec 024). `words`: `None` when not given (the
    no-match text says "and these words" only with words). `limited`: "before" was given."""

    page: MessagePage
    words: str | None
    limited: bool
    tag: SavedTag
    higher_limit: bool = False  # a larger limit can be asked for


def validate_tagged(limit: int, before: str | None) -> tuple[int, datetime.datetime | None]:
    """Check the arguments before any connection (spec 024, tech spec 2.4): a limit below 1 is
    refused, above 50 is read as 50 (decision 2); `before` is a moment."""
    if limit < 1:
        raise InvalidInput(errors.ASK_FOR_ONE_RESULT)
    before_at = None if before is None else parse_moment(before)
    return min(limit, MAX_SEARCH_LIMIT), before_at


async def saved_by_tag(
    tag: str,
    words: str | None,
    limit: int,
    before: str | None,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    note: ChatNote | None = None,
) -> TaggedResult:
    """The messages of Saved Messages that carry one tag, newest first (spec 024, tech spec 2.4).

    Saved Messages follows the access rules of reading it, checked before any tag request. No
    Saved Messages chat, an unknown tag or a text that fits several tags: refused with no search.
    """
    count, before_at = validate_tagged(limit, before)
    given = tag.strip()
    wanted = words if words is not None and words.strip() else None
    async with call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        saved = next((c for c in ctx.chats if c.kind == ChatKind.SAVED_MESSAGES), None)
        if saved is None:
            raise InvalidInput(errors.tag_not_found(given))  # decision 5 (iii)
        if note is not None:
            note.chat = saved.chat_id
        readable = ctx.access.check(saved)
        known = _tags_in_answer_order(await waiter.call(ctx.client.list_saved_tags))
        match = tag_rules.match_tag(known, given)
        if match is None:
            raise InvalidInput(errors.tag_not_found(given))
        if isinstance(match, tag_rules.Ambiguous):
            raise InvalidInput(errors.more_than_one_tag(given))
        found = match
        try:
            page = await waiter.call(
                lambda: ctx.client.search_tagged(
                    readable, found, known, words=wanted, limit=count, before=before_at
                )
            )
        except SessionEnded as exc:
            raise SignInInvalid("SignInInvalid") from exc
        except TgError as exc:
            if type(exc) is TgError and exc.error_name == "ChatNotFound":
                raise ChatNotFound(str(saved.chat_id)) from exc
            raise
        page = _end_of_words_page(_hidden_page(ctx, saved.chat_id, page), before_at)
    higher = count < MAX_SEARCH_LIMIT
    return TaggedResult(page, wanted, before_at is not None, found, higher_limit=higher)


@dataclass(frozen=True)
class FolderCount:
    """One folder Claude may see and the number of its chats Claude may see (spec 024)."""

    title: str
    count: int


@dataclass(frozen=True)
class FoldersResult:
    """The folders Claude may see, in Telegram's order (spec 024)."""

    folders: tuple[FolderCount, ...]


def _visible_folders(ctx: Context) -> list[FolderRule]:
    """The owner's folders that no exclusion names (the NFC rule of `Access._listed_rules`)."""
    return [r for r in ctx.rules if access.nfc(r.title) not in ctx.exclusions.folders]


def _type_included(rule: FolderRule, chat: ChatInfo) -> bool:
    """Step 5 of tech spec 2.5: the folder includes the chat's type."""
    match chat.kind:
        case ChatKind.PERSON:
            if chat.contact is True:
                return rule.contacts
            if chat.contact is False:
                return rule.non_contacts
            return rule.contacts or rule.non_contacts
        case ChatKind.SAVED_MESSAGES:
            return rule.contacts or rule.non_contacts
        case ChatKind.BOT:
            return rule.bots
        case ChatKind.GROUP | ChatKind.SUPERGROUP:
            return rule.groups
        case ChatKind.CHANNEL:
            return rule.broadcasts
    return False


def _in_folder(rule: FolderRule, chat: ChatInfo, defaults: NotifyDefaults | None) -> bool:
    state = chat.unread
    if state is None or state.last_date is None:  # 1. no message: not listed, not counted
        return False
    if chat.chat_id in rule.excluded_ids:  # 2. the owner removed it from the folder
        return False
    if chat.chat_id in rule.included_ids:  # 3. added by name: in, whatever the flags say
        return True
    if rule.is_chatlist:  # 4. a shared folder holds only its listed chats
        return False
    if not _type_included(rule, chat):  # 5. type flags
        return False
    # 6. the three filters
    if rule.exclude_muted and defaults is not None and is_muted(chat, defaults):
        return False
    if rule.exclude_read and state.count == 0 and not state.marked_unread:
        return False
    return not (rule.exclude_archived and chat.archived)


def _folder_members(
    rule: FolderRule, pool: Iterable[ChatInfo], defaults: NotifyDefaults | None
) -> list[ChatInfo]:
    """The chats of `pool` (already access-filtered) in the folder (tech spec 2.5). One function
    for the count of `chat_folders` and the list of `folder_chats`. `defaults` is needed only
    when the folder leaves out muted chats."""
    return [chat for chat in pool if _in_folder(rule, chat, defaults)]


async def chat_folders(
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
) -> FoldersResult:
    """The folders Claude may see with the number of chats Claude may see in each (spec 024).

    Folders are read on every call; an excluded folder is never listed. The notification
    defaults are read only when a visible folder leaves out muted chats.
    """
    async with call_context(
        client_factory, waiter, exclusion_path, cache, read_folders=True
    ) as ctx:
        visible = _visible_folders(ctx)
        defaults = None
        if any(rule.exclude_muted for rule in visible):
            defaults = await waiter.call(ctx.client.notify_defaults)
        pool = ctx.access.filter(ctx.chats)
    counts = tuple(
        FolderCount(rule.title, len(_folder_members(rule, pool, defaults))) for rule in visible
    )
    return FoldersResult(counts)


@dataclass(frozen=True)
class FolderChatsResult:
    """The chats of one folder Claude may see, newest last message first (spec 024)."""

    chats: tuple[ChatInfo, ...]
    more: int  # members Claude may see beyond `limit` (counted after the access filter)
    defaults: NotifyDefaults


def validate_folder_chats(limit: int) -> int:
    """Check `limit` before any connection: below 1 is refused, above 100 reads as 100."""
    if limit < 1:
        raise InvalidInput(errors.ASK_FOR_ONE_CHAT)
    return min(limit, MAX_UNREAD_LIMIT)


def _pick_folder(ctx: Context, folder: str) -> FolderRule:
    """The one visible folder whose shown name equals `folder` (case and end spaces ignored).
    An excluded folder is never matched, so it gets the text of an unknown one."""
    wanted = comparable(folder)
    found = [r for r in _visible_folders(ctx) if comparable(r.title) == wanted]
    if not found:
        raise InvalidInput(errors.folder_not_found(folder.strip()))
    if len(found) > 1:
        raise InvalidInput(errors.more_than_one_folder(display_name(found[0].title)))
    return found[0]


async def folder_chats(
    folder: str,
    limit: int,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
) -> FolderChatsResult:
    """The chats of one folder Claude may see (spec 024, tech spec 2.5), newest first.

    Folders are read on every call. Excluded and closed chats are removed before the member
    rule, so they are neither listed nor counted in `more`. No message is read.
    """
    limit = validate_folder_chats(limit)
    async with call_context(
        client_factory, waiter, exclusion_path, cache, read_folders=True
    ) as ctx:
        rule = _pick_folder(ctx, folder)
        defaults = await waiter.call(ctx.client.notify_defaults)
        pool = ctx.access.filter(ctx.chats)
    members = sorted(_folder_members(rule, pool, defaults), key=_unanswered_order)
    chats = tuple(members[:limit])
    return FolderChatsResult(chats, len(members) - len(chats), defaults)


# Spec 026: people counts (tech spec 2.4).


def validate_rows(rows: int | float) -> int:
    """The number of rows as a plain int from 1 to 100; checked before any connection."""
    return _whole_count(rows, 1, MAX_ROWS, errors.ASK_ROWS)


def _date_argument(text: str) -> datetime.datetime:
    try:
        return datetime.datetime.fromisoformat(text.strip()).astimezone()
    except (ValueError, OverflowError, OSError) as exc:
        raise InvalidInput(errors.bad_since(text)) from exc


def parse_range(
    days: int | float | None,
    since: str | None,
    until: str | None,
    now: datetime.datetime,
    default_days: int,
) -> tuple[datetime.datetime, datetime.datetime]:
    """The start and end of a period (functional 2.3), checked in this order: days with a
    date; the days; the start date, then the end date; an end after `now` becomes `now`; no
    start is `default_days` before the end; start not before end; more than 366 days.
    Raises `InvalidInput`."""
    if days is not None and (since is not None or until is not None):
        raise InvalidInput(errors.BOTH_PERIOD_FORMS)
    if days is not None:
        count = _whole_count(days, 1, MAX_RANGE_DAYS, errors.ASK_DAYS)
        return now - datetime.timedelta(days=count), now
    start = None if since is None else _date_argument(since)
    end = None if until is None else _date_argument(until)
    if end is None or end > now:
        end = now
    if start is None:
        start = end - datetime.timedelta(days=default_days)
    if start >= end:
        raise InvalidInput(errors.START_NOT_BEFORE_END)
    if end - start > datetime.timedelta(days=MAX_RANGE_DAYS):
        raise InvalidInput(errors.PERIOD_TOO_LONG)
    return start, end


@dataclass(frozen=True)
class PeopleResult:
    """The counts of one chat and period. `rows`: named rows in answer order. `more_senders`
    and `more_messages`: the rows beyond the number asked, folded. `counted`: all counted
    messages. `unattributed`: replies to a message that was not counted."""

    chat: ChatInfo
    start: datetime.datetime
    end: datetime.datetime
    counted: int
    rows: tuple[analytics.SenderRow, ...]
    more_senders: int
    more_messages: int
    unattributed: int
    hidden: analytics.SenderRow | None = None  # slice 4: the merged row of hidden senders
    limited_from: datetime.datetime | None = None  # slice 3: set when a limit stopped the count
    wait_stop: str | None = None  # spec 027: the wait time text when a wait stopped the count
    unfinished: bool = False  # a limit or a wait stopped the count before the period's start


async def people_counts(
    chat: str | int,
    days: int | float | None,
    since: str | None,
    until: str | None,
    rows: int | float,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    note: ChatNote | None = None,
    now: datetime.datetime | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Sleep = asyncio.sleep,
) -> PeopleResult:
    """Counts per sender for one chat that is not excluded (spec 026, functional 2.1).

    Arguments are checked before any connection. Pages are read newest first, one request
    each, until the start of the period, the end of the history, 10,000 counted messages or
    the 2-minute budget (Telegram's waits not counted; the pause from the 31st request is).
    """
    limit = validate_rows(rows)
    start, end = parse_range(
        days, since, until, now or datetime.datetime.now(datetime.UTC), DEFAULT_COUNT_DAYS
    )
    items: list[ActivityItem] = []
    async with call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        target = await resolve_chat(ctx, waiter, chat)
        if note is not None:
            note.chat = target.chat_id
        ctx = current(ctx)
        readable = ctx.access.check(target)
        if not target.joined:
            raise NotMember(errors.NOT_MEMBER)
        access = ctx.access  # the access of this request: a list change applies from the next
        by_number = {chat.chat_id: chat for chat in ctx.chats}
        cursor: int | None = None
        counted = 0
        oldest: datetime.datetime | None = None
        requests = 0
        limited = False
        stopped: str | None = None
        began = clock()
        waited_at_start = waiter.waited
        while True:
            if requests >= 1 and (
                clock() - began - (waiter.waited - waited_at_start) >= COUNT_BUDGET
            ):
                limited = True
                break
            requests += 1
            if requests >= COUNT_PAUSE_FROM:
                await sleep(COUNT_PAUSE)
            newest = end if cursor is None else None
            try:
                page = await waiter.call(
                    functools.partial(
                        ctx.client.activity_page,
                        readable,
                        before=cursor,
                        newest=newest,
                        limit=PAGE_SIZE,
                    )
                )
            except LongWait as exc:
                if counted < 1:
                    raise
                stopped = exc.time_text  # spec 027: the counts so far are the answer
                _log.warning("people count stopped on a Telegram wait")
                break
            except SessionEnded as exc:
                raise SignInInvalid("SignInInvalid") from exc
            except TgError as exc:
                if type(exc) is TgError and exc.error_name == "ChatNotFound":
                    raise ChatNotFound(str(chat).strip()) from exc
                raise
            reached_start = False
            for item in page.items:
                if item.date >= end:
                    continue
                if item.date < start:
                    reached_start = True
                    break
                if not item.service:
                    if counted >= MAX_COUNTED:
                        limited = True  # one more counted message in the period
                        break
                    counted += 1
                    oldest = item.date
                items.append(item)
            if limited or reached_start or page.end:
                break
            # A page can be wholly in an excluded topic: it has no item, and the count goes on.
            if page.last_date is not None and page.last_date < start:
                break
            looked = page.last_id
            if looked is None:
                looked = min((item.id for item in page.items), default=None)
            if looked is None or (cursor is not None and looked >= cursor):
                break
            cursor = looked
    result = analytics.tally(items)
    # The hidden test runs once per distinct sender source, before any row is built. The chat's
    # own sender (a channel post, an anonymous admin) is never hidden. A hidden key gets no
    # named row: its counts only go into the one merged row.
    verdicts: dict[int, bool] = {}
    named: list[analytics.SenderRow] = []
    hidden_counts: analytics.Counts | None = None
    for key, counts in result.counts.items():
        sender = result.senders[key]
        source = sender.source
        if source is not None and source.chat_id != target.chat_id:
            if source.chat_id not in verdicts:
                verdicts[source.chat_id] = _name_hidden(access, by_number, source)
            if verdicts[source.chat_id]:
                hidden_counts = counts if hidden_counts is None else hidden_counts.plus(counts)
                continue
        named.append(analytics.SenderRow(sender, counts))
    ordered = analytics.order_rows(named, limit)
    return PeopleResult(
        target,
        start,
        end,
        result.counted,
        ordered.rows,
        ordered.more_senders,
        ordered.more_messages,
        result.unattributed,
        hidden=None if hidden_counts is None else analytics.SenderRow(None, hidden_counts),
        limited_from=oldest.replace(microsecond=0) if (limited or stopped) and oldest else None,
        wait_stop=stopped,
        unfinished=bool(limited or stopped),
    )


@dataclass(frozen=True)
class PeriodResult:
    """One part of a period, oldest first (spec 026, functional 2.5). `after`: the number the
    part follows, if asked. `more`: the next whole message did not fit, so a next part exists."""

    chat: ChatInfo
    start: datetime.datetime
    end: datetime.datetime
    messages: tuple[MessageInfo, ...]
    after: int | None
    more: bool
    again: str = ""  # with `more`: the fixed period to ask with


async def read_period(
    chat: str | int,
    days: int | float | None,
    since: str | None,
    until: str | None,
    after_message: int | None,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    block_size: Callable[[MessageInfo], int],
    capacity: int,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    note: ChatNote | None = None,
    now: datetime.datetime | None = None,
) -> PeriodResult:
    """One part of the messages of a period of a chat that is not excluded, oldest first
    (spec 026, functional 2.5). Works in public chats the owner has not joined.

    The period is checked before any connection. The first message of the period is found with
    one request, then chunks of 100 are read until the period ends, the history ends or the next
    whole message would not fit in `capacity` characters (`block_size` measures one message,
    after the hidden names are applied). No count and no time limit: each part is small.
    """
    moment = now or datetime.datetime.now(datetime.UTC)
    start, end = parse_range(days, since, until, moment, DEFAULT_READ_DAYS)
    again = ""
    if since is None and end == moment:  # counted back from "now": the next part must not move
        longest = datetime.timedelta(days=MAX_RANGE_DAYS - 31)  # a month to go on
        again = errors.use_since(
            start,
            None if days is None else "days",
            end if end - start > longest else None,  # or a fixed start would get too long
        )
        capacity -= len(again) + 1  # its room in the closing line
    async with call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        target = await resolve_chat(ctx, waiter, chat)
        if note is not None:
            note.chat = target.chat_id
        ctx = current(ctx)
        readable = ctx.access.check(target)
        by_number = {c.chat_id: c for c in ctx.chats}
        first = await _reader_call(
            chat, waiter, lambda: ctx.client.first_in_period(readable, start=start)
        )
        if first is None:
            if after_message is not None:
                raise errors.NoMoreAfter(after_message)
            return PeriodResult(target, start, end, (), None, False)
        # A number below the period must not walk the old history.
        cursor = first - 1 if after_message is None else max(after_message, first - 1)
        part: list[MessageInfo] = []
        used = 0
        more = False
        finished = False
        while not finished:
            chunk = await _reader_call(
                chat,
                waiter,
                functools.partial(
                    ctx.client.messages_after, readable, after=cursor, limit=PAGE_SIZE
                ),
            )
            for message in hide_excluded_names(
                ctx.access, by_number, target.chat_id, chunk.messages, extras=True
            ):
                if message.date >= end:
                    finished = True
                    break
                if not readable.allows(message):  # an excluded topic is never shown (spec 018)
                    continue
                size = 2 + block_size(message)
                if part and used + size > capacity:
                    more = True
                    finished = True
                    break
                part.append(message)
                used += size
            if chunk.end or not chunk.messages:
                finished = True
            else:
                cursor = chunk.messages[-1].id
    if not part and after_message is not None:
        raise errors.NoMoreAfter(after_message)
    return PeriodResult(target, start, end, tuple(part), after_message, more, again)


@dataclass(frozen=True)
class OptionVoters:
    """One poll option with the voters read for it. `named`: the voters shown by name. `hidden`:
    voters whose name stays hidden (counted, never named). `more`: the option's votes not shown."""

    text: str
    votes: int
    named: tuple[PollVote, ...]
    hidden: int
    more: int


@dataclass(frozen=True)
class PollVotersResult:
    chat: ChatInfo
    message: int
    question: str
    total: int  # Telegram's count of the people who voted
    options: tuple[OptionVoters, ...]


async def poll_voters(
    chat: str | int,
    message: int,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    note: ChatNote | None = None,
) -> PollVotersResult:
    """Who voted for which option in one public poll outside channels that the owner voted in
    (spec 026, functional 2.4). The refusals come in the order of the table there.

    At most `MAX_VOTERS` entries are looked at, option by option, one request per page. A hidden
    voter is counted on the option and never named. The reader only reads: no vote is sent.
    """
    async with call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        target = await resolve_chat(ctx, waiter, chat)
        if note is not None:
            note.chat = target.chat_id
        ctx = current(ctx)
        readable = ctx.access.check(target)
        if not target.joined:
            raise NotMember(errors.NOT_MEMBER)
        access = ctx.access
        by_number = {c.chat_id: c for c in ctx.chats}
        facts = await _reader_call(
            chat, waiter, lambda: ctx.client.poll_facts(readable, message=message)
        )
        if facts is None:
            raise MessageNotFound("MessageNotFound")
        if not facts.is_poll:
            raise NotAPoll(message)
        if facts.from_channel:
            raise ChannelPoll("ChannelPoll")
        if not facts.public:
            raise AnonymousPoll("AnonymousPoll")
        if facts.total == 0:
            raise NoVotesYet("NoVotesYet")
        if facts.owner_voted is False:
            raise NotVoted("NotVoted")
        verdicts: dict[int, bool] = {}
        lines: list[OptionVoters] = []
        looked_at = 0
        for option in facts.options:
            if option.votes == 0:
                lines.append(OptionVoters(option.text, 0, (), 0, 0))
                continue
            named: list[PollVote] = []
            hidden = 0
            offset: str | None = None
            while looked_at < MAX_VOTERS:
                try:
                    page = await _reader_call(
                        chat,
                        waiter,
                        functools.partial(
                            ctx.client.poll_votes_page,
                            readable,
                            message=message,
                            option=option.key,
                            offset=offset,
                            limit=min(PAGE_SIZE, MAX_VOTERS - looked_at),
                        ),
                    )
                except TgError as exc:
                    # Telegram's own refusals win over the local test (a `min` result has no
                    # "chosen", so the request is the only way to know).
                    if type(exc) is TgError and exc.error_name == "BroadcastForbidden":
                        raise ChannelPoll("ChannelPoll") from exc
                    if type(exc) is TgError and exc.error_name == "PollVoteRequired":
                        raise NotVoted("NotVoted") from exc
                    raise
                for vote in page.votes:
                    looked_at += 1
                    source = vote.source
                    if source.chat_id not in verdicts:
                        verdicts[source.chat_id] = _name_hidden(access, by_number, source)
                    if verdicts[source.chat_id]:
                        hidden += 1
                    else:
                        named.append(vote)
                if not page.next_offset or not page.votes:
                    break
                offset = page.next_offset
            lines.append(
                OptionVoters(
                    option.text,
                    option.votes,
                    tuple(named),
                    hidden,
                    max(0, option.votes - len(named) - hidden),
                )
            )
    return PollVotersResult(target, message, facts.question, facts.total, tuple(lines))


# --- Spec 023: attachment text ---------------------------------------------------------------

_BIG_NUMBER = 10**100  # any whole number above 0 is valid input; one that cannot exist is "missing"


@dataclass(frozen=True)
class AttachmentQuery:
    """The checked request: the different message numbers, newest (highest) first, and `start`."""

    numbers: tuple[int, ...]
    start: int | None


def validate_attachment_request(
    messages: list[int | float] | None, start: int | float | None
) -> AttachmentQuery:
    """Checked before any connection, in the order of functional 2.1: the message numbers (1 to
    3 as given, each a whole number above 0), then the start position, then that a start position
    comes with exactly one different message number."""
    if not messages or len(messages) > attachments.MAX_MESSAGES:
        raise InvalidInput(errors.GIVE_MESSAGE_NUMBERS)
    numbers = {
        _whole_count(value, 1, _BIG_NUMBER, errors.GIVE_MESSAGE_NUMBERS) for value in messages
    }
    first: int | None = None
    if start is not None:
        first = _whole_count(start, 1, _BIG_NUMBER, errors.START_NOT_WHOLE)
        if len(numbers) != 1:
            raise InvalidInput(errors.START_ONE_MESSAGE)
    return AttachmentQuery(tuple(sorted(numbers, reverse=True)), first)


@dataclass(frozen=True)
class AttachmentPart:
    """The text of one file as shown: one window of it."""

    kind: attachments.Kind
    size: int  # bytes
    pages: int | None
    text: str
    first: int
    last: int
    total: int
    more: bool
    empty: tuple[tuple[int, int], ...] = ()  # pages with no text (PDF)
    empty_more: int = 0


@dataclass(frozen=True)
class AttachmentItem:
    """One found message: either `part` (the text) or `notice` (one line in its place)."""

    message: MessageInfo
    part: AttachmentPart | None = None
    notice: str | None = None


@dataclass(frozen=True)
class AttachmentResult:
    """`items` newest first; `missing`: the numbers that do not exist, highest first."""

    items: tuple[AttachmentItem, ...]
    missing: tuple[int, ...]


type Extractor = Callable[
    [attachments.Kind, bytes, int, float], Awaitable[attachment_extract.Extracted]
]

_EXTRACT_NOTICES: tuple[tuple[type[Exception], str], ...] = (
    (attachment_extract.NoText, errors.NO_TEXT),  # DOCX; a PDF has its own line
    (attachment_extract.PasswordProtected, errors.PASSWORD),
    (attachment_extract.Damaged, errors.COULD_NOT_READ),
    (attachment_extract.TooBigOpened, errors.TOO_BIG_OPENED),
    (attachment_extract.NoLimits, errors.NOT_OPENED_NO_LIMITS),
)


def _extract_notice(kind: attachments.Kind, error: Exception) -> str:
    """The line for a file that could not be read; "no text" differs for XLSX and PPTX, because
    the PDF and DOCX line names a PDF and a scan (spec 035)."""
    if isinstance(error, attachment_extract.NoText) and kind in ("xlsx", "pptx"):
        return errors.NO_TEXT_OFFICE
    if isinstance(error, attachment_extract.NoText) and kind == "pdf":
        return errors.NO_TEXT_PDF
    return next(text for type_, text in _EXTRACT_NOTICES if isinstance(error, type_))


async def _read_file(
    kind: attachments.Kind,
    data: bytes,
    start: int,
    extractor: Extractor | None,
    remaining: float,
) -> attachment_extract.Extracted:
    """The text of the bytes. Plain text is decoded here, off the event loop; the other kinds go
    to the `extractor`, by default the child process (`attachment_child.run_in_child`); a
    `TimeoutError` at its deadline is for the caller (the time notice comes with the budget)."""
    if kind == "text":
        async with asyncio.timeout(remaining):
            return await asyncio.to_thread(attachment_extract.extract, kind, data)
    return await (extractor or attachment_child.run_in_child)(kind, data, start, remaining)


def _window_of(extracted: attachment_extract.Extracted, start: int) -> attachments.Window | None:
    """The window of an extraction: cut here from the whole text, or already cut by the child
    (its `text` starts at `start`)."""
    if extracted.total is None:
        return attachments.take_window(extracted.text, start)
    if start > extracted.total:
        return None
    last = start - 1 + len(extracted.text)
    return attachments.Window(extracted.text, start, last, extracted.total, last < extracted.total)


async def _message_facts(
    ctx: Context,
    waiter: FloodWaiter,
    chat: str | int,
    readable: Readable,
    numbers: tuple[int, ...],
    missing: list[int],
) -> dict[int, AttachmentFacts]:
    """The facts of every message before any download: numbers with no message go to `missing`;
    a message of an excluded topic refuses the whole call."""
    found: dict[int, AttachmentFacts] = {}
    for number in numbers:
        facts = None
        if number <= MAX_MESSAGE_NUMBER:
            facts = await _reader_call(
                chat,
                waiter,
                functools.partial(ctx.client.attachment_facts, readable, message=number),
            )
        if facts is None:
            missing.append(number)
            continue
        if not readable.allows(facts.message):  # before any download or notice
            raise TopicExcluded("TopicExcluded")
        found[number] = facts
    return found


class _Reading[T]:
    """One background task that reads the downloaded files one at a time, in the order given,
    while the next download goes on (spec 064)."""

    def __init__(self, read: Callable[[T], Awaitable[None]]) -> None:
        self._read = read
        self._queue: asyncio.Queue[T | None] = asyncio.Queue()
        self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        while (item := await self._queue.get()) is not None:
            await self._read(item)
            del item  # the file is not held while the next one is awaited

    def put(self, item: T) -> None:
        self._queue.put_nowait(item)

    async def during[R](self, download: Coroutine[Any, Any, R]) -> R:
        """The result of `download`. If the reading fails meanwhile, the download is stopped
        and that error is raised."""
        job = asyncio.create_task(download)
        try:
            await asyncio.wait({job, self._task}, return_when=asyncio.FIRST_COMPLETED)
            if not job.done():
                self._task.result()  # it ends early only with an error
            return await job
        finally:
            await _stopped(job)

    async def finish(self) -> None:
        """Wait until everything given was read; raises what the reading raised."""
        self._queue.put_nowait(None)
        # Not `await self._task`: a cancel would reach it again while it cleans up.
        await asyncio.wait({self._task})
        self._task.result()

    async def stop(self) -> None:
        await _stopped(self._task)


async def _stopped(task: asyncio.Task[Any]) -> None:
    """Cancel `task` if it still runs and wait for its end. It is cancelled once, so its own
    clean-up (the end of a helper process) can finish, also in a cancelled anyio scope."""
    if not task.done():
        task.cancel()
        with anyio.CancelScope(shield=True):
            await asyncio.wait({task})
    if not task.cancelled():
        task.exception()  # seen: the caller raises its own error


@contextlib.asynccontextmanager
async def _reading[T](read: Callable[[T], Awaitable[None]]) -> AsyncIterator[_Reading[T]]:
    """A `_Reading` for the body. After the body, everything given is read; after an error of
    the body or of the reading, no task is left."""
    reading = _Reading(read)
    try:
        yield reading
        await reading.finish()
    finally:
        await reading.stop()


async def attachment_text(
    chat: str | int,
    messages: list[int | float] | None,
    start: int | float | None,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    note: ChatNote | None = None,
    *,
    extractor: Extractor | None = None,
    clock: Callable[[], float] = time.monotonic,
    budget: float = attachments.ATTACHMENT_BUDGET,
) -> AttachmentResult:
    """The text of the files attached to 1 to 3 messages of a chat that is not excluded and not
    closed (functional 2.1 to 2.3). The numbers and `start` are checked before any connection;
    the access check comes before any request for a message. The facts of every message come
    first: a message of an excluded topic refuses the whole call before any download. A file is
    fetched only when `classify` says it is readable.

    The files are downloaded one after another and read in a background task, which starts
    with the first file; after the last download the connection and its lock are released and
    the reading goes on (spec 064). The files are held in memory only, each until it was read.
    `budget` covers downloads and reading together."""
    query = validate_attachment_request(messages, start)
    missing: list[int] = []
    outcomes: dict[int, AttachmentItem] = {}
    found: dict[int, AttachmentFacts] = {}
    started: float | None = None
    waited_at_start = 0.0

    def remaining() -> float:
        """Seconds left of the budget: time spent, not counting the waits Telegram asked. Never
        more than the budget: during a wait the whole wait is counted already."""
        assert started is not None  # noqa: S101 - set before the first fetch
        return min(budget, budget - (clock() - started - (waiter.waited - waited_at_start)))

    async def read(item: tuple[int, attachments.Kind, bytes]) -> None:
        number, kind, data = item
        facts = found[number]
        if remaining() <= 0:
            outcomes[number] = AttachmentItem(facts.message, notice=errors.NOT_READ_TIME)
            return
        try:
            extracted = await _read_file(kind, data, query.start or 1, extractor, remaining())
        except TimeoutError:
            outcomes[number] = AttachmentItem(facts.message, notice=errors.NOT_READ_TIME)
            return
        except (
            attachment_extract.NoText,
            attachment_extract.PasswordProtected,
            attachment_extract.Damaged,
            attachment_extract.TooBigOpened,
            attachment_extract.NoLimits,
        ) as exc:
            outcomes[number] = AttachmentItem(facts.message, notice=_extract_notice(kind, exc))
            return
        window = _window_of(extracted, query.start or 1)
        if window is None:
            total = len(extracted.text) if extracted.total is None else extracted.total
            notice = errors.start_after_end(total)
            outcomes[number] = AttachmentItem(facts.message, notice=notice)
            return
        size = facts.size if facts.size is not None else len(data)
        part = AttachmentPart(
            kind,
            size,
            extracted.pages,
            window.shown,
            window.first,
            window.last,
            window.total,
            window.more,
            extracted.empty,
            extracted.empty_more,
        )
        outcomes[number] = AttachmentItem(facts.message, part=part)

    async with (
        _reading(read) as reading,
        call_context(client_factory, waiter, exclusion_path, cache) as ctx,
    ):
        target = await resolve_chat(ctx, waiter, chat)
        if note is not None:
            note.chat = target.chat_id
        ctx = current(ctx)
        readable = ctx.access.check(target)
        found.update(await _message_facts(ctx, waiter, chat, readable, query.numbers, missing))
        for number, facts in found.items():
            verdict = attachments.classify(facts, target.protected)
            if isinstance(verdict, attachments.Notice):
                outcomes[number] = AttachmentItem(facts.message, notice=verdict.text)
                continue
            if started is None:
                started, waited_at_start = clock(), waiter.waited
            if remaining() <= 0:
                outcomes[number] = AttachmentItem(facts.message, notice=errors.NOT_READ_TIME)
                continue

            async def attempt(number: int = number) -> bytes | None:
                async with asyncio.timeout(remaining()):
                    return await ctx.client.fetch_file(
                        readable, message=number, max_bytes=attachments.MAX_FILE_BYTES
                    )

            try:
                data = await reading.during(_reader_call(chat, waiter, attempt))
            except TimeoutError:
                outcomes[number] = AttachmentItem(facts.message, notice=errors.NOT_READ_TIME)
                continue
            except (SignInInvalid, LongWait):
                raise
            except TgError:
                notice = errors.FILE_NOT_DELIVERED
                outcomes[number] = AttachmentItem(facts.message, notice=notice)
                continue
            if data is None:  # larger than Telegram said
                outcomes[number] = AttachmentItem(facts.message, notice=errors.TOO_BIG)
                continue
            reading.put((number, verdict.kind, data))
            del data  # the queue alone holds it, so it is freed once read
        by_number = {c.chat_id: c for c in ctx.chats}
        order = [n for n in query.numbers if n in found]
        hidden = hide_excluded_names(
            ctx.access, by_number, target.chat_id, [found[n].message for n in order]
        )
    items = tuple(
        replace(outcomes[n], message=message) for n, message in zip(order, hidden, strict=True)
    )
    return AttachmentResult(items, tuple(missing))


# --- Spec 044: voice text ----------------------------------------------------------------------


@dataclass(frozen=True)
class TrackText:
    """One sound track read for "all" (spec 049): like `VoiceItem`."""

    number: int
    text: str | None = None
    notice: str | None = None
    gaps: bool = False
    go_on: str | None = None


@dataclass(frozen=True)
class VoiceItem:
    """One found message: `text` (the words, may be partial), `notice` (a line in their place or
    after a partial text), or both. Of an audio file with several sound tracks (spec 049):
    `asked`, what the file states about them, when none was chosen; `track`, (number, count)
    of the chosen one; or `tracks`, the texts of all, and `count`."""

    message: MessageInfo
    text: str | None = None
    notice: str | None = None
    gaps: bool = False  # a damaged part of the sound was left out
    go_on: str | None = None  # the last line: which part was read and how to get the rest
    asked: voice.Tracks | None = None
    track: tuple[int, int] | None = None
    tracks: tuple[TrackText, ...] = ()
    count: int = 0


@dataclass(frozen=True)
class VoiceResult:
    """`items` newest first; `missing`: the numbers that do not exist, highest first."""

    items: tuple[VoiceItem, ...]
    missing: tuple[int, ...]


def _fitting(heard: voice.Heard, limit: int) -> tuple[str, float | None]:
    """The text in at most `limit` characters, cut between two pieces, and the second of the
    part up to which it goes; `None` when all of it fits."""
    text = voice.clean(heard.text)
    if len(text) <= limit:
        return text, None
    taken: list[str] = []
    end, size = 0.0, -1
    for until, raw in heard.pieces:
        piece = voice.clean(raw)
        size += len(piece) + 1 if piece else 0
        if size > limit:
            if not taken:  # one piece alone is longer: only an engine gone wrong does that
                return voice.shorten(piece, limit), until
            break
        if piece:
            taken.append(piece)
        end = until
    return "\n".join(taken), end


def _late(start: int, track: int | str | None) -> str:
    """The line for a message with no time left. After a `start`, a plain repeat would give
    the first part again, so the line names what to repeat."""
    if not start:
        return errors.NOT_READ_TIME
    return errors.not_read_again(voice.clock_words(start), track)


def _late_track(start: int) -> str:
    if not start:
        return errors.TRACK_NOT_READ_TIME
    return errors.track_not_read_again(voice.clock_words(start))


def _voice_item(
    message: MessageInfo,
    heard: voice.Heard,
    *,
    limit: int,
    start: int = 0,
    stated: float | None = None,
    track: int | None = None,
    ask_for: str = "message",
) -> VoiceItem:
    text, full_at = _fitting(heard, limit)
    if not heard.complete and full_at is None and int(start + heard.done) <= start:
        late = _late(start, track) if ask_for == "message" else _late_track(start)
        return VoiceItem(message, notice=late)
    why = None
    if full_at is not None:
        why, until, resume = errors.TEXT_FULL, start + full_at, start + full_at
    elif not heard.complete:
        why, until, resume = errors.TIME_OUT, start + heard.done, start + heard.done
    else:
        until, resume = start + heard.total, start + heard.resume
    if why is not None and int(resume) - voice.PART_OVERLAP > start:
        resume -= voice.PART_OVERLAP
    whole = None  # the length of the recording, if it is known
    if not heard.cut:
        whole = start + heard.total
    elif stated is not None and stated > start + voice.window(start)[1]:  # else it is false
        whole = stated
    # The sound that was read can end far before the stated length: damage, or the pauses a
    # recorder left out. Then the end of what was read is not said to be the end.
    short = (
        not heard.cut
        and heard.total > 0
        and stated is not None
        and stated - (start + heard.total) > voice.PART_SLACK
    )
    notice = go_on = None
    if start and heard.complete and not heard.total:
        far = stated is not None and stated - start > voice.PART_SLACK
        notice = errors.no_sound_at(
            voice.clock_words(start), voice.clock_words(stated) if far and stated else None
        )
    elif why is not None or heard.cut:
        following = max(int(resume), start + 1)
        go_on = errors.part_read(
            voice.clock_words(start),
            voice.clock_words(until),
            None if whole is None else voice.clock_words(whole),
            why,
            voice.clock_words(following) if following < voice.MAX_SECONDS else None,
            message.id,
            track,
        )
        if not text:
            notice = errors.NO_WORDS_PART
    else:
        if start and not short:
            go_on = errors.read_to_end(voice.clock_words(start), voice.clock_words(until))
        if not text:
            notice = errors.NO_WORDS_PART if start else errors.NO_WORDS
    if short:
        assert stated is not None  # noqa: S101 - part of `short`
        ends = voice.clock_words(start + heard.total)
        if go_on is None and start and why is None:
            go_on = errors.read_to_short_end(
                voice.clock_words(start), ends, voice.clock_words(stated)
            )
        else:
            said = errors.short_sound(ends, voice.clock_words(stated))
            go_on = said if go_on is None else f"{go_on} {said}"
    return VoiceItem(message, text or None, notice, heard.gaps, go_on)


def _engine_notice(failure: Exception) -> str:
    """The line for a failure of the speech engine on one message or track."""
    if isinstance(failure, voice.Unreadable):
        return errors.SOUND_NOT_READ
    if isinstance(failure, voice.TooMuchMemory):
        return errors.VOICE_TOO_MUCH_MEMORY
    if isinstance(failure, voice.NoLimits):
        return errors.VOICE_NO_LIMITS
    return errors.ENGINE_STOPPED


_ENGINE_FAILURES = (voice.Unreadable, voice.EngineStopped, voice.TooMuchMemory, voice.NoLimits)


def _how(video: bool, start: int) -> dict[str, Any]:
    """The words of `Session.read` that are only given when they say something."""
    how: dict[str, Any] = {"video": True} if video else {}
    if start:
        how["start"] = start
    return how


async def _all_tracks(
    message: MessageInfo,
    session: voice.Session,
    audio: bytes,
    count: int,
    remaining: Callable[[], float],
    video: bool,
    start: int,
    stated: float | None,
) -> VoiceItem:
    """The text of each sound track, one reading each. The file is sent to the engine anew
    for every track; the time of the call is shared."""
    read = min(count, voice.MAX_TRACKS)
    limit = min(voice.MAX_TEXT, voice.MAX_ALL_TEXT // read)
    texts: list[TrackText] = []
    for number in range(1, read + 1):
        if remaining() <= 0:
            texts.append(TrackText(number, notice=_late_track(start)))
            continue
        try:
            heard = await session.read(audio, remaining(), number, **_how(video, start))
        except _ENGINE_FAILURES as failure:
            texts.append(TrackText(number, notice=_engine_notice(failure)))
            continue
        if isinstance(heard, voice.Tracks):  # not the same count as a moment ago
            texts.append(TrackText(number, notice=errors.no_such_track(number, heard.count)))
            continue
        one = _voice_item(
            message,
            heard,
            limit=limit,
            start=start,
            stated=stated,
            track=number,
            ask_for="track",
        )
        texts.append(TrackText(number, one.text, one.notice, one.gaps, one.go_on))
    return VoiceItem(message, tracks=tuple(texts), count=count)


async def _read_sound(
    message: MessageInfo,
    session: voice.Session,
    audio: bytes,
    remaining: Callable[[], float],
    *,
    audio_file: bool,
    track: int | str | None,
    video: bool = False,
    start: int = 0,
    stated: float | None = None,
    limit: int = voice.MAX_TEXT,
) -> VoiceItem:
    """One fetched message. Only an audio file and a video are looked at for several sound
    tracks (a screen recorder can write the microphone and the computer on their own)."""
    look = None
    if audio_file or video:
        look = track if isinstance(track, int) else voice.ASK
    heard = await session.read(audio, remaining(), look, **_how(video, start))
    if isinstance(heard, voice.Heard):
        several = bool(look) and heard.tracks > 1
        item = _voice_item(
            message,
            heard,
            limit=limit,
            start=start,
            stated=stated,
            track=look if several else None,
        )
        if isinstance(look, int) and several:
            return replace(item, track=(look, heard.tracks))
        return item
    if isinstance(track, int):
        return VoiceItem(message, notice=errors.no_such_track(track, heard.count))
    if track is None:
        return VoiceItem(message, asked=heard)
    return await _all_tracks(message, session, audio, heard.count, remaining, video, start, stated)


def validate_voice_request(
    messages: list[int | float] | None, track: int | float | str | None
) -> tuple[AttachmentQuery, int | str | None]:
    """Checked before any connection: the message numbers as for attachment text, then the
    track: a whole number above 0 or "all", and with one different message number only."""
    query = validate_attachment_request(messages, None)
    if track is None:
        return query, None
    if isinstance(track, str):
        word = track.strip().lower()
        if word == "all":
            chosen: int | str = "all"
        elif word.isascii() and word.isdigit() and len(word) < 10 and int(word):
            chosen = int(word)
        else:
            raise InvalidInput(errors.VOICE_TRACK_WRONG)
    else:
        chosen = _whole_count(track, 1, _BIG_NUMBER, errors.VOICE_TRACK_WRONG)
    if len(query.numbers) != 1:
        raise InvalidInput(errors.VOICE_TRACK_ONE_MESSAGE)
    return query, chosen


def validate_voice_start(start: str | int | float | None, query: AttachmentQuery) -> int:
    """The second to read from: "m:ss" below `voice.MAX_SECONDS`, with one message number."""
    if start is None:
        return 0
    found = (
        re.fullmatch(r"(\d{1,2}):([0-5]\d)", start.strip(), re.ASCII)
        if (isinstance(start, str))
        else None
    )
    if found is None or int(found[1]) * 60 + int(found[2]) >= voice.MAX_SECONDS:
        raise InvalidInput(errors.VOICE_START_WRONG)
    if len(query.numbers) != 1:
        raise InvalidInput(errors.VOICE_START_ONE_MESSAGE)
    return int(found[1]) * 60 + int(found[2])


async def voice_text(
    chat: str | int,
    messages: list[int | float] | None,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    note: ChatNote | None = None,
    *,
    engine: voice.Engine,
    clock: Callable[[], float] = time.monotonic,
    budget: float = voice.VOICE_BUDGET,
    track: int | float | str | None = None,
    start: str | int | float | None = None,
) -> VoiceResult:
    """The words of 1 to 3 voice messages, round videos or audio files of a chat that is not
    excluded and not closed (spec 044, functional 2.2 to 2.4; spec 047). Order: the numbers,
    the chat and its access, the engine, the facts of every message (an excluded topic refuses
    the call before any fetch), then the recordings are fetched one after another, newest first,
    and recognised in a background task, which starts with the first one; after the last fetch
    the connection and its lock are released and the recognition goes on (spec 064). They are
    held in memory only, each until it was read. `budget` covers fetches and recognition
    together, and a recording with no time left is answered as not read."""
    query, chosen = validate_voice_request(messages, track)
    first = validate_voice_start(start, query)
    limit = voice.MAX_ONE_TEXT if len(query.numbers) == 1 else voice.MAX_TEXT
    missing: list[int] = []
    found: list[AttachmentFacts] = []
    outcomes: dict[int, VoiceItem] = {}  # by place in `found`
    session: voice.Session | None = None
    started: float | None = None
    waited_at_start = 0.0

    def remaining() -> float:
        """Seconds left of the budget: time spent, not counting the waits Telegram asked. Never
        more than the budget: during a wait the whole wait is counted already."""
        assert started is not None  # noqa: S101 - set before the first fetch
        return min(budget, budget - (clock() - started - (waiter.waited - waited_at_start)))

    async def read(item: tuple[int, bytes]) -> None:
        place, data = item
        facts = found[place]
        assert session is not None  # noqa: S101 - made before the first fetch
        if remaining() <= 0:
            outcomes[place] = VoiceItem(facts.message, notice=_late(first, chosen))
            return
        try:
            outcomes[place] = await _read_sound(
                facts.message,
                session,
                data,
                remaining,
                audio_file=facts.speech == "audio",
                video=facts.speech == "video",
                track=chosen,
                start=first,
                stated=facts.duration,
                limit=limit,
            )
        except TimeoutError:
            outcomes[place] = VoiceItem(facts.message, notice=_late(first, chosen))
        except _ENGINE_FAILURES as failure:
            outcomes[place] = VoiceItem(facts.message, notice=_engine_notice(failure))

    try:
        async with (
            _reading(read) as reading,
            call_context(client_factory, waiter, exclusion_path, cache) as ctx,
        ):
            target = await resolve_chat(ctx, waiter, chat)
            if note is not None:
                note.chat = target.chat_id
            ctx = current(ctx)
            readable = ctx.access.check(target)
            problem = engine.problem()
            if problem is not None:
                raise VoiceUnavailable(problem)
            for number in query.numbers:
                facts = None
                if number <= MAX_MESSAGE_NUMBER:
                    facts = await _reader_call(
                        chat,
                        waiter,
                        functools.partial(ctx.client.attachment_facts, readable, message=number),
                    )
                if facts is None:
                    missing.append(number)
                    continue
                if not readable.allows(facts.message):
                    raise TopicExcluded("TopicExcluded")
                found.append(facts)

            session = engine.session()
            for place, facts in enumerate(found):
                notice = voice.classify(facts, target.protected)
                # A voice message or round video has one sound track: no fetch for another.
                one_track = facts.speech not in ("audio", "video")
                if notice is None and one_track and isinstance(chosen, int) and chosen > 1:
                    notice = errors.no_such_track(chosen, 1)
                if notice is not None:
                    outcomes[place] = VoiceItem(facts.message, notice=notice)
                    continue
                if started is None:
                    started, waited_at_start = clock(), waiter.waited
                if remaining() <= 0:
                    outcomes[place] = VoiceItem(facts.message, notice=_late(first, chosen))
                    continue

                async def attempt(number: int = facts.message.id) -> bytes | None:
                    async with asyncio.timeout(remaining()):
                        return await ctx.client.fetch_file(
                            readable, message=number, max_bytes=voice.MAX_AUDIO_BYTES
                        )

                try:
                    data = await reading.during(_reader_call(chat, waiter, attempt))
                except TimeoutError:
                    notice = _late(first, chosen)
                except (SignInInvalid, LongWait):
                    raise
                except TgError:
                    notice = errors.FILE_NOT_DELIVERED
                else:
                    if data is not None:
                        reading.put((place, data))
                        del data  # the queue alone holds it, so it is freed once read
                        continue
                    notice = errors.VOICE_TOO_LARGE  # larger than Telegram said
                outcomes[place] = VoiceItem(facts.message, notice=notice)
            by_number = {c.chat_id: c for c in ctx.chats}
            hidden = hide_excluded_names(
                ctx.access, by_number, target.chat_id, [facts.message for facts in found]
            )
    finally:
        if session is not None:
            with anyio.CancelScope(shield=True):  # also a cancelled call waits for the helper
                await session.close()
    shown = tuple(replace(outcomes[place], message=message) for place, message in enumerate(hidden))
    return VoiceResult(shown, tuple(missing))


# --- Spec 050: view a picture ------------------------------------------------------------------


Reduced = Literal["file", "shared"]


@dataclass(frozen=True)
class PictureItem:
    """One found message: either `picture` or `notice` (one line in its place). `reduced`: a
    smaller copy is shown, because the file alone is too large ("file") or because the
    pictures of the answer share one limit ("shared")."""

    message: MessageInfo
    picture: pictures.Cleaned | None = None
    notice: str | None = None
    reduced: Reduced | None = None
    # A PDF (spec 066): its asked pages and count; `offer_pages`: no page was asked and the
    # file has more than one.
    pages: tuple[attachment_child.DrawnPage, ...] = ()
    total_pages: int | None = None
    offer_pages: bool = False
    # A video (spec 078): its stills and its length in seconds (0: not stated).
    stills: tuple[video.Still, ...] = ()
    length: float = 0.0


@dataclass(frozen=True)
class PictureResult:
    """`items` newest first; `missing`: the numbers that do not exist, highest first."""

    items: tuple[PictureItem, ...]
    missing: tuple[int, ...]


type PictureFetch = Callable[[str | None, int], Awaitable[bytes | None]]


async def _load_picture(facts: AttachmentFacts, share: int, fetch: PictureFetch) -> PictureItem:
    """The picture of one message in at most `share` bytes of the answer's limit.
    `fetch(size, cap)` downloads the file itself (`size` None) or one size Telegram offers of
    it, at most `cap` bytes. A picture or a copy that would fit an answer of its own, but not
    its share, is what the shared lines tell about."""
    assert facts.picture is not None  # noqa: S101 - `pictures.classify` saw it
    is_file = facts.picture.kind == "file"
    whole = pictures.MAX_ALL_BYTES
    shared = False  # something was passed over only because the pictures share the limit
    try:
        if is_file and (facts.size is None or facts.size <= pictures.MAX_FILE_DOWNLOAD):
            data = await fetch(None, pictures.MAX_FILE_DOWNLOAD)
            if data is not None:
                cleaned = pictures.clean(data)
                side = max(cleaned.width, cleaned.height)
                if len(cleaned.data) <= whole and side <= pictures.MAX_FILE_SIDE:
                    if len(cleaned.data) <= share:
                        return PictureItem(facts.message, cleaned)
                    shared = True
        for size in pictures.usable_sizes(facts.picture.sizes, whole):
            if size.size > share:
                shared = True
                continue
            data = await fetch(size.key, share)
            if data is None:  # larger than Telegram said
                shared = shared or share < whole
                continue
            cleaned = pictures.clean(data)
            if max(cleaned.width, cleaned.height) > pictures.MAX_PHOTO_SIDE:
                continue
            if len(cleaned.data) > share:
                shared = shared or len(cleaned.data) <= whole
                continue
            reduced: Reduced | None = "shared" if shared else "file" if is_file else None
            return PictureItem(facts.message, cleaned, reduced=reduced)
    except pictures.BadStructure:
        return PictureItem(facts.message, notice=errors.PICTURE_BAD_STRUCTURE)
    notice = errors.PICTURE_SHARED_NONE if shared else errors.PICTURE_TOO_LARGE
    return PictureItem(facts.message, notice=notice)


type Drawer = Callable[[bytes, tuple[int, ...], int, float], Awaitable[attachment_child.Drawn]]


def validate_pages(
    pages: list[int | float] | None, query: AttachmentQuery
) -> tuple[int, ...] | None:
    """The different page numbers in rising order, or `None` when none was asked. Checked before
    any connection: 1 to 3 as given, whole numbers above 0, with one message number."""
    if pages is None:
        return None
    if not pages or len(pages) > attachments.MAX_MESSAGES:
        raise InvalidInput(errors.GIVE_PAGE_NUMBERS)
    numbers = {_whole_count(value, 1, _BIG_NUMBER, errors.GIVE_PAGE_NUMBERS) for value in pages}
    if len(query.numbers) != 1:
        raise InvalidInput(errors.PAGES_ONE_MESSAGE)
    return tuple(sorted(numbers))


def validate_times(
    times: list[int | float] | None, query: AttachmentQuery, pages_asked: bool
) -> tuple[int, ...] | None:
    """The different times of a video in rising order, or `None` when none was asked. Checked
    before any connection: 1 to 6 as given, whole seconds from 0 to 7 days, with one message
    number and without pages."""
    if times is None:
        return None
    if pages_asked:
        raise InvalidInput(errors.TIMES_OR_PAGES)
    if not times or len(times) > video.MAX_STILLS:
        raise InvalidInput(errors.GIVE_TIMES)
    seconds = {_whole_count(value, 0, video.MAX_LENGTH, errors.GIVE_TIMES) for value in times}
    if len(query.numbers) != 1:
        raise InvalidInput(errors.TIMES_ONE_MESSAGE)
    return tuple(sorted(seconds))


type Stiller = Callable[[bytes, tuple[int, ...] | None, int, float], Awaitable[video.Clip]]


_VIDEO_WHY: dict[video.Why, str] = {
    "damaged": errors.VIDEO_NOT_READ,
    "codec": errors.VIDEO_FORMAT,
    "no_video": errors.VIDEO_NO_PICTURE,
    "huge": errors.VIDEO_PICTURE_HUGE,
}


def _video_verdict(
    facts: AttachmentFacts, chat_protected: bool, pages_asked: bool, asked_alone: bool
) -> str | None:
    """The line in place of a video, or `None` when it can be fetched."""
    if facts.protected or chat_protected:
        return errors.PROTECTED_MESSAGE
    if facts.timer:
        return errors.HAS_TIMER
    if pages_asked:
        return errors.PAGES_ONLY_PDF
    if not asked_alone:
        return errors.VIDEO_ALONE
    if facts.speech_size is not None and facts.speech_size > attachments.MAX_FILE_BYTES:
        return errors.VIDEO_TOO_LARGE
    return None


async def _load_stills(
    facts: AttachmentFacts,
    data: bytes,
    times: tuple[int, ...] | None,
    stiller: Stiller,
    remaining: Callable[[], float],
) -> PictureItem:
    """The stills of one fetched video, with the whole limit of an answer."""
    message = facts.message
    try:
        clip = await stiller(data, times, pictures.MAX_ALL_BYTES, remaining())
    except TimeoutError:
        return PictureItem(message, notice=errors.NOT_READ_TIME)
    except video.NotRead as exc:
        return PictureItem(message, notice=_VIDEO_WHY[exc.why])
    except attachment_child.Unsupported:
        return PictureItem(message, notice=errors.VIDEO_UNSUPPORTED)
    except attachment_extract.TooBigOpened:
        return PictureItem(message, notice=errors.VIDEO_TOO_MUCH_MEMORY)
    except attachment_extract.NoLimits:
        return PictureItem(message, notice=errors.NOT_OPENED_NO_LIMITS)
    return PictureItem(message, stills=clip.stills, length=clip.length)


def _is_pdf(facts: AttachmentFacts) -> bool:
    """A file whose name says PDF and that Telegram does not show as a photo or a picture."""
    return (
        facts.has_file
        and attachments.kind_for_name(facts.file_name) == "pdf"
        and (facts.picture is None or facts.picture.kind == "other")
    )


def _picture_verdict(facts: AttachmentFacts, chat_protected: bool, pages_asked: bool) -> str | None:
    """The line in place of the picture or the pages, or `None` when the file can be fetched.
    With `pages` only a PDF is read; its rules are those of `attachment_text`."""
    if not _is_pdf(facts):
        notice = pictures.classify(facts, chat_protected)
        if pages_asked and notice not in (errors.PROTECTED_MESSAGE, errors.HAS_TIMER):
            return errors.PAGES_ONLY_PDF
        return notice
    verdict = attachments.classify(facts, chat_protected)
    return verdict.text if isinstance(verdict, attachments.Notice) else None


async def _load_pages(
    facts: AttachmentFacts,
    pages: tuple[int, ...] | None,
    budget: int,
    fetch: PictureFetch,
    drawer: Drawer,
    remaining: Callable[[], float],
) -> PictureItem:
    """The asked pages of a PDF, the first one when none is asked, in at most `budget` bytes."""
    data = await fetch(None, attachments.MAX_FILE_BYTES)
    if data is None:  # larger than Telegram said
        return PictureItem(facts.message, notice=errors.TOO_BIG)
    try:
        drawn = await drawer(data, pages or (1,), budget, remaining())
    except attachment_child.Unsupported:
        return PictureItem(facts.message, notice=errors.PDF_PAGES_UNSUPPORTED)
    except (
        attachment_extract.PasswordProtected,
        attachment_extract.Damaged,
        attachment_extract.TooBigOpened,
        attachment_extract.NoLimits,
    ) as exc:
        return PictureItem(facts.message, notice=_extract_notice("pdf", exc))
    offer = pages is None and drawn.total > 1
    return PictureItem(facts.message, pages=drawn.pages, total_pages=drawn.total, offer_pages=offer)


async def view_picture(
    chat: str | int,
    messages: list[int | float] | None,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    note: ChatNote | None = None,
    *,
    pages: list[int | float] | None = None,
    drawer: Drawer | None = None,
    times: list[int | float] | None = None,
    stiller: Stiller | None = None,
    clock: Callable[[], float] = time.monotonic,
    budget: float = attachments.ATTACHMENT_BUDGET,
) -> PictureResult:
    """The pictures of 1 to 3 messages of a chat that is not excluded and not closed (spec 050),
    the pages of PDF files as pictures (spec 066) and the stills of one video (spec 078), which
    are made after the connection is released (specs 063 and 064).
    The order of checks is that of `attachment_text`: the numbers, the chat and its access, the
    facts of every message (an excluded topic refuses the call), and only then a download."""
    query = validate_attachment_request(messages, None)
    asked = validate_pages(pages, query)
    seconds = validate_times(times, query, asked is not None)
    missing: list[int] = []
    fetched: tuple[int, bytes] | None = None  # a video that waits for its stills
    async with call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        target = await resolve_chat(ctx, waiter, chat)
        if note is not None:
            note.chat = target.chat_id
        ctx = current(ctx)
        readable = ctx.access.check(target)
        found = await _message_facts(ctx, waiter, chat, readable, query.numbers, missing)
        if seconds is not None and any(
            not (f.video or f.protected or target.protected or f.timer) for f in found.values()
        ):
            raise InvalidInput(errors.TIMES_ONLY_VIDEO)
        alone = len(query.numbers) == 1
        notices = {
            n: _video_verdict(f, target.protected, asked is not None, alone)
            if f.video
            else _picture_verdict(f, target.protected, asked is not None)
            for n, f in found.items()
        }
        # Each picture and each asked page takes one share of the answer's limit.
        slots = {n: len(asked or (1,)) if _is_pdf(f) else 1 for n, f in found.items()}
        waiting_for = sum(slots[n] for n, notice in notices.items() if notice is None)
        left = pictures.MAX_ALL_BYTES
        outcomes: dict[int, PictureItem] = {}
        started: float | None = None
        waited_at_start = 0.0

        def remaining() -> float:
            """Seconds left of the budget: time spent, not counting the waits Telegram asked."""
            assert started is not None  # noqa: S101 - set before the first fetch
            return budget - (clock() - started - (waiter.waited - waited_at_start))

        for number, facts in found.items():
            notice = notices[number]
            if notice is not None:
                outcomes[number] = PictureItem(facts.message, notice=notice)
                continue
            share = pictures.share(left, waiting_for) * slots[number]
            waiting_for -= slots[number]
            if started is None:
                started, waited_at_start = clock(), waiter.waited
            if remaining() <= 0:
                outcomes[number] = PictureItem(facts.message, notice=errors.NOT_READ_TIME)
                continue

            async def fetch(size: str | None, cap: int, number: int = number) -> bytes | None:
                async def attempt() -> bytes | None:
                    async with asyncio.timeout(remaining()):
                        if size is None:
                            return await ctx.client.fetch_file(
                                readable, message=number, max_bytes=cap
                            )
                        return await ctx.client.fetch_picture(
                            readable, message=number, size=size, max_bytes=cap
                        )

                return await _reader_call(chat, waiter, attempt)

            try:
                if facts.video:
                    data = await fetch(None, attachments.MAX_FILE_BYTES)
                    if data is not None:
                        fetched = number, data
                        continue  # the stills are made after the connection is released
                    item = PictureItem(facts.message, notice=errors.VIDEO_TOO_LARGE)
                elif _is_pdf(facts):
                    item = await _load_pages(
                        facts,
                        asked,
                        share,
                        fetch,
                        drawer or attachment_child.draw_in_child,
                        remaining,
                    )
                else:
                    item = await _load_picture(facts, share, fetch)
            except TimeoutError:
                item = PictureItem(facts.message, notice=errors.NOT_READ_TIME)
            except (SignInInvalid, LongWait):
                raise
            except TgError:
                item = PictureItem(facts.message, notice=errors.FILE_NOT_DELIVERED)
            shown = [item.picture] + [page.picture for page in item.pages]
            left -= sum(len(picture.data) for picture in shown if picture is not None)
            outcomes[number] = item
        by_number = {c.chat_id: c for c in ctx.chats}
        order = [n for n in query.numbers if n in found]
        hidden = hide_excluded_names(
            ctx.access, by_number, target.chat_id, [found[n].message for n in order]
        )
    if fetched is not None:
        number, data = fetched
        outcomes[number] = await _load_stills(
            found[number], data, seconds, stiller or attachment_child.stills_in_child, remaining
        )
    items = tuple(
        replace(outcomes[n], message=message) for n, message in zip(order, hidden, strict=True)
    )
    return PictureResult(items, tuple(missing))
