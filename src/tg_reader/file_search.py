"""Finding words inside the files of one chat (spec 052, functional sections 3 and 4).

Which files are read and in what order, the limits of one call, the number to go on from, and
the text of the answer. Telegram is reached through `service`; the
text of a file is searched in the reader process. Nothing is stored.
"""

import asyncio
import datetime
import functools
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from pathlib import Path

from tg_reader import attachment_child, attachment_extract, attachments, errors, text_match
from tg_reader.access import Readable
from tg_reader.errors import (
    ApiKeysRejected,
    InvalidInput,
    LongWait,
    NotAnswering,
    Offline,
    SignInInvalid,
    TgError,
)
from tg_reader.formatting import INDENT, MAX_ANSWER, SEPARATOR, Answer, clean_text, header
from tg_reader.names import display_name
from tg_reader.service import (
    MAX_SCANNED,
    PAGE_SIZE,
    ChatListCache,
    ChatNote,
    ClientFactory,
    Context,
    call_context,
    current,
    hide_excluded_names,
    label_topics,
    reader_call,
    resolve_chat,
    resolve_sender,
    resolve_topic,
    validate_search_chat,
)
from tg_reader.telegram.models import (
    AttachmentFacts,
    ChatInfo,
    ChatKind,
    Content,
    MessageInfo,
    Paging,
    topic_of,
)
from tg_reader.waits import FloodWaiter

MAX_FILES = 20  # downloads of one call
MAX_TOTAL_BYTES = 50 * 1024 * 1024
MAX_HIT_FILES = 10
MAX_NAMED = 10  # files named in the "Not searched" line
FILE_BUDGET = 30.0  # seconds for one file, Telegram's waits not counted
CALL_BUDGET = 35.0  # spec 070: the turn of spec 063 ends before others give up (45 s)
MAX_SEARCH_PAGES = MAX_SCANNED // PAGE_SIZE
MAX_MESSAGE_NUMBER = 2_147_483_647
MAX_SHOWN_NAME = 120  # characters of a file name or label in the answer

NO_NAME = "(no name)"
TOO_LARGE = "too large"
TOO_SLOW = "too slow"
NOT_DELIVERED = "Telegram did not deliver it"
_NOTICE_REASONS = {
    errors.PROTECTED_MESSAGE: "saving is switched off",
    errors.HAS_TIMER: "it has a timer",
    errors.TOO_BIG: TOO_LARGE,
    errors.NO_FILE: "no file that can be read",
    errors.RICH_FILES_NOT_READ: "files of a post are not read",
}
_EXTRACT_REASONS: tuple[tuple[type[Exception], str], ...] = (
    (attachment_extract.NoText, "no text"),
    (attachment_extract.PasswordProtected, "protected by a password"),
    (attachment_extract.Damaged, "damaged or not of its type"),
    (attachment_extract.TooBigOpened, "too large once opened"),
    (attachment_extract.NoLimits, "not opened without safety limits"),
)
_EXTRACT_ERRORS = tuple(error for error, _ in _EXTRACT_REASONS)


type Searcher = Callable[
    [attachments.Kind, bytes, tuple[str, ...], float], Awaitable[attachment_extract.Searched]
]


@dataclass(frozen=True)
class FileHit:
    """A file that holds every word, or one of them with `any_word`: `total` is the length of
    its text, `words` the words that are there (only with `any_word`)."""

    message: MessageInfo
    passages: tuple[text_match.Passage, ...]
    total: int
    words: tuple[str, ...] = ()


@dataclass(frozen=True)
class NotSearched:
    number: int
    name: str | None
    reason: str


