"""Parts equal the whole: for every tool that goes on in parts, the parts, followed by the line
that each answer ends with, give every item of the generated data once: no loss, no repeat.

The data is generated from a seed, with equal times, excluded items between and at the edges of
the parts, and something new that happens between two calls. A tool with a paging input and
no row in `CASES` or `COVERED` fails.
"""

import ast
import dataclasses
import datetime
import io
import json
import random
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from default_access_world import lists
from fakes import FakeFile, FakeTelegram, FakeTopic
from recurring_world import build_fake, make_server, said, text_of_call

from tg_reader import secrets_store, voice, voice_child
from tg_reader.access import FolderRule
from tg_reader.secrets_store import Credentials
from tg_reader.server import build_server
from tg_reader.telegram.models import (
    AttachmentFacts,
    ChatInfo,
    ChatKind,
    GlobalPage,
    Hit,
    MessageInfo,
    PostHit,
    PostsCursor,
    PostsPage,
    ReactedMessage,
    ReactionEntry,
    SavedTag,
    ScheduledItem,
    SearchCursor,
    UnreadReactionsPage,
    UnreadState,
)

# The inputs that go on from an earlier answer, and how that answer writes them.
NEXT = {
    "before_message": r"(?:messages|replies) before (?:message )?(\d+)\.",
    "before": r"before (\d{4}-\d\d-\d\d \d\d:\d\d(?::\d\d)?)",
    "after_message": r"(?:after_message|next part after message) (\d+)",
    "next_part": r'(?:next_part|the next part with) "([^"]+)"',
    "continue_from": r'continue_from "([^"]+)"',
    "after_chat": r"after_chat (-?\d+)",
    "older_than": r"older_than (\d+)",
    "start": r'with start ([\d,]+) to read|start ([\d,]+) to read|and start "(\d+:\d\d)"',
}
SINCE_OF_DIGEST = r"after_chat -?\d+ and since (\S+?) for"
MAX_PARTS = 200

NOW = datetime.datetime.now(datetime.UTC).replace(microsecond=0)
BIG = ChatInfo(-1001111000009, ChatKind.SUPERGROUP, "Big Forum", "big_forum", False, forum=True)
SAVED = ChatInfo(7, ChatKind.SAVED_MESSAGES, "Test User", None, False)
EXCLUDED_TOPIC = 9
BY_TOPIC = f"topic: {BIG.chat_id} {EXCLUDED_TOPIC}\n"
HIDDEN_CHATS = tuple(
    ChatInfo(9000 + n, ChatKind.PERSON, f"Hidden {n}", None, False) for n in range(3)
)
BY_CHAT = "".join(f"{c.chat_id}\n" for c in HIDDEN_CHATS)


@dataclass
class World:
    fake: FakeTelegram
    expected: list[Any]  # what one full read would give
    excluded: str = ""
    move: Callable[[], None] = lambda: None  # happens between two calls
    moved: frozenset[Any] = frozenset()  # may be left out, when an answer says so
    engine: Any = None  # the speech engine; else the one of `make_server`


@dataclass(frozen=True)
class Case:
    tool: str
    args: dict[str, Any]
    goes_on: str
    world: Callable[[random.Random], World]
    found: Callable[[str], list[Any]]  # the items of one part
    split: bool = False  # a part may end inside an item: join the parts, then read the items


def _messages_in(text: str) -> list[int]:
    return [int(n) for n in re.findall(r"^#(\d+)\b", text, re.MULTILINE)]


def _chats_in(text: str) -> list[int]:
    return [int(n) for n in re.findall(r"^(-?\d+)  ", text, re.MULTILINE)]


def _digest_chats(text: str) -> list[int]:
    return [int(n) for n in re.findall(r"^In: .*\(chat (-?\d+)\)", text, re.MULTILINE)]


def _body_words(text: str) -> list[str]:
    return re.findall(r"item\d{4}", text)


