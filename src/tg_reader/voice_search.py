"""Finding words inside the voice messages of one chat (spec 057, functional sections 3 and 4).

Which messages are listened to and in what order, and the text of the answer. Telegram is
reached through `service`, the sound is turned into text by the speech engine of `voice_text`,
and the words are matched here; they are never sent to Telegram. Nothing is written to disk.
"""

import asyncio
import contextlib
import datetime
import math
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path

from tg_reader import errors, text_match, voice
from tg_reader.access import Readable
from tg_reader.errors import (
    ApiKeysRejected,
    InvalidInput,
    LongWait,
    NotAnswering,
    NotSignedIn,
    Offline,
    SignInInvalid,
    TgError,
    Unanswered,
    VoiceUnavailable,
)
from tg_reader.file_search import cursor_of, words_of
from tg_reader.formatting import (
    INDENT,
    MAX_ANSWER,
    NO_NAME,
    SEPARATOR,
    Answer,
    clean_text,
    header,
)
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
from tg_reader.voice_cache import Transcript, VoiceTexts
from tg_reader.waits import FloodWaiter

CALL_BUDGET = 35.0  # seconds for download and listening, Telegram's waits not counted (spec 070)
FIRST_BUDGET = 60.0  # the first message of a call, so that every call gets further
MAX_LISTENED = 30  # messages downloaded and listened to in one call
MAX_TOTAL_BYTES = 50 * 1024 * 1024
MAX_HIT_MESSAGES = 10
TOO_SLOW = "it took too long"
TOO_LONG_HERE = "longer than 10 minutes; voice_text reads it in parts"
KEPT_TEXT = voice.MAX_KEPT_TEXT  # characters of one message the engine side keeps
MAX_SEARCH_PAGES = MAX_SCANNED // PAGE_SIZE
MADE_HERE = "Voice text was made on this computer and may contain errors."

_NOTICE_REASONS = {
    errors.VOICE_PROTECTED: "saving is switched off",
    errors.VOICE_TIMER: "it has a timer",
    errors.VOICE_TOO_LONG: "too long",
    errors.VOICE_TOO_LARGE: "too large",
}
_FAILURES = (voice.Unreadable, voice.EngineStopped, voice.TooMuchMemory)
_FAILURE_REASONS: tuple[tuple[type[Exception], str], ...] = (
    (voice.Unreadable, "sound not read"),
    (voice.TooMuchMemory, "too much memory"),
    (voice.EngineStopped, "engine stopped"),
)


@dataclass(frozen=True)
class Found:
    """A passage and the seconds of the recording that hold it."""

    passage: text_match.Passage
    start: float
    end: float


@dataclass(frozen=True)
class VoiceHit:
    """A message that holds every word, or one of them with `any_word`: `total` is the length
    of its text, `words` the words that are there (only with `any_word`)."""

    message: MessageInfo
    found: tuple[Found, ...]
    total: int
    words: tuple[str, ...] = ()


@dataclass(frozen=True)
class Skipped:
    number: int
    reason: str


@dataclass(frozen=True)
class VoiceSearchResult:
    """`hits`: newest first. `searched`: messages whose text was looked at, `seconds` of sound
    in all. `older_than`: the number to go on from, `None` when the search reached the end."""

    words: tuple[str, ...]
    hits: tuple[VoiceHit, ...] = ()
    searched: int = 0
    seconds: float = 0.0
    not_searched: tuple[Skipped, ...] = ()
    silent: int = 0  # messages with no words
    cut: tuple[int, ...] = ()  # only the first 10 minutes were searched
    gaps: tuple[int, ...] = ()  # a damaged part was not heard
    older_than: int | None = None
    limited: bool = False  # a period, a sender or a topic
    continued: bool = False  # `older_than` was given: earlier calls looked at newer messages
    partial: tuple[tuple[int, float], ...] = ()  # (message, second): searched only up to there
    wait: str | None = None  # how long Telegram asks to wait, when that ended the call
    offline: bool = False  # Telegram could not be reached, and that ended the call
    capped: tuple[int, ...] = ()  # the text was longer than is kept: only its start
    fixed_since: datetime.datetime | None = None  # the start, when `since_hours` was given
    any_word: bool = False  # one of the words was enough (spec 072)


