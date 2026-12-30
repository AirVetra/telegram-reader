"""Shared helpers of the tests against recurring faults: one synthetic account where hidden
chats and an excluded topic stand in every field and link form the fake Telegram can carry.

Synthetic names only. The canary words and numbers below must reach no answer, error text or
call log line.
"""

import dataclasses
import datetime
from collections.abc import Callable
from pathlib import Path
from typing import Any

from default_access_world import CREDS, lists
from fakes import FAKE_USER_ID, FakeFile, FakeTelegram, FakeTopic
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent
from picture_files import jpeg
from voice_scene import FakeEngine, Spoken

from tg_reader import call_log, secrets_store
from tg_reader.access import FolderRule
from tg_reader.server import build_server
from tg_reader.telegram.models import (
    ActivityItem,
    AttachmentFacts,
    Button,
    CallInfo,
    CallResult,
    ChatFacts,
    ChatInfo,
    ChatKind,
    DraftInfo,
    EventInfo,
    EventKind,
    GlobalPage,
    Hit,
    Link,
    Member,
    MessageInfo,
    Person,
    PersonFacts,
    PictureFacts,
    PictureSize,
    PollFacts,
    PollOptionFacts,
    PollVote,
    PostHit,
    PostsPage,
    Preview,
    PublicChat,
    Quote,
    ReactedMessage,
    ReactionCountFacts,
    ReactionEntry,
    ReactionFacts,
    ReadMark,
    RichLine,
    RichRef,
    SavedTag,
    ScheduledItem,
    SharedContact,
    SimilarChannels,
    UnreadReactionsPage,
    UnreadState,
)

secrets_store.forbid_real_keychain()

# What must never show: two words of names and @names, and the digits of numbers and links.
CANARIES = ("zqcanary", "8111222", "zqtopic", "7771")
TOPIC = 7771
HIDDEN_TOPIC_MESSAGE = TOPIC + 1000  # its number holds no canary digits

H_PERSON = ChatInfo(8111222333, ChatKind.PERSON, "Zqcanary Person", "zqcanary_person", False)
H_CHANNEL = ChatInfo(
    -1008111222444, ChatKind.CHANNEL, "Zqcanary Channel", "zqcanary_channel", False
)
H_GROUP = ChatInfo(-1008111222555, ChatKind.SUPERGROUP, "Zqcanary Group", "zqcanary_group", False)
HIDDEN = (H_PERSON, H_CHANNEL, H_GROUP)

ANNA = ChatInfo(42, ChatKind.PERSON, "Anna Test", "anna_test", False)
CLUB = ChatInfo(-1001111000001, ChatKind.SUPERGROUP, "Open Club", "open_club", False)
NEWS = ChatInfo(-1001111000002, ChatKind.CHANNEL, "Open News", "open_news", False)
FORUM = ChatInfo(-1001111000003, ChatKind.SUPERGROUP, "Open Forum", "open_forum", False, forum=True)
SMALL = ChatInfo(-555, ChatKind.GROUP, "Open Small", None, False)
SAVED = ChatInfo(7, ChatKind.SAVED_MESSAGES, "Test User", None, False)
OPEN = (ANNA, CLUB, NEWS, FORUM, SMALL, SAVED)

EXCLUDED = "".join(f"{c.chat_id}\n" for c in HIDDEN) + f"topic: {FORUM.chat_id} {TOPIC}\n"

NOW = datetime.datetime.now(datetime.UTC).replace(microsecond=0)


def ago(minutes: int) -> datetime.datetime:
    return NOW - datetime.timedelta(minutes=minutes)


def said(number: int, sender: ChatInfo = ANNA, text: str = "", **extra: Any) -> MessageInfo:
    """One message of an open chat. Its text has no name of its own: a name in the free text of
    a message is shown by design, so the canaries stand in structured fields only."""
    return MessageInfo(
        number,
        ago(1000 - number),
        sender.name,
        sender.username,
        text or f"meet word {number} #word",
        sender_source=sender,
        **extra,
    )


def _draft(address: str) -> DraftInfo:
    return DraftInfo("meet here", ago(5), (Link(address, "here", True),), None, None, False)