def _text_of_the_file(text: str) -> list[str]:
    body = re.search(r"Attachment text \(characters [^)]*\):\n    (.*)", text)
    assert body is not None, text
    return [body[1]]


def _fake(*chats: ChatInfo) -> FakeTelegram:
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32, session="s"))
    fake = FakeTelegram()
    fake.dialogs = list(chats)
    return fake


def _dates(rng: random.Random, count: int, run: int = 3) -> list[datetime.datetime]:
    """`count` moments, newest first; up to `run` in a row share one second."""
    moments: list[datetime.datetime] = []
    when, left = NOW - datetime.timedelta(hours=1), 0
    for _ in range(count):
        if left == 0:
            when -= datetime.timedelta(seconds=rng.randrange(1, 40))
            left = rng.choice((1, 1, 2, run)) if run > 1 else 1
        left -= 1
        moments.append(when)
    return moments


def _history(rng: random.Random, chat: ChatInfo, count: int, run: int = 3) -> list[MessageInfo]:
    """Messages of `chat`, newest first; in the forum about a third is in the excluded topic."""
    rows = []
    for index, when in enumerate(_dates(rng, count, run)):
        number = count - index + 100
        topic = EXCLUDED_TOPIC if chat.forum and rng.random() < 0.3 else (5 if chat.forum else None)
        rows.append(
            dataclasses.replace(
                said(number, text=f"meet item{number:04}"), date=when, topic_id=topic
            )
        )
    return rows


def _shown(rows: list[MessageInfo]) -> list[int]:
    return [m.id for m in rows if m.topic_id != EXCLUDED_TOPIC]


def _newer(fake: FakeTelegram, chat: ChatInfo) -> Callable[[], None]:
    def add() -> None:
        first = fake.messages[chat.chat_id][0]
        fake.messages[chat.chat_id].insert(
            0, dataclasses.replace(first, id=first.id + 1, date=NOW, topic_id=None)
        )

    return add


def _one_chat(rng: random.Random, chat: ChatInfo = BIG) -> World:
    fake = _fake(chat)
    rows = _history(rng, chat, rng.randrange(70, 130))
    fake.messages[chat.chat_id] = list(rows)
    fake.topics[BIG.chat_id] = {1: FakeTopic("General"), 5: FakeTopic("Open"), 9: FakeTopic("Shut")}
    return World(fake, _shown(rows), BY_TOPIC, _newer(fake, chat))


def _long(rng: random.Random) -> World:
    """Long messages: a period is cut by the size of the answer, not by a count."""
    world = _one_chat(rng)
    pad = " word" * 150
    rows = world.fake.messages[BIG.chat_id]
    world.fake.messages[BIG.chat_id] = [dataclasses.replace(m, text=m.text + pad) for m in rows]
    # What arrives during the reading is inside the period, so a later part may hold it.
    world.moved = frozenset(range(rows[0].id + 1, rows[0].id + MAX_PARTS))
    return world


def _replies(rng: random.Random) -> World:
    world = _one_chat(rng)
    answered = said(1, text="the question")
    rows = [dataclasses.replace(m, reply_to=1) for m in world.fake.messages[BIG.chat_id]]
    world.fake.messages[BIG.chat_id] = [*rows, answered]
    return world


def _scheduled(rng: random.Random) -> World:
    fake = _fake(SAVED)
    count = rng.randrange(40, 90)
    when = _dates(rng, count)[::-1]
    fake.scheduled[SAVED.chat_id] = tuple(
        ScheduledItem(dataclasses.replace(said(n + 1), date=when[n])) for n in range(count)
    )

    def add() -> None:
        last = fake.scheduled[SAVED.chat_id][-1]
        newer = dataclasses.replace(last.message, id=last.message.id + 1000, date=NOW)
        fake.scheduled[SAVED.chat_id] += (ScheduledItem(newer),)

    return World(fake, list(range(1, count + 1)), move=add, moved=frozenset(range(1000, 10**6)))