def _text_of(
    pieces: tuple[tuple[float, str], ...],
) -> tuple[str, list[tuple[int, int, float, float]]]:
    """The text of the pieces as it is searched, and for each piece (first character, end
    character, first second, last second)."""
    texts: list[str] = []
    spans: list[tuple[int, int, float, float]] = []
    at, began = 0, 0.0
    for end, raw in pieces:
        text = voice.clean(raw)
        if text:
            texts.append(text)
            spans.append((at, at + len(text), began, end))
            at += len(text) + 1  # the line break between two pieces
        began = end
    return "\n".join(texts), spans


def _match(
    pieces: tuple[tuple[float, str], ...], words: tuple[str, ...], any_word: bool
) -> tuple[tuple[Found, ...], int, tuple[str, ...]]:
    """The passages with their times, the length of the text and, with `any_word`, the words
    that are there."""
    text, spans = _text_of(pieces)
    found: list[Found] = []
    there: tuple[str, ...] = ()
    if any_word:
        there, passages = text_match.find_any(text, words)
    else:
        passages = text_match.find(text, words)
    for passage in passages:
        first = passage.position - 1
        last = first + len(passage.text)
        inside = [span for span in spans if span[0] < last and span[1] > first]
        found.append(Found(passage, inside[0][2], inside[-1][3]))
    return tuple(found), len(text), there