@dataclass(frozen=True)
class FileSearchResult:
    """`hits`: newest first. `older_than`: the number to go on from, `None` when the search
    reached the end. `wait`: how long Telegram asks to wait, when that ended the call.
    `cut`: the files of which only the start was searched."""

    words: tuple[str, ...]
    hits: tuple[FileHit, ...] = ()
    searched: int = 0
    not_searched: tuple[NotSearched, ...] = ()
    other_types: int = 0
    cut: tuple[int, ...] = ()
    older_than: int | None = None
    wait: str | None = None
    limited: bool = False  # a period, a sender or a topic
    offline: bool = False  # Telegram could not be reached, and that ended the call
    continued: bool = False  # `older_than` was given: earlier calls looked at newer files
    fixed_since: datetime.datetime | None = None  # the start, when `since_hours` was given
    any_word: bool = False  # one of the words was enough (spec 072)


def words_of(text: str, any_word: bool = False) -> tuple[str, ...]:
    try:
        return text_match.parse_words(text, any_word)
    except text_match.TooManyWords as exc:
        raise InvalidInput(errors.TOO_MANY_WORDS.format(count=text_match.MAX_WORDS)) from exc
    except text_match.WordTooLong as exc:
        raise InvalidInput(errors.WORD_TOO_LONG.format(count=text_match.MAX_WORD_CHARS)) from exc
    except text_match.NoWords as exc:
        raise InvalidInput(errors.GIVE_A_WORD) from exc


def cursor_of(older_than: int | float | None) -> int:
    """The `offset_id` of the first request: 0 without `older_than`."""
    if older_than is None:
        return 0
    endless = isinstance(older_than, float) and not math.isfinite(older_than)
    if (
        isinstance(older_than, bool)
        or endless
        or not older_than >= 1
        or older_than != int(older_than)
    ):
        raise InvalidInput(errors.OLDER_THAN_NOT_A_NUMBER)
    # A number that no message can have: everything is older.
    return int(older_than) if older_than <= MAX_MESSAGE_NUMBER else 0