def poisoned(base: int) -> list[MessageInfo]:
    """Messages of an open chat, newest first, each with a hidden chat in one field."""
    forms = (
        "https://t.me/zqcanary_channel/5",
        "tg://resolve?domain=zqcanary_person",
        "https://t.me/c/8111222555/3",
        "https://zqcanary_channel.t.me",
        f"https://t.me/c/1111000003/{TOPIC}/9",
        f"https://t.me/open_forum/{TOPIC}/9",
    )
    rows: list[MessageInfo] = [
        said(base + 1, H_PERSON),
        said(base + 2, forward=f"forwarded from {H_CHANNEL.name}", forward_source=H_CHANNEL),
        said(base + 3, links=tuple(Link(a, "here", True) for a in forms), reply_to=base + 1),
        said(base + 4, quote=Quote("a quoted line", True, H_CHANNEL, ())),
        said(
            base + 5,
            quote=Quote(
                "see @zqcanary_person and t.me/zqcanary_channel",
                links=tuple(Link(a, "@zqcanary_group", True) for a in forms),
            ),
        ),
        said(
            base + 6,
            preview=Preview(forms[0], "Zqcanary Channel", "from Zqcanary Channel"),
        ),
        said(
            base + 7,
            buttons=(
                Button("Zqcanary Person", user=H_PERSON),
                Button("Open", url=forms[0]),
                Button("@zqcanary_group"),
            ),
        ),
        said(base + 8, contact=SharedContact("Zqcanary Person", H_PERSON)),
        said(
            base + 9,
            event=EventInfo(EventKind.ADD, (Person(H_PERSON.name, H_PERSON),)),
            service=True,
        ),
        said(base + 10, forward=f"forwarded from {H_PERSON.name}", forward_source=H_PERSON),
        said(
            base + 11,
            rich=True,
            plain="a rich post",
            rich_lines=(RichLine("", "Zqcanary Channel", (0,)),),
            rich_refs=(RichRef("a hidden chat", chat=H_CHANNEL),),
        ),
    ]
    return rows[::-1]


def _filed(fake: FakeTelegram, chat: ChatInfo, base: int) -> list[MessageInfo]:
    """A file, a voice message and a photo, each forwarded from a hidden chat."""
    forward: dict[str, Any] = {
        "forward": f"forwarded from {H_CHANNEL.name}",
        "forward_source": H_CHANNEL,
    }
    rows = [
        said(base + 21, H_PERSON, media_label="[file: notes.txt]", **forward),
        said(base + 22, H_PERSON, media_label="[voice message: 0:42]", **forward),
        said(base + 23, media_label="[photo]", **forward),
    ]
    picture = jpeg(8, 8)
    text = b"meet word in a file"
    key = chat.chat_id
    fake.facts[(key, base + 21)] = AttachmentFacts(
        rows[0], True, "notes.txt", len(text), False, False
    )
    fake.facts[(key, base + 22)] = AttachmentFacts(
        rows[1], False, None, None, False, False, speech="voice", duration=42, speech_size=10
    )
    fake.facts[(key, base + 23)] = AttachmentFacts(
        rows[2],
        False,
        None,
        len(picture),
        False,
        False,
        picture=PictureFacts("photo", (PictureSize("x", 8, 8, len(picture)),)),
    )
    fake.files[(key, base + 21)] = FakeFile(text)
    fake.files[(key, base + 22)] = FakeFile(b"audio")
    fake.pictures[(key, base + 23, "x")] = FakeFile(picture)
    return rows[::-1]


# Message numbers of each open chat: its base plus the offsets of `poisoned` and `_filed`.
BASES = {ANNA: 100, CLUB: 200, NEWS: 300, FORUM: 400, SMALL: 500, SAVED: 600}
OWN = 250  # the owner's own message of CLUB, with reactions and a poll
OWN_SMALL = 550


def _unread(minutes: int, **extra: Any) -> UnreadState:
    return UnreadState(3, 1, False, ago(minutes), False, **extra)