def _saved(rng: random.Random, run: int = 1) -> World:
    fake = _fake(SAVED)
    rows = _history(rng, SAVED, rng.randrange(60, 120), run)
    fake.messages[SAVED.chat_id] = list(rows)
    fake.saved_tags = [SavedTag(key="e:⭐", emoji="⭐", title="Keep", count=len(rows))]
    fake.message_tags = {m.id: ("e:⭐",) for m in rows}
    return World(fake, [m.id for m in rows], move=_newer(fake, SAVED))


class _Global(FakeTelegram):
    """Telegram's search in all chats: pages of 20 hits, newest first, a cursor by place."""

    hits: tuple[Hit, ...] = ()

    async def search_global_page(self, words: str, **kwargs: Any) -> GlobalPage:
        await super().search_global_page(words, **kwargs)
        cursor, newest = kwargs["cursor"], kwargs["max_date"]
        start = 0 if cursor is None else cursor.offset_id
        found = [h for h in self.hits if newest is None or h.date <= newest]
        page = found[start : start + 20]
        end = start + len(page)
        more = end < len(found)
        return GlobalPage(tuple(page), SearchCursor(1, None, end) if more else None, not more)


def _search_all(rng: random.Random) -> World:
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32, session="s"))
    fake = _Global()
    chats = [ChatInfo(50 + n, ChatKind.PERSON, f"Person {n}", None, False) for n in range(4)]
    fake.dialogs = [*chats, *HIDDEN_CHATS]
    hits, expected = [], []
    for index, when in enumerate(_dates(rng, rng.randrange(60, 120))):
        chat = rng.choice(fake.dialogs)
        number = 1000 - index
        message = dataclasses.replace(said(number, text=f"meet item{number:04}"), date=when)
        hits.append(Hit(chat.chat_id, when, message))
        fake.messages.setdefault(chat.chat_id, []).append(message)
        if chat in chats:
            expected.append(number)
    fake.hits = tuple(hits)
    return World(fake, expected, BY_CHAT)


def _chats(rng: random.Random, count: int, kind: ChatKind = ChatKind.PERSON) -> list[ChatInfo]:
    """Chats with their last message, newest first; some share a second."""
    built = []
    for n, when in enumerate(_dates(rng, count)):
        number = 100 + n if kind is ChatKind.PERSON else -100 - n
        state = UnreadState(0, 0, False, when, False, False, last_id=2)
        built.append(ChatInfo(number, kind, f"Chat {n}", None, False, unread=state))
    return built


def _with_hidden(rng: random.Random, chats: list[ChatInfo]) -> list[ChatInfo]:
    mixed = list(chats)
    for hidden in HIDDEN_CHATS:
        at = rng.randrange(len(mixed))
        mixed.insert(at, dataclasses.replace(hidden, unread=mixed[at].unread))
    return mixed


def _bump(fake: FakeTelegram, chat: ChatInfo) -> Callable[[], None]:
    """`chat` gets a new message: it jumps to the top of the chat list."""

    def move() -> None:
        state = dataclasses.replace(chat.unread, last_date=NOW, last_id=9)  # type: ignore[type-var]
        rest = [c for c in fake.dialogs if c.chat_id != chat.chat_id]
        fake.dialogs = [dataclasses.replace(chat, unread=state), *rest]
        fake.messages[chat.chat_id] = [said(9), *fake.messages[chat.chat_id]]

    return move


def _chat_list(rng: random.Random, count: int) -> World:
    chats = _chats(rng, count)
    fake = _fake(*_with_hidden(rng, chats))
    for chat in (*chats, *HIDDEN_CHATS):
        when = chat.unread.last_date if chat.unread else NOW
        message = dataclasses.replace(said(2), date=when or NOW)
        fake.messages[chat.chat_id] = [message]
    last = chats[-1]  # not shown before the last part
    return World(
        fake, [c.chat_id for c in chats], BY_CHAT, _bump(fake, last), frozenset({last.chat_id})
    )


