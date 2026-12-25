"""`tg-reader dialogs`: the chat list with exclusions (tech spec 2.7).

Owner mode (stdin and stdout are terminals and `CLAUDECODE` is not set): every chat, excluded
ones marked "excluded", chats the review gate keeps closed marked "waiting". Any other program:
excluded and closed chats are left out, with no mark and no count. No sign-in step.
In owner mode each forum group line is followed by its topics (spec 018); a program sees none.
"""

import asyncio
import contextlib
import functools
from collections.abc import Callable
from pathlib import Path

from tg_reader import access, errors, secrets_store, service
from tg_reader.access import ExclusionList, OpenedList
from tg_reader.commands.stored_keys import remove_rejected_stored_keys
from tg_reader.errors import (
    ApiKeysRejected,
    KeychainSaveFailed,
    SignInInvalid,
    TgError,
    message_for,
)
from tg_reader.names import display_name
from tg_reader.secrets_store import Credentials
from tg_reader.service import Context
from tg_reader.telegram.models import ChatInfo, TopicInfo, TopicsCursor
from tg_reader.telegram.reader import TelegramPort, connect_client
from tg_reader.terminal import Terminal
from tg_reader.waits import FloodWaiter, Sleep

EXIT_OK = 0
EXIT_FAILED = 1

type ClientFactory = Callable[[Credentials], TelegramPort]

NO_NAME = "(no name)"
SEPARATOR = "  "
EXCLUDED_MARK = "excluded"
WAITING_MARK = "waiting"

# Spec 018: the topics of each forum group, owner's terminal only (tech spec 2.8).
TOPIC_INDENT = "    "
TOPICS_UNREADABLE = TOPIC_INDENT + "(topics cannot be read right now)"
MAX_TOPIC_PAGES = 10  # pages of 100 topics per group, as `list_topics` reads

type TopicLists = dict[int, tuple[TopicInfo, ...] | None]  # None: the request failed


def topic_line(topic: TopicInfo, *, excluded: bool = False) -> str:
    parts = [f"{TOPIC_INDENT}topic {topic.number}", display_name(topic.name) or NO_NAME]
    if excluded:
        parts.append(EXCLUDED_MARK)
    return SEPARATOR.join(parts)


async def _group_topics(
    client: TelegramPort, waiter: FloodWaiter, chat_id: int
) -> tuple[TopicInfo, ...] | None:
    """The live topics of one forum group by number, or `None` if Telegram refused."""
    found: list[TopicInfo] = []
    cursor: TopicsCursor | None = None
    try:
        for _ in range(MAX_TOPIC_PAGES):
            page = await waiter.call(functools.partial(client.forum_topics, chat_id, cursor=cursor))
            found.extend(page.topics)
            cursor = page.next
            if cursor is None:
                break
    except TgError:  # one group's failure keeps the command working; no Telegram text shown
        return None
    return tuple(sorted(found, key=lambda t: t.number))


def print_topics(
    chat: ChatInfo, topics: TopicLists, exclusions: ExclusionList, *, marks: bool
) -> None:
    if chat.chat_id not in topics:
        return
    listed = topics[chat.chat_id]
    if listed is None:
        print(TOPICS_UNREADABLE)
        return
    skipped = exclusions.topics.get(chat.chat_id, {}) if marks else {}
    for topic in listed:
        print(topic_line(topic, excluded=topic.number in skipped))


def format_line(chat: ChatInfo, *, excluded: bool = False, waiting: bool = False) -> str:
    parts = [str(chat.chat_id), str(chat.kind), display_name(chat.name) or NO_NAME]
    if chat.username:
        parts.append(f"@{chat.username}")
    if chat.archived:
        parts.append("archived")
    if excluded:
        parts.append(EXCLUDED_MARK)
    elif waiting:
        parts.append(WAITING_MARK)
    return SEPARATOR.join(parts)


def footer(shown: int, excluded: int = 0, waiting: int = 0) -> str:
    text = f"{shown} {'chat' if shown == 1 else 'chats'}"
    if excluded:
        text += f", {excluded} excluded"
    if waiting:
        text += f", {waiting} waiting"
    return text