def build_fake() -> FakeTelegram:
    secrets_store.save(CREDS)
    fake = FakeTelegram()
    call_info = CallInfo(False, False, CallResult.MISSED, None)
    fake.dialogs = [
        dataclasses.replace(
            chat,
            unread=_unread(1 + i, last_out=False, last_id=900, last_call=call_info, reactions=1),
            draft=_draft("https://t.me/zqcanary_channel/5"),
        )
        for i, chat in enumerate((*HIDDEN, *OPEN))
    ]
    fake.folders = [
        FolderRule(
            "Family",
            included_ids=frozenset(c.chat_id for c in (*HIDDEN, ANNA, CLUB, FORUM)),
        )
    ]
    for chat, base in BASES.items():
        filed = _filed(fake, chat, base)
        fake.messages[chat.chat_id] = [*filed, *poisoned(base)]
    own = said(OWN, SAVED, out=True, reactions=(ReactionCountFacts("e:👍", 1),))
    own = dataclasses.replace(
        own,
        sender_name="Test User",
        sender_source=ChatInfo(FAKE_USER_ID, ChatKind.PERSON, "Test User", None, False),
        quote=Quote("a quoted line", True, H_CHANNEL, ()),
        buttons=(Button("Zqcanary Person", user=H_PERSON),),
    )
    fake.messages[CLUB.chat_id].insert(0, own)
    own_small = dataclasses.replace(own, id=OWN_SMALL, date=ago(60))
    fake.messages[SMALL.chat_id].insert(0, own_small)
    for chat in (ANNA, CLUB):
        fake.messages[chat.chat_id].sort(key=lambda m: -m.id)
    hidden_topic = said(HIDDEN_TOPIC_MESSAGE, text="meet word zqtopic #word", topic_id=TOPIC)
    # As Telegram: a reply inside a topic names the topic's thread too.
    forum = [
        dataclasses.replace(m, topic_id=5, reply_top=5 if m.reply_to is not None else None)
        for m in fake.messages[FORUM.chat_id]
    ]
    fake.messages[FORUM.chat_id] = [hidden_topic, *forum]
    fake.topics[FORUM.chat_id] = {
        1: FakeTopic("General", last_date=ago(9), unread=1),
        5: FakeTopic("Open Topic", last_date=ago(8), unread=1, draft=_draft("t.me/zqcanary_group")),
        TOPIC: FakeTopic("Zqtopic", last_date=ago(1), unread=2, mentions=1),
    }
    for chat in HIDDEN:
        # With the owner's own message, which `my_messages` lists under the chat's name.
        owner = fake.messages[CLUB.chat_id][0]
        fake.messages[chat.chat_id] = [
            dataclasses.replace(owner, id=2, date=ago(30), quote=None, buttons=()),
            said(1, chat, "meet word zqcanary #word"),
        ]
    _searches(fake)
    _facts(fake)
    fake.pinned = dict(fake.messages)
    return fake


def _searches(fake: FakeTelegram) -> None:
    chats = (*HIDDEN, ANNA, CLUB, FORUM)
    hits = sorted(
        (Hit(c.chat_id, m.date, m) for c in chats for m in fake.messages[c.chat_id]),
        key=lambda h: h.date,
        reverse=True,
    )
    fake.global_pages[None] = GlobalPage(tuple(hits), None, True)
    posts = tuple(
        PostHit(dataclasses.replace(c, joined=False), m.date, m)
        for c in (NEWS, H_CHANNEL)
        for m in fake.messages[c.chat_id]
    )
    fake.posts_pages[None] = PostsPage(posts, None, True)
    fake.public = {c.username: c for c in (CLUB, NEWS, H_CHANNEL, H_GROUP) if c.username}
    fake.senders = {c.username: c for c in (ANNA, H_PERSON) if c.username}
    fake.public_chats = (PublicChat(H_CHANNEL, 5), PublicChat(NEWS, 6))
    fake.similar_by[NEWS.chat_id] = SimilarChannels(
        (PublicChat(H_CHANNEL, 5), PublicChat(CLUB, 6)), False
    )
    for chat in (ANNA, CLUB, FORUM, H_GROUP):
        fake.mentions_hits[chat.chat_id] = [
            said(900, H_PERSON, "meet @owner", names_owner=True, topic_id=5)
        ]
    fake.mentions_hits[FORUM.chat_id].append(
        said(899, ANNA, "meet zqtopic @owner", names_owner=True, topic_id=TOPIC)
    )