class _Run:
    """The state of one call, message by message."""

    def __init__(
        self,
        ctx: Context,
        waiter: FloodWaiter,
        target: ChatInfo,
        readable: Readable,
        words: tuple[str, ...],
        engine: voice.Engine,
        texts: VoiceTexts,
        *,
        topic: int | None,
        since: datetime.datetime | None,
        before: datetime.datetime | None,
        clock: Callable[[], float],
        budget: float,
        first_budget: float,
        any_word: bool,
    ) -> None:
        self.ctx, self.waiter, self.target, self.readable = ctx, waiter, target, readable
        self.words, self.topic, self.since, self.before = words, topic, since, before
        self.engine, self.texts, self.clock, self.budget = engine, texts, clock, budget
        self.first_budget, self.any_word = first_budget, any_word
        self.session: voice.Session | None = None
        self.began, self.waited_at_start = clock(), waiter.waited
        self.hits: list[VoiceHit] = []
        self.not_searched: list[Skipped] = []
        self.cut: list[int] = []
        self.gaps: list[int] = []
        self.partial: list[tuple[int, float]] = []
        self.capped: list[int] = []
        self.searched = self.silent = self.listened = self.bytes = 0
        self.seconds = 0.0
        self.older_than: int | None = None
        self.wait: str | None = None
        self.offline = False
        self.passed = False  # a message that Telegram never delivered was passed

    def left(self) -> float:
        return self.budget - (
            self.clock() - self.began - (self.waiter.waited - self.waited_at_start)
        )

    async def close(self) -> None:
        if self.session is not None:
            await self.session.close()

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
                        content=Content.VOICE,
                        words=None,  # the words are never sent: they are matched here
                        sender=sender,
                        offset_id=offset,
                        min_date=min_date,
                        max_date=self.before,
                    ),
                )
            except (LongWait, Offline) as exc:
                self.stop(exc, offset_id)
                return
            for facts in page.facts:
                if not await self.handle(facts):
                    return
            following = paging.step(page.next_offset_id, page.received, page.total)
            if following is None:
                return
            offset_id = following
        self.older_than = offset_id

    def stop(self, exc: LongWait | Offline, older_than: int) -> None:
        """End the call and keep what was found; with nothing searched, the error of today,
        except after a passed message: then the second in a row is answered, so that the
        next call gets further."""
        if not self.searched and not (self.passed and isinstance(exc, NotAnswering)):
            raise exc
        if isinstance(exc, LongWait):
            self.wait = exc.time_text
        else:
            self.offline = True
        self.older_than = older_than

    async def handle(self, facts: AttachmentFacts) -> bool:
        """One message. False: the call ends before the next one."""
        message = facts.message
        if self.before is not None and message.date >= self.before:
            return True  # Telegram's `max_date` is inclusive; `before` is not
        if self.since is not None and message.date < self.since:
            return False  # newest first: nothing older is in the period
        if self.topic is not None and topic_of(self.readable.chat, message) != self.topic:
            return True
        if not self.readable.allows(message):  # never a message of an excluded topic
            return True
        if facts.speech is None and facts.timer:  # expired: Telegram dropped the recording
            self.not_searched.append(Skipped(message.id, _NOTICE_REASONS[errors.VOICE_TIMER]))
            return True
        if facts.speech not in ("voice", "round"):  # an audio file is not searched
            return True
        notice = voice.classify(facts, self.target.protected)
        if notice is not None:
            self.not_searched.append(Skipped(message.id, _NOTICE_REASONS[notice]))
            return True
        if facts.duration is not None and facts.duration > voice.PART_SECONDS:
            self.not_searched.append(Skipped(message.id, TOO_LONG_HERE))
            return True
        if len(self.hits) >= MAX_HIT_MESSAGES:
            self.older_than = message.id + 1
            return False
        kept = self.texts.get(self.key(facts))
        if kept is not None:  # heard before: no download, and no part of the limits
            self.look(message, kept.pieces, kept.total, kept.cut, kept.gaps)
            return True
        if (
            self.listened >= MAX_LISTENED
            or self.bytes >= MAX_TOTAL_BYTES
            or self.bytes + (facts.speech_size or 0) > MAX_TOTAL_BYTES
            or (self.listened and self.left() <= 0)
        ):
            self.older_than = message.id + 1
            return False
        return await self.listen(facts)

    def key(self, facts: AttachmentFacts) -> tuple[object, ...]:
        chat, number = self.target.chat_id, facts.message.id
        return chat, number, facts.duration, facts.speech_size

    async def listen(self, facts: AttachmentFacts) -> bool:
        """Download one message and turn it into text. False: the call ends here."""
        number = facts.message.id
        # The first message of a call has its own, longer time, so that every call gets further.
        first = not self.listened
        began, waited = self.clock(), self.waiter.waited
        self.listened += 1
        # Never more than what is left of the call, whatever size Telegram stated.
        cap = min(voice.MAX_AUDIO_BYTES, MAX_TOTAL_BYTES - self.bytes)

        def remaining() -> float:
            if not first:
                return self.left()
            return self.first_budget - (self.clock() - began - (self.waiter.waited - waited))

        async def fetch() -> bytes | None:
            async with asyncio.timeout(remaining()):
                return await self.ctx.client.fetch_file(
                    self.readable, message=number, max_bytes=cap
                )

        try:
            data = await reader_call(self.target.chat_id, self.waiter, fetch)
            self.bytes += cap if data is None else len(data)
            if data is None and cap < voice.MAX_AUDIO_BYTES:  # the next call reads it
                self.older_than = number + 1
                return False
            if data is None:  # larger than Telegram said
                self.not_searched.append(Skipped(number, "too large"))
                return True
            if self.session is None:
                self.session = self.engine.session()
            heard = await self.session.read(data, max(remaining(), 0))
        except TimeoutError:
            return self.too_slow(number, first)
        except _FAILURES as failure:
            reason = next(r for e, r in _FAILURE_REASONS if isinstance(failure, e))
            self.not_searched.append(Skipped(number, reason))
            return True
        except voice.NoLimits as exc:  # every message would fail
            raise VoiceUnavailable(errors.VOICE_SEARCH_NO_LIMITS) from exc
        except (SignInInvalid, ApiKeysRejected):
            raise
        except (LongWait, Offline) as exc:
            # One message that never comes must not stop every next call at the same place.
            if first and isinstance(exc, NotAnswering):
                self.passed = True
                self.not_searched.append(Skipped(number, errors.PASSED_IN_SEARCH))
                return True
            # The request limit (40 s) ends before the time of the call, so this is the same
            # rule as for a first message that is too slow (spec 069). The client is closed,
            # so the call ends here and the next one starts after this message.
            if first and isinstance(exc, Unanswered):
                self.not_searched.append(Skipped(number, TOO_SLOW))
                self.older_than = number
                return False
            self.stop(exc, number + 1)
            return False
        except TgError:
            self.not_searched.append(Skipped(number, "Telegram did not deliver it"))
            return True
        assert isinstance(heard, voice.Heard)  # noqa: S101 - no sound track was asked
        if not heard.complete:
            if not first or not heard.done:
                return self.too_slow(number, first)
            self.partial.append((number, heard.done))
        else:
            said = Transcript(heard.pieces, heard.total, heard.cut, heard.gaps)
            self.texts.put(self.key(facts), said)
        self.look(
            facts.message,
            heard.pieces,
            heard.total if heard.complete else heard.done,
            heard.cut,
            heard.gaps,
            heard.complete,
        )
        return True

    def too_slow(self, number: int, first: bool) -> bool:
        """The time ran out: a later message is left for the next call; a first one had the
        whole time, so it is named and passed."""
        if not first:
            self.older_than = number + 1
            return False
        self.not_searched.append(Skipped(number, TOO_SLOW))
        return True

    def look(
        self,
        message: MessageInfo,
        pieces: tuple[tuple[float, str], ...],
        heard: float,
        cut: bool,
        gaps: bool,
        complete: bool = True,
    ) -> None:
        """Search the text of one message; `heard`: the seconds of sound it was made of. A
        message stopped part way is not said to have no words or to be cut at 10 minutes."""
        self.searched += 1
        if sum(len(text) + 1 for _, text in pieces) >= KEPT_TEXT:
            self.capped.append(message.id)
        self.seconds += heard
        if cut and complete:
            self.cut.append(message.id)
        if gaps:
            self.gaps.append(message.id)
        found, length, there = _match(pieces, self.words, self.any_word)
        if not length and complete:
            self.silent += 1
        if found:
            self.hits.append(VoiceHit(message, found, length, there))

    async def shown_hits(self) -> tuple[VoiceHit, ...]:
        """The hits with hidden names replaced and, in a forum group, the topic names."""
        by_number = {chat.chat_id: chat for chat in self.ctx.chats}
        messages = hide_excluded_names(
            self.ctx.access, by_number, self.target.chat_id, (h.message for h in self.hits)
        )
        try:
            messages = await label_topics(self.ctx, self.waiter, self.target, messages)
        except Offline:  # the found messages are worth more than their topics' names
            messages = await label_topics(self.ctx, self.waiter, self.target, messages, named=False)
        return tuple(replace(h, message=m) for h, m in zip(self.hits, messages, strict=True))