async def _list(
    creds: Credentials,
    factory: ClientFactory,
    waiter: FloodWaiter,
    exclusions: ExclusionList,
    opened: OpenedList,
    record: Path | None,
    *,
    owner: bool,
    topics: TopicLists,
) -> Context | None:
    """The context, or `None` if the stored sign-in is no longer valid (text printed).
    In owner mode `topics` is filled with the topics of every forum group (spec 018)."""
    client = factory(creds)
    try:
        with service.clearing_ended_session(creds.session):
            ctx = await service.prepare(
                client,
                waiter,
                exclusions,
                tolerate_folders_failure=owner,
                opened=opened,
                record=record,
            )
            if owner:
                for chat in ctx.chats:
                    if chat.forum:
                        topics[chat.chat_id] = await _group_topics(client, waiter, chat.chat_id)
            return ctx
    except SignInInvalid:
        print(errors.SIGN_IN_INVALID)
        return None
    except KeychainSaveFailed as exc:
        if type(exc) is not KeychainSaveFailed:  # Windows: lost keys, a copy left, unchecked
            print(message_for(exc))
        else:
            print(errors.KEYCHAIN_FAILED_AFTER_SIGN_OUT)
        return None
    finally:
        with contextlib.suppress(TgError):  # must not hide the real outcome
            await client.disconnect()


def run(
    client_factory: ClientFactory = connect_client,
    sleep: Sleep = asyncio.sleep,
    *,
    exclusion_path: Path | None = None,
    owner_mode: Callable[[], bool] | None = None,
) -> int:
    try:
        creds = secrets_store.load()
    except secrets_store.STORE_ERRORS as exc:
        print(message_for(exc))
        return EXIT_FAILED
    if creds is None or creds.session is None:  # keys only = not signed in; no client, no network
        print(errors.NOT_SIGNED_IN)
        return EXIT_FAILED
    owner = (owner_mode or Terminal().is_owner_mode)()
    exclusions = service.load_exclusions(exclusion_path)
    missing = access.missing_text(exclusion_path)
    if missing is not None:  # a list file is missing: refuse in both modes, before any network
        print(missing)
        return EXIT_FAILED
    list_path = exclusion_path if exclusion_path is not None else access.default_path()
    opened = access.load_opened(access.opened_path(list_path))
    if not owner and exclusions.problem is not None:  # step 2 comes before any network call
        print(exclusions.problem.message)
        return EXIT_FAILED
    topics: TopicLists = {}
    try:
        # Ctrl-C is not described by the spec for this command: KeyboardInterrupt
        # propagates and cli.main exits 130 without a traceback (also during a wait).
        ctx = asyncio.run(
            _list(
                creds,
                client_factory,
                FloodWaiter(sleep),
                exclusions,
                opened,
                access.record_path(list_path),
                owner=owner,
                topics=topics,
            )
        )
    except ApiKeysRejected:
        remove_rejected_stored_keys(creds)
        return EXIT_FAILED
    except TgError as exc:  # texts come from the table; a long wait ends here
        print(message_for(exc))
        return EXIT_FAILED
    if ctx is None:
        return EXIT_FAILED
    gate = ctx.access.gate
    gate_problem = None if gate is None or gate.problem is None else gate.problem.message
    problem = service.problem_text(ctx) or gate_problem
    if owner:
        if ctx.access.problem is not None or gate_problem is not None:
            # a list mistake: the owner sees the text above every chat, without marks
            print(problem)
            for chat in ctx.chats:
                print(format_line(chat))
                print_topics(chat, topics, exclusions, marks=False)
            print(footer(len(ctx.chats)))
            return EXIT_OK
        if problem is not None:  # unreadable folders: the text, then the list as far as known
            print(problem)
        marked = [
            (chat, ctx.access.is_excluded(chat), ctx.access.is_closed(chat)) for chat in ctx.chats
        ]
        for chat, excluded, closed in marked:
            print(format_line(chat, excluded=excluded, waiting=closed))
            print_topics(chat, topics, exclusions, marks=True)
        print(
            footer(
                len(marked),
                sum(1 for _, excluded, _ in marked if excluded),
                sum(1 for _, excluded, closed in marked if closed and not excluded),
            )
        )
        return EXIT_OK
    if problem is not None:
        print(problem)
        return EXIT_FAILED
    shown = ctx.access.filter(ctx.chats)
    for chat in shown:
        print(format_line(chat))
    print(footer(len(shown)))
    return EXIT_OK