def _facts(fake: FakeTelegram) -> None:
    about = (
        "Join @zqcanary_channel, t.me/zqcanary_person, tg://resolve?domain=zqcanary_group "
        "or https://t.me/c/8111222444/2"
    )
    about += " @zqcanary_grouphttps://example.org https://example.org@zqcanary_channel"
    # A bare name or number is replaced for a hidden linked chat only (README), so only the
    # description of a chat with a linked chat holds them.
    linked = about + ". Linked: Zqcanary Group 8111222555"
    fake.chat_facts_by[CLUB.chat_id] = ChatFacts(about=linked, members=3, linked=H_GROUP)
    fake.chat_facts_by[NEWS.chat_id] = ChatFacts(about=linked, members=3, linked=H_GROUP)
    fake.person_facts_by[ANNA.chat_id] = PersonFacts(about=about)
    fake.common_chats[ANNA.chat_id] = [H_GROUP.chat_id, CLUB.chat_id, H_CHANNEL.chat_id]
    scheduled = (
        ScheduledItem(
            said(31, forward=f"forwarded from {H_CHANNEL.name}", forward_source=H_CHANNEL)
        ),
        ScheduledItem(said(32, contact=SharedContact("Zqcanary Person", H_PERSON))),
    )
    for chat in (ANNA, SAVED):
        fake.scheduled[chat.chat_id] = scheduled
    fake.saved_tags = [SavedTag(key="e:⭐", emoji="⭐", title="Keep", count=2)]
    fake.message_tags = {m.id: ("e:⭐",) for m in fake.messages[SAVED.chat_id]}

    people = [ReactionEntry(H_PERSON, H_PERSON.name, "e:👍", H_PERSON.username, ago(2))]
    facts = ReactionFacts((ReactionCountFacts("e:👍", 1),), True, outgoing=True)
    fake.reactions[(CLUB.chat_id, OWN)] = facts
    fake.reactions[(SMALL.chat_id, OWN_SMALL)] = facts
    fake.reaction_lists[(CLUB.chat_id, OWN)] = people
    fake.reaction_pages[CLUB.chat_id] = UnreadReactionsPage(
        (ReactedMessage(said(OWN, SAVED, out=True), tuple(people)),), False
    )
    fake.read_by[(SMALL.chat_id, OWN_SMALL)] = (ReadMark(H_PERSON.chat_id, ago(3)),)
    fake.members_by[SMALL.chat_id] = {
        H_PERSON.chat_id: Member(H_PERSON, H_PERSON.name, H_PERSON.username)
    }
    fake.polls[(CLUB.chat_id, OWN)] = PollFacts(
        True,
        public=True,
        total=1,
        options=(PollOptionFacts(b"a", "Yes", 1),),
        question="Meet?",
        owner_voted=True,
    )
    fake.poll_voters[(CLUB.chat_id, OWN)] = [
        (b"a", PollVote(H_PERSON, H_PERSON.name, H_PERSON.username))
    ]
    # A reaction and a poll on every message that a direct call of the canary test names.
    for chat_id, number in (
        *((chat.chat_id, 1) for chat in HIDDEN),
        (FORUM.chat_id, HIDDEN_TOPIC_MESSAGE),
    ):
        topic = TOPIC if chat_id == FORUM.chat_id else None
        fake.reactions[(chat_id, number)] = dataclasses.replace(facts, topic_id=topic)
        fake.reaction_lists[(chat_id, number)] = people
        fake.polls[(chat_id, number)] = dataclasses.replace(
            fake.polls[(CLUB.chat_id, OWN)], topic_id=topic
        )
        fake.poll_voters[(chat_id, number)] = fake.poll_voters[(CLUB.chat_id, OWN)]
    fake.activity[FORUM.chat_id] = fake.activity[CLUB.chat_id] = [
        ActivityItem(
            n, ago(1000 - n), sender_source=who, sender_name=who.name, sender_username=who.username
        )
        for n, who in ((OWN, ANNA), (OWN - 1, H_PERSON))
    ]


def engine_for(fake: FakeTelegram) -> FakeEngine:
    engine = FakeEngine()
    engine.spoken[b"audio"] = Spoken("meet word spoken", total=42)
    for file in fake.files.values():
        if file.content.startswith(b"deposit "):  # the words a generated voice message says
            engine.spoken[file.content] = Spoken(file.content.decode(), total=5)
    return engine


def make_server(
    fake: FakeTelegram, path: Path, *, clock: Callable[[], float] | None = None
) -> MCPServer:
    """The real server over `fake`, with a still clock so that no time budget ends a call."""

    async def no_sleep(_: float) -> None:
        return None

    engine = engine_for(fake)
    clock = clock or engine.clock
    return build_server(
        lambda _creds: fake,
        no_sleep,
        path,
        clock,
        kept_clock=clock,
        voice_engine=engine,  # type: ignore[arg-type]
    )


def log_text() -> str:
    """The call log of this test (the folder is a temporary one, see `conftest`)."""
    folder = call_log.default_folder()
    return "".join(p.read_text(encoding="utf-8") for p in sorted(folder.glob("*.log*")))


async def answer_of(
    tmp_path: Path, tool: str, arguments: dict[str, Any], *, excluded: str
) -> tuple[bool, str]:
    """One call on a fresh world."""
    server = make_server(build_fake(), lists(tmp_path, excluded=excluded))
    return await text_of_call(server, tool, arguments)


async def text_of_call(server: MCPServer, tool: str, arguments: dict[str, Any]) -> tuple[bool, str]:
    """`(is_error, all text blocks)`: `view_picture` answers with pictures between texts."""
    result = await server.call_tool(tool, arguments)
    assert isinstance(result, CallToolResult)
    text = "\n".join(b.text for b in result.content if isinstance(b, TextContent))
    return bool(result.is_error), text


def without_echo(text: str, arguments: dict[str, Any]) -> str:
    """The answer without Claude's own inputs, which it may quote back."""
    echoes = [str(v) for v in arguments.values() if isinstance(v, str | int)]
    for value in sorted(echoes, key=len, reverse=True):
        if len(value) >= 4:
            text = text.replace(value, "")
    return text


def found_canaries(text: str) -> list[str]:
    folded = text.casefold()
    return [c for c in CANARIES if c in folded]