def _list_chats(rng: random.Random) -> World:
    return _chat_list(rng, rng.randrange(40, 90))


def _period(rng: random.Random) -> World:
    return _chat_list(rng, rng.randrange(210, 320))


def _folder(rng: random.Random) -> World:
    world = _chat_list(rng, rng.randrange(40, 70))
    ids = frozenset(c.chat_id for c in world.fake.dialogs)
    world.fake.folders = [FolderRule("Family", included_ids=ids)]
    world.moved = frozenset()  # the parts go by chat number: a new message moves nothing
    return world


class _Posts(FakeTelegram):
    """Telegram's search of public posts: pages of 20, newest first, a cursor by place."""

    posts: tuple[PostHit, ...] = ()

    async def search_posts_page(
        self, hashtag: str, *, cursor: PostsCursor | None, limit: int
    ) -> PostsPage:
        self._record("search_posts_page", hashtag, cursor, limit)
        start = 0 if cursor is None else cursor.offset_id
        page = self.posts[start : start + 20]
        end = start + len(page)
        following = PostsCursor(1, None, end) if end < len(self.posts) else None
        return PostsPage(tuple(page), following, following is None)


def _posts(rng: random.Random) -> World:
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32, session="s"))
    fake = _Posts()
    channels = [
        ChatInfo(-1001111000100 - n, ChatKind.CHANNEL, f"News {n}", f"news_{n}_test", False)
        for n in range(4)
    ]
    hidden = ChatInfo(-1001111000200, ChatKind.CHANNEL, "Shut", "shut_test", False)
    fake.dialogs = [*channels, hidden]
    posts, expected = [], []
    for index, when in enumerate(_dates(rng, rng.randrange(60, 110))):
        chat = rng.choice(fake.dialogs)
        number = 1000 - index
        message = dataclasses.replace(said(number, chat, f"meet item{number:04}"), date=when)
        posts.append(PostHit(chat, when, message))
        if chat is not hidden:
            expected.append(f"item{number:04}")
    fake.posts = tuple(posts)
    return World(fake, expected, f"{hidden.chat_id}\n")


def _documents(rng: random.Random, voice: bool) -> World:
    """A call reads at most 20 files or voice messages and shows 10 hits."""
    fake = _fake(BIG)
    fake.topics[BIG.chat_id] = {1: FakeTopic("General"), 5: FakeTopic("Open"), 9: FakeTopic("Shut")}
    rows = []
    for message in _history(rng, BIG, rng.randrange(30, 36) if voice else rng.randrange(18, 24)):
        label = "[voice message: 0:05]" if voice else f"[file: item{message.id:04}.txt]"
        message = dataclasses.replace(message, media_label=label, text="")
        key = (BIG.chat_id, message.id)
        content = f"deposit item{message.id:04}".encode()
        fake.facts[key] = AttachmentFacts(
            message,
            not voice,
            None if voice else f"item{message.id:04}.txt",
            len(content),
            False,
            False,
            speech="voice" if voice else None,
            duration=5 if voice else None,
            speech_size=len(content) if voice else None,
        )
        fake.files[key] = FakeFile(content)
        rows.append(message)
    fake.messages[BIG.chat_id] = rows
    return World(fake, _shown(rows), BY_TOPIC, _newer_document(fake))


def _newer_document(fake: FakeTelegram) -> Callable[[], None]:
    def add() -> None:
        first = fake.messages[BIG.chat_id][0]
        new = dataclasses.replace(first, id=first.id + 1, date=NOW, topic_id=None, media_label=None)
        fake.messages[BIG.chat_id].insert(0, new)

    return add