class _Run:
    """The state of one call, file by file."""

    def __init__(
        self,
        ctx: Context,
        waiter: FloodWaiter,
        target: ChatInfo,
        readable: Readable,
        words: tuple[str, ...],
        *,
        topic: int | None,
        since: datetime.datetime | None,
        before: datetime.datetime | None,
        searcher: Searcher,
        clock: Callable[[], float],
        budget: float,
        file_budget: float,
    ) -> None:
        self.ctx, self.waiter, self.target, self.readable = ctx, waiter, target, readable
        self.words, self.topic, self.since, self.before = words, topic, since, before
        self.searcher, self.clock = searcher, clock
        self.budget, self.file_budget = budget, file_budget
        self.began, self.waited_at_start = clock(), waiter.waited
        self.hits: list[FileHit] = []
        self.not_searched: list[NotSearched] = []
        self.cut: list[int] = []
        self.searched = self.other_types = self.downloads = self.bytes = 0
        self.older_than: int | None = None
        self.wait: str | None = None
        self.offline = False
        self.passed = False  # a file that Telegram never delivered was passed

    def left(self) -> float:
        return self.budget - (
            self.clock() - self.began - (self.waiter.waited - self.waited_at_start)
        )

    async def pages(self, sender: int | None, offset_id: int) -> None:
        min_date = (
            None
            if self.since is None
            else (self.since - datetime.timedelta(seconds=1)).astimezone(datetime.UTC)
        )
        paging = Paging(offset_id)
        for number in range(MAX_SEARCH_PAGES):
            if number and self.left() <= 0:
                break
            try:
                page = await reader_call(
                    self.target.chat_id,
                    self.waiter,
                    lambda offset=offset_id: self.ctx.client.content_page(  # type: ignore[misc]
                        self.readable,
                        content=Content.FILES,
                        words=None,  # the words are never sent: they are matched here
                        sender=sender,
                        offset_id=offset,
                        min_date=min_date,
                        max_date=self.before,
                    ),
                )
            except LongWait as exc:
                self._stop_for_wait(exc, offset_id)
                return
            except Offline as exc:
                self._stop_offline(exc, offset_id)
                return
            for facts in page.facts:
                if not await self.handle(facts):
                    return
            following = paging.step(page.next_offset_id, page.received, page.total)
            if following is None:
                return
            offset_id = following
        self.older_than = offset_id

    def _stop_for_wait(self, exc: LongWait, older_than: int) -> None:
        if not self.searched:
            raise exc
        self.wait, self.older_than = exc.time_text, older_than

    def _stop_offline(self, exc: Offline, older_than: int) -> None:
        # After a passed file, the second in a row is answered: the next call gets further.
        if not self.searched and not (self.passed and isinstance(exc, NotAnswering)):
            raise exc
        self.offline, self.older_than = True, older_than

    def _skip(self, facts: AttachmentFacts, reason: str) -> None:
        self.not_searched.append(NotSearched(facts.message.id, facts.file_name, reason))

    async def handle(self, facts: AttachmentFacts) -> bool:
        """One file. False: the call ends before the next one."""
        message = facts.message
        if self.before is not None and message.date >= self.before:
            return True  # Telegram's `max_date` is inclusive; `before` is not
        if self.since is not None and message.date < self.since:
            return False  # newest first: nothing older is in the period
        if self.topic is not None and topic_of(self.readable.chat, message) != self.topic:
            return True
        if not self.readable.allows(message):  # never a file of an excluded topic
            return True
        # A file of a type that is never read is only counted, protected or timed too.
        if facts.has_file and attachments.kind_for_name(facts.file_name) is None:
            self.other_types += 1
            return True
        verdict = attachments.classify(facts, self.target.protected)
        if isinstance(verdict, attachments.Notice):
            self._skip(facts, _NOTICE_REASONS.get(verdict.text, NOT_DELIVERED))
            return True
        if (
            self.downloads >= MAX_FILES
            or len(self.hits) >= MAX_HIT_FILES
            or self.bytes >= MAX_TOTAL_BYTES
            or self.bytes + (facts.size or 0) > MAX_TOTAL_BYTES
            or (self.downloads and self.left() <= 0)
        ):
            self.older_than = message.id + 1
            return False
        return await self.read(facts, verdict.kind)

    async def read(self, facts: AttachmentFacts, kind: attachments.Kind) -> bool:
        number = facts.message.id
        # The first file of a call has its whole time, so that every call gets further.
        first = not self.downloads
        cut_by_call = not first and self.left() < self.file_budget
        began, waited = self.clock(), self.waiter.waited
        self.downloads += 1
        # Never more than what is left of the call, whatever size Telegram stated.
        cap = min(attachments.MAX_FILE_BYTES, MAX_TOTAL_BYTES - self.bytes)

        def remaining() -> float:
            own = self.file_budget - (self.clock() - began - (self.waiter.waited - waited))
            return own if first else min(own, self.left())

        async def fetch() -> bytes | None:
            async with asyncio.timeout(remaining()):
                return await self.ctx.client.fetch_file(
                    self.readable, message=number, max_bytes=cap
                )

        try:
            data = await reader_call(self.target.chat_id, self.waiter, fetch)
            self.bytes += cap if data is None else len(data)
            if data is None and cap < attachments.MAX_FILE_BYTES:  # the next call reads it
                self.older_than = number + 1
                return False
            if data is None:  # larger than Telegram said
                self._skip(facts, TOO_LARGE)
                return True
            found = await self.searcher(kind, data, self.words, remaining())
        except TimeoutError:
            if cut_by_call:
                self.older_than = number + 1
                return False
            self._skip(facts, TOO_SLOW)
        except (SignInInvalid, ApiKeysRejected):
            raise
        except Offline as exc:
            # One file that never comes must not stop every next call at the same place.
            if first and isinstance(exc, NotAnswering):
                self.passed = True
                self._skip(facts, errors.PASSED_IN_SEARCH)
                return True
            self._stop_offline(exc, number + 1)
            return False
        except LongWait as exc:
            self._stop_for_wait(exc, number + 1)
            return False
        except _EXTRACT_ERRORS as exc:
            self._skip(facts, next(r for e, r in _EXTRACT_REASONS if isinstance(exc, e)))
        except TgError:
            self._skip(facts, NOT_DELIVERED)
        else:
            self.searched += 1
            if found.total > text_match.MAX_SEARCHED:
                self.cut.append(number)
            if found.passages:
                words = tuple(self.words[number] for number in found.found)
                self.hits.append(FileHit(facts.message, found.passages, found.total, words))
        return True

    async def shown_hits(self) -> tuple[FileHit, ...]:
        """The hits with hidden names replaced and, in a forum group, the topic names."""
        by_number = {chat.chat_id: chat for chat in self.ctx.chats}
        messages = hide_excluded_names(
            self.ctx.access, by_number, self.target.chat_id, (h.message for h in self.hits)
        )
        try:
            messages = await label_topics(self.ctx, self.waiter, self.target, messages)
        except Offline:  # the found files are worth more than their topics' names
            messages = await label_topics(self.ctx, self.waiter, self.target, messages, named=False)
        return tuple(replace(h, message=m) for h, m in zip(self.hits, messages, strict=True))