@contextlib.contextmanager
def _forgetting(texts: VoiceTexts) -> Iterator[None]:
    """A sign-in that is gone or refused takes the kept text with it."""
    try:
        yield
    except (NotSignedIn, SignInInvalid, ApiKeysRejected):
        texts.clear()
        raise


async def search_in_voice(
    chat: str | int,
    words: str,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    note: ChatNote | None = None,
    *,
    engine: voice.Engine,
    sender: str | int | None = None,
    topic: str | int | None = None,
    since_hours: int | None = None,
    since: str | None = None,
    before: str | None = None,
    older_than: int | float | None = None,
    any_word: bool = False,
    clock: Callable[[], float] = time.monotonic,
    now: datetime.datetime | None = None,
    budget: float = CALL_BUDGET,
    first_budget: float = FIRST_BUDGET,
    texts: VoiceTexts | None = None,
) -> VoiceSearchResult:
    """The voice messages and round videos of one chat, newest first, that say every one of
    `words`, or one of them with `any_word`. The inputs are checked before any connection;
    every refusal, and the answer without a speech model, comes before any search."""
    wanted = words_of(words, any_word)
    offset_id = cursor_of(older_than)
    continued = older_than is not None
    now = now or datetime.datetime.now(datetime.UTC)
    query = validate_search_chat(None, since_hours, since, before, now, sender, "files")
    texts = VoiceTexts() if texts is None else texts
    with _forgetting(texts):
        async with call_context(client_factory, waiter, exclusion_path, cache) as ctx:
            texts.use(ctx.me.user_id)
            target = await resolve_chat(ctx, waiter, chat)
            if note is not None:
                note.chat = target.chat_id
            ctx = current(ctx)
            readable = ctx.access.check(target)
            if target.protected:
                raise InvalidInput(errors.PROTECTED_CHAT_VOICE)
            problem = engine.problem()
            if problem is not None:
                raise VoiceUnavailable(problem)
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
                return VoiceSearchResult(
                    wanted, limited=limited, continued=continued, any_word=any_word
                )
            run = _Run(
                ctx,
                waiter,
                target,
                readable,
                wanted,
                engine,
                texts,
                topic=number,
                since=query.start,
                before=query.before_at,
                clock=clock,
                budget=budget,
                first_budget=first_budget,
                any_word=any_word,
            )
            try:
                await run.pages(sender_number, offset_id)
            finally:
                await run.close()
            hits = await run.shown_hits()
    return VoiceSearchResult(
        wanted,
        hits,
        run.searched,
        run.seconds,
        tuple(run.not_searched),
        run.silent,
        tuple(run.cut),
        tuple(run.gaps),
        run.older_than,
        limited,
        continued,
        tuple(run.partial),
        run.wait,
        run.offline,
        tuple(run.capped),
        None if since_hours is None else query.start,
        any_word,
    )