def _text_file(rng: random.Random) -> World:
    fake = _fake(BIG)
    fake.topics[BIG.chat_id] = {1: FakeTopic("General"), 5: FakeTopic("Open"), 9: FakeTopic("Shut")}
    marks = [f"item{n:04}" for n in range(rng.randrange(2000, 4000))]
    content = " ".join(marks).encode()
    message = dataclasses.replace(said(5), media_label="[file: long.txt]", topic_id=5)
    fake.messages[BIG.chat_id] = [message]
    key = (BIG.chat_id, 5)
    fake.facts[key] = AttachmentFacts(message, True, "long.txt", len(content), False, False)
    fake.files[key] = FakeFile(content)
    return World(fake, marks, BY_TOPIC)


class _Words:
    """A recording of words with a pause after each, as samples: what the real loop of the
    speech process gets, so that its own rules end the parts. A word is heard in the piece
    that holds its middle."""

    gaps = False

    def __init__(self, count: int) -> None:
        self.words = [(n * 4 * voice.RATE, (n * 4 + 3) * voice.RATE) for n in range(count)]
        self.sound = range(count * 4 * voice.RATE)

    def decode(self, data: bytes, index: int = 0, *, video: bool = False, start: int = 0) -> range:
        return self.sound[start * voice.RATE :][: voice.window(start)[1] * voice.RATE + 1]

    def pauses(self, samples: range) -> list[tuple[int, int]]:
        first, last = samples.start, samples.stop
        return [
            (max(a, first) - first, min(b, last) - first)
            for a, b in self.words
            if a < last and b > first
        ]

    def recognize(self, piece: range) -> str:
        return " ".join(
            f"item{n:04}" for n, (a, b) in enumerate(self.words) if (a + b) // 2 in piece
        )


class _Loop:
    """The engine that runs `voice_child.serve` in this process."""

    def __init__(self, parts: _Words) -> None:
        self.parts = parts

    def problem(self) -> str | None:
        return None

    def session(self) -> "_Loop":
        return self

    async def close(self) -> None:
        return None

    async def read(
        self, audio: bytes, remaining: float, track: int | None = None, *, start: int = 0
    ) -> voice.Heard:
        out = io.StringIO()
        header = f"{len(audio)} from={start}\n" if start else f"{len(audio)}\n"
        voice_child.serve(io.BytesIO(header.encode() + audio), out, self.parts)
        total, *pieces, end = [json.loads(line) for line in out.getvalue().splitlines()]
        cut = total.get("cut", False)
        read = end["read"] if cut else total["total"]
        return voice.Heard(
            "\n".join(p["piece"] for p in pieces),
            read,
            read,
            True,
            cut,
            pieces=tuple((p["done"], p["piece"]) for p in pieces),
            resume=end.get("resume", 0.0),
        )


def _voice_message(rng: random.Random) -> World:
    """A voice message of 20 to 50 minutes: several parts of one call each."""
    count = rng.randrange(300, 750)
    fake = _fake(SAVED)
    message = dataclasses.replace(said(5), media_label="[voice message]", text="")
    fake.messages[SAVED.chat_id] = [message]
    key = (SAVED.chat_id, 5)
    fake.facts[key] = AttachmentFacts(
        message, False, None, 5, False, False,
        speech="voice", duration=count * 4, speech_size=5,
    )  # fmt: skip
    fake.files[key] = FakeFile(b"audio")
    words = [f"item{n:04}" for n in range(count)]
    return World(fake, words, engine=_Loop(_Words(count)))


def _voice_words(text: str) -> list[str]:
    return [w for line in text.splitlines() if line.startswith("    ") for w in _body_words(line)]