async def search_in_files(
    chat: str | int,
    words: str,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    note: ChatNote | None = None,
    *,
    sender: str | int | None = None,
    topic: str | int | None = None,
    since_hours: int | None = None,
    since: str | None = None,
    before: str | None = None,
    older_than: int | float | None = None,
    any_word: bool = False,
    searcher: Searcher | None = None,
    clock: Callable[[], float] = time.monotonic,
    now: datetime.datetime | None = None,
    budget: float = CALL_BUDGET,
    file_budget: float = FILE_BUDGET,
) -> FileSearchResult:
    """The documents of one chat, newest first, that hold every one of `words`, or one of them
    with `any_word`. The inputs are checked before any connection, and every refusal comes
    before any file is downloaded."""
    wanted = words_of(words, any_word)
    offset_id = cursor_of(older_than)
    continued = older_than is not None
    now = now or datetime.datetime.now(datetime.UTC)
    query = validate_search_chat(None, since_hours, since, before, now, sender, "files")
    async with call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        target = await resolve_chat(ctx, waiter, chat)
        if note is not None:
            note.chat = target.chat_id
        ctx = current(ctx)
        readable = ctx.access.check(target)
        if target.protected:
            raise InvalidInput(errors.PROTECTED_CHAT_FILES)
        number = None if topic is None else await resolve_topic(ctx, waiter, readable, topic)
        sender_number: int | None = None
        if query.sender_text is not None:
            sender_number = (
                await resolve_sender(ctx, waiter, query.sender_text, allow_owner=True)
            ).chat_id
            ctx = current(ctx)
        limited = (
            query.start is not None
            or query.before_at is not None
            or query.sender_text is not None
            or number is not None
        )
        if (
            (query.start is not None and query.start > now)
            or (
                query.start is not None
                and query.before_at is not None
                and query.before_at <= query.start
            )
            or (query.sender_text is not None and target.kind is ChatKind.CHANNEL)
        ):
            # Nothing can match.
            return FileSearchResult(wanted, limited=limited, continued=continued, any_word=any_word)
        run = _Run(
            ctx,
            waiter,
            target,
            readable,
            wanted,
            topic=number,
            since=query.start,
            before=query.before_at,
            searcher=searcher
            or functools.partial(attachment_child.search_in_child, any_word=any_word),
            clock=clock,
            budget=budget,
            file_budget=file_budget,
        )
        await run.pages(sender_number, offset_id)
        hits = await run.shown_hits()
    return FileSearchResult(
        wanted,
        hits,
        run.searched,
        tuple(run.not_searched),
        run.other_types,
        tuple(run.cut),
        run.older_than,
        run.wait,
        limited,
        run.offline,
        continued,
        None if since_hours is None else query.start,
        any_word,
    )


# --- the answer ------------------------------------------------------------------------------


def _short(text: str) -> str:
    """`text` with its middle cut out, so that its end (the type and the size) stays."""
    if len(text) <= MAX_SHOWN_NAME:
        return text
    return f"{text[:80]}...{text[-(MAX_SHOWN_NAME - 83) :]}"