# --- the answer ------------------------------------------------------------------------------

MAX_NAMED = 10  # messages named in one line


def _hit_block(hit: VoiceHit) -> str:
    message = hit.message
    when = message.date.astimezone().strftime("%Y-%m-%d %H:%M")
    sender = display_name(message.sender_name) or NO_NAME
    lines = [
        f"#{message.id}{SEPARATOR}{when}{SEPARATOR}from {sender}{SEPARATOR}"
        f"{display_name(message.media_label or '')}"
    ]
    if message.topic is not None:
        name = display_name(message.topic.name or "") or None
        lines.append(INDENT + errors.topic_label(name, message.topic.number))
    if hit.words:
        lines.append(INDENT + errors.words_found(hit.words))
    for found in hit.found:
        passage = found.passage
        lines.append(
            f"{INDENT}between {voice.clock_words(found.start)} and "
            f"{voice.clock_words(math.ceil(found.end))} of the recording:"
        )
        text = clean_text(passage.text)
        if passage.position > 1:
            text = "..." + text
        if passage.position - 1 + len(passage.text) < hit.total:
            text += "..."
        lines.extend(f"{INDENT * 2}{line}" for line in text.split("\n"))
    return "\n".join(lines)


def _numbers(numbers: tuple[int, ...]) -> str:
    """ "message 7", "messages 7, 5" or "messages 7, 5 and 3 more"."""
    named = ", ".join(str(number) for number in numbers[:MAX_NAMED])
    more = len(numbers) - MAX_NAMED
    word = "message" if len(numbers) == 1 else "messages"
    return f"{word} {named}{f' and {more} more' if more > 0 else ''}"