def _reactions(rng: random.Random) -> World:
    chats = _chats(rng, rng.randrange(30, 60), ChatKind.SUPERGROUP)
    chats = [
        dataclasses.replace(c, chat_id=-1001111100000 - n, unread=dataclasses.replace(
            c.unread, reactions=1  # type: ignore[type-var]
        ))
        for n, c in enumerate(chats)
    ]  # fmt: skip
    hidden = chats[rng.randrange(len(chats))]
    fake = _fake(*chats)
    person = ReactionEntry(chats[0], "Anna Test", "e:👍", None, NOW)
    expected = []
    for index, chat in enumerate(chats):
        number = 1000 + index
        message = said(number, text=f"item{number:04}", out=True)
        fake.reaction_pages[chat.chat_id] = UnreadReactionsPage(
            (ReactedMessage(message, (person,)),), False
        )
        if chat is not hidden:
            expected.append(chat.chat_id)

    return World(fake, expected, f"{hidden.chat_id}\n")


def _reaction_chats(text: str) -> list[int]:
    return [int(n) for n in re.findall(r"\(chat (-?\d+)\)", text)] or _chats_in(text)


CASES: dict[str, Case] = {
    "read_messages": Case(
        "read_messages", {"chat": BIG.chat_id, "limit": 7}, "before_message", _one_chat,
        _messages_in,
    ),
    "read_replies": Case(
        "read_replies", {"chat": BIG.chat_id, "message": 1, "limit": 7}, "before_message",
        _replies, lambda t: [n for n in _messages_in(t) if n != 1],
    ),
    "read_period": Case(
        "read_period", {"chat": BIG.chat_id, "days": 2}, "after_message", _long, _messages_in
    ),
    "search_chat": Case(
        "search_chat", {"chat": BIG.chat_id, "words": "meet", "limit": 7}, "before", _one_chat,
        _messages_in,
    ),
    "search_all_chats": Case(
        "search_all_chats", {"words": "meet", "limit": 9}, "before", _search_all, _messages_in
    ),
    "saved_by_tag": Case("saved_by_tag", {"tag": "⭐", "limit": 7}, "before", _saved, _messages_in),
    "scheduled_messages": Case(
        "scheduled_messages", {"limit": 7}, "after_message", _scheduled, _messages_in
    ),
    "list_chats": Case("list_chats", {"limit": 7}, "next_part", _list_chats, _chats_in),
    "chats_in_period": Case(
        "chats_in_period", {"since": (NOW - datetime.timedelta(days=3)).date().isoformat()},
        "next_part", _period, _chats_in,
    ),
    "folder_digest": Case(
        "folder_digest", {"folder": "Family", "per_chat": 1, "since_hours": 72}, "after_chat",
        _folder, _digest_chats,
    ),
    "search_public_posts": Case(
        "search_public_posts", {"hashtag": "#word", "limit": 9}, "next_part", _posts, _body_words
    ),
    "search_in_files": Case(
        "search_in_files", {"chat": BIG.chat_id, "words": "deposit"}, "older_than",
        lambda rng: _documents(rng, False), _messages_in,
    ),
    "search_in_voice": Case(
        "search_in_voice", {"chat": BIG.chat_id, "words": "deposit"}, "older_than",
        lambda rng: _documents(rng, True), _messages_in,
    ),
    "attachment_text": Case(
        "attachment_text", {"chat": BIG.chat_id, "messages": [5]}, "start", _text_file,
        _text_of_the_file, split=True,
    ),
    "new_reactions": Case("new_reactions", {}, "continue_from", _reactions, _reaction_chats),
    "voice_text": Case(
        "voice_text", {"chat": SAVED.chat_id, "messages": [5]}, "start", _voice_message,
        _voice_words,
    ),
}  # fmt: skip

# Their parts are already tested with equal times, moves and excluded items at the edges.
COVERED = {
    "unanswered_mentions": [
        "test_unanswered_mentions_parts.py::test_three_parts_list_all_of_70_groups_once",
        "test_unanswered_mentions_parts.py::test_a_message_in_the_same_second_as_the_first_reading_is_counted",
        "test_unanswered_mentions_parts.py::test_a_group_excluded_between_parts",
    ],
    "morning_digest": [
        "test_morning.py::test_ac3_90_channels_in_3_parts_without_a_repeat_or_a_gap",
        "test_morning.py::test_new_messages_in_covered_chats_are_named_in_a_later_part",
        "test_morning.py::test_ac5_excluded_chat_topic_person_and_link_are_in_no_part_and_no_count",
    ],
}