def _hit_block(hit: FileHit) -> str:
    message = hit.message
    when = message.date.astimezone().strftime("%Y-%m-%d %H:%M")
    sender = display_name(message.sender_name) or NO_NAME
    lines = [
        f"#{message.id}{SEPARATOR}{when}{SEPARATOR}from {sender}{SEPARATOR}"
        f"{_short(display_name(message.media_label or ''))}"
    ]
    if message.topic is not None:
        name = display_name(message.topic.name or "") or None
        lines.append(INDENT + errors.topic_label(name, message.topic.number))
    if hit.words:
        lines.append(INDENT + errors.words_found(hit.words))
    for passage in hit.passages:
        lines.append(f"{INDENT}at character {passage.position}:")
        text = clean_text(passage.text)
        if passage.position > 1:
            text = "..." + text
        if passage.position - 1 + len(passage.text) < hit.total:
            text += "..."
        lines.extend(f"{INDENT * 2}{line}" for line in text.split("\n"))
    return "\n".join(lines)


def _counted(count: int) -> str:
    return "1 file" if count == 1 else f"{count} files"


def _closing_lines(result: FileSearchResult, older_than: int | None) -> list[str]:
    # A passed file first, so that it is named however many others there are.
    skipped = sorted(result.not_searched, key=lambda n: n.reason != errors.PASSED_IN_SEARCH)
    passed = any(n.reason == errors.PASSED_IN_SEARCH for n in skipped)
    end = ""
    if older_than is None and not passed:
        where = "with these limits" if result.limited else "of this chat"
        end = f" All files {where} were looked at."
    lines = [f"Searched {_counted(result.searched)}.{end}"]
    if result.not_searched:
        named = ", ".join(
            f"message {n.number} {_short(display_name(n.name or '')) or NO_NAME} ({n.reason})"
            for n in skipped[:MAX_NAMED]
        )
        more = len(result.not_searched) - MAX_NAMED
        lines.append(f"Not searched: {named}{f', and {more} more' if more > 0 else ''}.")
    if result.other_types:
        lines.append(f"Files of types that cannot be read: {result.other_types}.")
    lines.extend(
        f"Only the first {text_match.MAX_SEARCHED:,} characters of message {number} were searched."
        for number in result.cut
    )
    if result.offline:
        lines.append(errors.SEARCH_STOPPED_OFFLINE)
    if result.wait is not None:
        lines.append(f"Telegram asks to wait {result.wait}.")
    if older_than is not None:
        line = (
            f"Older files were not searched yet. To go on, ask again with older_than {older_than}."
        )
        if result.fixed_since is not None:
            line += f" {errors.use_since(result.fixed_since)}"
        lines.append(line)
    return lines


def search_in_files_answer(result: FileSearchResult) -> Answer:
    """The answer text, under `MAX_ANSWER` characters: hits that do not fit are left to the
    next part, and `older_than` then starts with the first of them. `shown` counts the files
    with a hit that are in the text."""
    nothing_seen = not (result.searched or result.not_searched or result.other_types)
    if nothing_seen and result.older_than is None:
        where = " with these limits" if result.limited else ""
        none = "No older files are left" if result.continued else "No files"
        return Answer(f"{none} in this chat{where}.", 0)
    searched_part = "in this part" if result.continued else "searched so far"
    blocks = [_hit_block(hit) for hit in result.hits]
    shown, older_than = len(blocks), result.older_than
    while True:
        if result.hits:
            lines = blocks[:shown]
        elif result.any_word:
            lines = [errors.none_of_words(result.words, f"file {searched_part}")]
        else:
            lines = [f'No file {searched_part} contains "{" ".join(result.words)}".']
        lines = [*lines, *_closing_lines(result, older_than)]
        if result.hits or result.not_searched:  # they hold Telegram text
            lines = [header(), *lines]
        text = "\n".join(lines)
        if len(text) < MAX_ANSWER or shown <= 1:
            return Answer(text, shown)
        shown -= 1
        older_than = result.hits[shown].message.id + 1