def _closing_lines(result: VoiceSearchResult, older_than: int | None) -> list[str]:
    counted = (
        "1 voice message or round video"
        if result.searched == 1
        else f"{result.searched} voice messages and round videos"
    )
    minutes = round(result.seconds / 60)
    sound = "less than 1 minute" if minutes < 1 else f"{minutes} minute{'s' if minutes > 1 else ''}"
    end = ""
    # Never "all" while something was not heard.
    unheard = result.not_searched or result.cut or result.gaps or result.partial or result.capped
    if older_than is None and not unheard:
        where = "with these limits" if result.limited else "of this chat"
        end = f" All voice messages {where} were looked at."
    # With nothing heard, the first line of the answer says so.
    lines = [f"Searched {counted} ({sound} of sound).{end}"] if result.searched else []
    if result.silent:
        had = "message had" if result.silent == 1 else "messages had"
        lines.append(f"{result.silent} {had} no words.")
    if result.not_searched:
        # A passed message first, so that it is named however many others there are.
        skipped = sorted(result.not_searched, key=lambda s: s.reason != errors.PASSED_IN_SEARCH)
        named = ", ".join(f"message {s.number} ({s.reason})" for s in skipped[:MAX_NAMED])
        more = len(result.not_searched) - MAX_NAMED
        lines.append(f"Not searched: {named}{f', and {more} more' if more > 0 else ''}.")
    lines.extend(
        f"Message {number} was searched only up to {voice.clock_words(done)}; "
        "voice_text reads all of it."
        for number, done in result.partial
    )
    if result.cut:
        lines.append(
            f"Only the first 10 minutes of {_numbers(result.cut)} were searched; "
            "voice_text reads the rest in parts."
        )
    if result.gaps:
        lines.append(f"Some of the sound of {_numbers(result.gaps)} could not be read.")
    if result.capped:
        lines.append(f"Only the start of the text of {_numbers(result.capped)} was searched.")
    if result.offline:
        lines.append(errors.SEARCH_STOPPED_OFFLINE)
    if result.wait is not None:
        lines.append(f"Telegram asks to wait {result.wait}.")
    if older_than is not None:
        line = (
            f"Older messages were not searched yet. To go on, ask again with older_than "
            f"{older_than}."
        )
        if result.fixed_since is not None:
            line += f" {errors.use_since(result.fixed_since)}"
        lines.append(line)
    return lines


def search_in_voice_answer(result: VoiceSearchResult) -> Answer:
    """The answer text, under `MAX_ANSWER` characters: hits that do not fit are left to the
    next part, and `older_than` then starts with the first of them. `shown` counts the messages
    with a hit that are in the text."""
    nothing_seen = not (result.searched or result.not_searched)
    if nothing_seen and result.older_than is None:
        where = " with these limits" if result.limited else ""
        none = "No older" if result.continued else "No"
        return Answer(f"{none} voice messages or round videos in this chat{where}.", 0)
    blocks = [_hit_block(hit) for hit in result.hits]
    shown, older_than = len(blocks), result.older_than
    searched_part = "in this part" if result.continued else "searched so far"
    while True:
        if result.hits:
            lines = [header(), *blocks[:shown], MADE_HERE]
        elif not result.searched:  # never "not found" for what was not heard
            lines = ["No voice message was searched."]
        else:
            if result.any_word:
                none = errors.none_of_words(result.words, f"voice message {searched_part}")
            else:
                none = f'No voice message {searched_part} contains "{" ".join(result.words)}".'
            lines = [f"{none} Speech recognition makes mistakes, so this is not proof."]
        lines += _closing_lines(result, older_than)
        text = "\n".join(lines)
        if len(text) < MAX_ANSWER or shown <= 1:
            return Answer(text, shown)
        shown -= 1
        older_than = result.hits[shown].message.id + 1