async def test_every_tool_that_goes_on_in_parts_is_here(tmp_path: Path) -> None:
    tools = await make_server(build_fake(), lists(tmp_path)).list_tools()
    paged = {t.name for t in tools if set(t.input_schema.get("properties", {})) & set(NEXT)}
    assert paged == set(CASES) | set(COVERED), "a tool with parts needs a row in CASES"
    for name, case in CASES.items():
        inputs = next(t for t in tools if t.name == name).input_schema["properties"]
        assert case.goes_on in inputs, name


def test_the_tests_named_as_cover_exist() -> None:
    for names in COVERED.values():
        for name in names:
            file, function = name.split("::")
            tree = ast.parse((Path(__file__).parent / file).read_text(encoding="utf-8"))
            assert function in {getattr(node, "name", "") for node in tree.body}, name


def _goes_on(case: Case, text: str) -> dict[str, Any] | None:
    found = re.search(NEXT[case.goes_on], text)
    if found is None:
        return None
    value = next(g for g in found.groups() if g is not None)
    more: dict[str, Any] = {case.goes_on: value}
    numbered = ("before_message", "after_message", "after_chat", "older_than", "start")
    if case.goes_on in numbered and ":" not in value:
        more[case.goes_on] = int(value.replace(",", ""))
    since = re.search(SINCE_OF_DIGEST, text)
    if since:
        more |= {"since": since[1], "since_hours": None}
    return more


@pytest.mark.parametrize("seed", [1, 2, 3])
@pytest.mark.parametrize("tool", sorted(CASES))
async def test_the_parts_equal_the_whole(tmp_path: Path, tool: str, seed: int) -> None:
    await _check(tmp_path, tool, CASES[tool], seed)


# The limit cuts a second in two: that whole second goes to the next part.
@pytest.mark.parametrize("seed", [1, 2, 3])
async def test_saved_by_tag_with_equal_times(tmp_path: Path, seed: int) -> None:
    case = dataclasses.replace(CASES["saved_by_tag"], world=lambda rng: _saved(rng, run=3))
    await _check(tmp_path, "saved_by_tag", case, seed)


async def _no_sleep(_: float) -> None:
    return None


async def _check(tmp_path: Path, tool: str, case: Case, seed: int) -> None:
    world = case.world(random.Random(f"{tool}-{seed}"))  # noqa: S311 - the same data each run
    path = lists(tmp_path, excluded=world.excluded)
    if world.engine is None:
        server = make_server(world.fake, path)
    else:
        server = build_server(lambda _creds: world.fake, _no_sleep, path, voice_engine=world.engine)
    args = dict(case.args)
    seen: list[Any] = []
    said_new = False
    for part in range(MAX_PARTS):
        failed, text = await text_of_call(server, tool, args)
        assert not failed, f"part {part + 1} {args}\n{text}"
        seen += case.found(text)
        said_new = said_new or "got new messages" in text
        more = _goes_on(case, text)
        if more is None:
            break
        args = {k: v for k, v in {**args, **more}.items() if v is not None}
        world.move()
    else:
        pytest.fail("the parts never end")
    assert part > 0, "the data must need more than one part"
    if case.split:
        seen = _body_words("".join(seen))
    assert sorted(seen) == sorted(set(seen)), "repeated"
    lost = set(world.expected) - set(seen)
    extra = set(seen) - set(world.expected) - world.moved
    assert not extra, f"not of the full read: {sorted(extra)[:10]}"
    if lost <= world.moved and said_new:
        return  # the answer says that a chat got new messages and is not listed
    assert not lost, f"lost {len(lost)}: {sorted(lost)[:10]}"
