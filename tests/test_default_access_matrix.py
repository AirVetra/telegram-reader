"""Spec 015, tech spec 4.1 "Canary matrix": a chat the owner has not opened never reaches Claude,
through any tool the server offers.

World 1 (the review gate at work): the record is seeded without "New Client Y", then the owner's
account gains three new, closed chats that carry the canary word in their names and messages:
a person (so it can be a sender and a forward source), a group (so a shared group of a sender
search) and a joined public channel (so a hashtag post and a public @name). An old, open chat
("Anna Test") holds a message forwarded from the new person, and an old, open group ("Client
Project X") holds a message the new person sent.

World 2 (the world without the chat): the same account where "New Client Y" never existed.
Telegram returns no hit, post, shared group, public @name or sender for it. The two messages
that mention it still exist, but their source is one Telegram itself hides from the owner:
the forward line is "forwarded from a hidden sender" and the sender is "a hidden sender" with
no @name and no source. Spec 005 renders a forward or sender whose name is hidden by access
with exactly these texts, so in world 1 the reader must produce word for word what Telegram's
own hidden source produces in world 2. Equality of whole answers is therefore the right
assertion: it covers counts, "more" numbers and continue dates, which a canary word alone
cannot prove.

Every probe runs in two scenes: "review" (the three chats are new) and "broken" (the three
chats are in the record, then a mistake in the opened list closes everything: row ab), and in
two cache states: "fresh" (the probe makes its own dialog pass) and "cached" (the probe meets
the 60-second chat-list cache filled before the new chats appeared).

Exception, stated per row with `refused=True`: when Claude names a new chat or person directly
(chat number or @name), world 1 answers with the spec's refusal ("This chat is not open yet...",
"This person is not open yet...", or the opened-list mistake) and world 2 with "not found".
That difference is the functional spec's own wording, not a leak; the canary is still absent.
Where Claude's own words contain the canary, the answer may quote them back once, in quotes
("No chat matches "zqcanary"."): only that quoted echo is removed before the canary check.

Synthetic chats only; the lists and the record live in `tmp_path`.
"""

import datetime
import types
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest
from default_access_world import CHAT_NOT_OPEN, CREDS, TEST_CHANNEL, call
from fakes import FakeFile, FakeTelegram
from mcp.server.mcpserver import MCPServer

from tg_reader import (
    access,
    digest,
    errors,
    link_input,
    morning,
    my_messages,
    period_chats,
    secrets_store,
    service,
    waiting,
)
from tg_reader.access import FolderRule
from tg_reader.server import build_server
from tg_reader.telegram.models import (
    HIDDEN_FORWARD,
    HIDDEN_SENDER,
    AttachmentFacts,
    ChatInfo,
    ChatKind,
    DraftInfo,
    GlobalPage,
    Hit,
    MessageInfo,
    PostHit,
    PostsCursor,
    PostsPage,
    SavedTag,
    SearchCursor,
    UnreadState,
)

CANARY = "zqcanary"
PERSON_NOT_OPEN = "This person is not open yet. The owner has not opened their chat."
REVIEW = "mode: review\n"
BROKEN = "mode: review\nAnna Test\n"  # line 2 is not a chat number: everything closes
BROKEN_TEXT = access.parse_opened(BROKEN).problem.message  # type: ignore[union-attr]
WHEN = datetime.datetime(2026, 12, 18, 9, 30, tzinfo=datetime.UTC)


def at(minutes: int) -> datetime.datetime:
    return WHEN - datetime.timedelta(minutes=minutes)


# Changed on purpose by spec 019: person chats get `last_out=False` (the other side wrote
# last), so the canary person would be listed by `unanswered_chats` if the gate failed.
def unread(
    count: int, minutes: int, *, mute: bool | None = None, last_out: bool | None = None
) -> UnreadState:
    return UnreadState(count, 0, False, at(minutes), mute, last_out)


ANNA = ChatInfo(
    42, ChatKind.PERSON, "Anna Test", "anna_test", False, unread=unread(1, 30, last_out=False)
)
BORIS = ChatInfo(
    43,
    ChatKind.PERSON,
    "Boris Test",
    "boris_test",
    False,
    unread=unread(1, 40, mute=True, last_out=False),
)
CLIENT_X = ChatInfo(-1001, ChatKind.GROUP, "Client Project X", None, False, unread=unread(2, 20))
OLD_CHATS = (
    replace(ANNA, draft=DraftInfo("see you", at(2), (), None, None, False)),  # spec 060
    BORIS,
    CLIENT_X,
)

# The three new chats of "New Client Y": newest last messages, so a leak would lead every list.
Y_PERSON = ChatInfo(
    44,
    ChatKind.PERSON,
    f"New Client Y {CANARY}",
    "new_client_y",
    False,
    unread=unread(3, 1, last_out=False),
)
Y_GROUP = ChatInfo(
    -1002, ChatKind.GROUP, f"New Client Y {CANARY} Team", None, False, unread=unread(4, 2)
)
Y_CHANNEL = ChatInfo(
    -1003,
    ChatKind.CHANNEL,
    f"New Client Y {CANARY} News",
    "new_client_y_news",
    False,
    unread=unread(5, 3, mute=True),
)
# Changed on purpose by spec 022: a fourth new chat, a person whose last message is the owner's
# with a read marker, so the canary would be listed by `sent_chats` if the gate failed.
# Old value: Y_CHATS = (Y_PERSON, Y_GROUP, Y_CHANNEL)
Y_SENT = ChatInfo(
    45,
    ChatKind.PERSON,
    f"New Client Y {CANARY} Sent",
    None,
    False,
    unread=UnreadState(0, 0, False, at(4), None, last_out=True, last_id=9, outbox_read_max=9),
)
# Spec 060: every new chat has an unsent draft with the canary, so `list_chats` would show it.
Y_CHATS = tuple(
    replace(chat, draft=DraftInfo(f"draft {CANARY}", at(1), (), None, None, False))
    for chat in (Y_PERSON, Y_GROUP, Y_CHANNEL, Y_SENT)
)
# Spec 024 (changed on purpose): Saved Messages and its tags, the same in both worlds.
SAVED = ChatInfo(7, ChatKind.SAVED_MESSAGES, "Test User", None, False)
SAVED_TAGS = (
    SavedTag(key="e:⭐", emoji="⭐", title="Read later", count=2),
    SavedTag(key="e:🔥", emoji="🔥", title=None, count=1),
)
Y_IDS = frozenset(chat.chat_id for chat in Y_CHATS)
# Spec 024 (changed on purpose): the owner's folders, the same in both worlds. "Family" names
# the new person, "All groups" takes every group by type, so a gate leak would raise a count.
# The excluded folder carries the canary in its name and closes "Boris Test" in every folder.
WORK_FOLDER = f"Work {CANARY}"
FOLDERS = (
    FolderRule("Family", included_ids=frozenset({ANNA.chat_id, BORIS.chat_id, Y_PERSON.chat_id})),
    FolderRule("All groups", groups=True),
    FolderRule(WORK_FOLDER, included_ids=frozenset({BORIS.chat_id})),
)


def msg(n: int, minutes: int, sender: ChatInfo, text: str, **extra: object) -> MessageInfo:
    return MessageInfo(
        n,
        at(minutes),
        sender.name,
        sender.username,
        text,
        sender_source=sender,
        **extra,  # type: ignore[arg-type]
    )


# Messages of world 1, newest first per chat.
ANNA_FORWARD = msg(
    3,
    4,
    ANNA,
    "the budget draft",
    forward=f"forwarded from {Y_PERSON.name}",
    forward_source=Y_PERSON,
    reply_to=2,  # spec 017: a reply, so `read_replies` of message 2 shows the forward
)
ANNA_OWN = msg(2, 3, ANNA, "budget plan from Anna")
# Spec 023 (changed on purpose by spec 023): a text file in "Anna Test" forwarded from the new
# person, for the `attachment_text` rows.
ANNA_FILE = msg(
    4,
    5,
    ANNA,
    "",
    forward=f"forwarded from {Y_PERSON.name}",
    forward_source=Y_PERSON,
    media_label="[file: notes.txt]",
)
# Spec 017: 5 replies to 4 and 6 replies to 5, so `read_replies` shows the message by
# "New Client Y" as a reply (of 4) and as the header (of 5).
X_ANSWER_TO_Y = msg(6, 0, ANNA, "thanks for the numbers", reply_to=5)
X_FROM_Y = msg(5, 1, Y_PERSON, "budget numbers for the client", reply_to=4)
X_FROM_ANNA = msg(4, 5, ANNA, "budget review")
Y_PERSON_MSG = msg(1, 2, Y_PERSON, f"budget {CANARY} draft")
Y_GROUP_MSG = msg(1, 6, ANNA, f"budget {CANARY} team")  # Anna wrote it in the new group
Y_CHANNEL_POST = msg(1, 7, Y_CHANNEL, f"#golden {CANARY} news")
TEST_CHANNEL_POST = msg(9, 8, TEST_CHANNEL, "#golden from the test channel")
# Spec 024: a message in Saved Messages forwarded from the new person, tagged.
SAVED_FORWARD = msg(
    11, 9, SAVED, "saved budget idea", forward=f"forwarded from {Y_PERSON.name}",
    forward_source=Y_PERSON,
)  # fmt: skip


def world_two(message: MessageInfo) -> MessageInfo:
    """The same message where Telegram itself hides the "New Client Y" source (world 2)."""
    if message.forward_source is not None and message.forward_source.chat_id in Y_IDS:
        message = replace(message, forward=HIDDEN_FORWARD, forward_source=None)
    if message.sender_source is not None and message.sender_source.chat_id in Y_IDS:
        message = replace(
            message, sender_name=HIDDEN_SENDER, sender_username=None, sender_source=None
        )
    return message


class MatrixFake(FakeTelegram):
    """The fake whose global search returns only the scripted hits that hold all the words,
    as Telegram does; each global page moves the server clock 20 s, so the 15-second budget
    ends the search after one page (a continue date in every answer that has results)."""

    def __init__(self, clock: list[float]) -> None:
        super().__init__()
        self.clock = clock
        self.all_hits: tuple[Hit, ...] = ()

    async def search_global_page(  # type: ignore[override]
        self, words: str, **kwargs: object
    ) -> GlobalPage:
        await super().search_global_page(words, **kwargs)  # type: ignore[arg-type]
        self.clock[0] += 20
        needles = words.casefold().split()
        hits = tuple(
            hit for hit in self.all_hits if all(n in hit.message.text.casefold() for n in needles)
        )
        if kwargs.get("cursor") is not None:
            return GlobalPage((), None, True)
        # Telegram says "more pages" only for the larger result ("budget"); two hits fit a page.
        return GlobalPage(hits, SearchCursor(1, None, 1), len(hits) < 3)


def build_world(with_y: bool, scene: str, clock: list[float]) -> MatrixFake:
    """World 1 (`with_y`) or world 2, before the seed call."""
    secrets_store.save(CREDS)
    fake = MatrixFake(clock)
    fake.dialogs = list(OLD_CHATS)
    # Changed on purpose by spec 024: Saved Messages with tags in both worlds, for `saved_tags`.
    # Old text: only `fake.dialogs = list(OLD_CHATS)` here.
    fake.dialogs.append(SAVED)
    fake.saved_tags = list(SAVED_TAGS)
    fake.folders = list(FOLDERS)  # changed on purpose by spec 024 (for `chat_folders`)
    if with_y and scene == "broken":
        fake.dialogs += Y_CHATS  # old chats here: in the record, closed only by the mistake
    keep = (lambda m: m) if with_y else world_two
    fake.messages = {
        ANNA.chat_id: [keep(ANNA_FILE), keep(ANNA_FORWARD), ANNA_OWN],
        CLIENT_X.chat_id: [X_ANSWER_TO_Y, keep(X_FROM_Y), X_FROM_ANNA],
        BORIS.chat_id: [msg(1, 40, BORIS, "budget note from Boris")],
    }
    # Changed on purpose by spec 024: a tagged forward from the new person in Saved Messages,
    # for `saved_by_tag`. Old text: no Saved Messages messages and no `message_tags`.
    fake.messages[SAVED.chat_id] = [keep(SAVED_FORWARD)]
    fake.message_tags = {SAVED_FORWARD.id: ("e:⭐", "e:🔥")}
    hits = [
        Hit(CLIENT_X.chat_id, X_FROM_Y.date, keep(X_FROM_Y)),
        Hit(Y_PERSON.chat_id, Y_PERSON_MSG.date, Y_PERSON_MSG),
        Hit(ANNA.chat_id, ANNA_OWN.date, ANNA_OWN),
        Hit(ANNA.chat_id, ANNA_FORWARD.date, keep(ANNA_FORWARD)),
        Hit(CLIENT_X.chat_id, X_FROM_ANNA.date, X_FROM_ANNA),
        Hit(Y_GROUP.chat_id, Y_GROUP_MSG.date, Y_GROUP_MSG),  # the oldest: it may not move the date
    ]
    posts = [
        PostHit(replace(TEST_CHANNEL, joined=False), TEST_CHANNEL_POST.date, TEST_CHANNEL_POST),
        PostHit(replace(Y_CHANNEL, joined=False), Y_CHANNEL_POST.date, Y_CHANNEL_POST),
    ]
    fake.public["test_channel"] = TEST_CHANNEL
    fake.senders["anna_test"] = ANNA
    fake.facts[(ANNA.chat_id, ANNA_FILE.id)] = AttachmentFacts(
        keep(ANNA_FILE), True, "notes.txt", 19, False, False
    )
    fake.files[(ANNA.chat_id, ANNA_FILE.id)] = FakeFile(b"Buy milk\nCall Boris")
    # Changed on purpose by spec 023: a text file in "Boris Test" and one sent by the new person
    # in "Client Project X", for the `attachment_text` rows. Old text: only the file in "Anna".
    for chat, original, name in (
        (BORIS, msg(1, 40, BORIS, f"budget {CANARY} note from Boris"), "boris.txt"),
        (CLIENT_X, X_FROM_Y, "budget.txt"),
    ):
        filed = replace(keep(original), media_label=f"[file: {name}]")
        fake.facts[(chat.chat_id, original.id)] = AttachmentFacts(
            filed, True, name, 5, False, False
        )
        fake.files[(chat.chat_id, original.id)] = FakeFile(b"hello")
    fake.common_chats[ANNA.chat_id] = [CLIENT_X.chat_id]
    if with_y:
        fake.messages[Y_PERSON.chat_id] = [Y_PERSON_MSG]
        fake.messages[Y_GROUP.chat_id] = [Y_GROUP_MSG]
        fake.messages[Y_CHANNEL.chat_id] = [Y_CHANNEL_POST]
        fake.public["new_client_y_news"] = replace(Y_CHANNEL, joined=False)
        fake.senders["new_client_y"] = Y_PERSON
        fake.common_chats[ANNA.chat_id].append(Y_GROUP.chat_id)
    else:
        hits = [hit for hit in hits if hit.chat_id not in Y_IDS]
        posts = [post for post in posts if post.chat.chat_id not in Y_IDS]
    fake.all_hits = tuple(hits)
    fake.posts_pages[None] = PostsPage(tuple(posts), PostsCursor(1, None, 1), True)
    fake.pinned = dict(fake.messages)  # spec 037: every message of the world is also pinned
    return fake


def make_server(fake: FakeTelegram, folder: Path, clock: list[float]) -> MCPServer:
    async def no_sleep(_: float) -> None:
        return None

    folder.mkdir()
    (folder / "excluded-chats.txt").touch()  # empty: a missing list fails closed
    return build_server(
        lambda _creds: fake, no_sleep, folder / "excluded-chats.txt", lambda: clock[0]
    )


# Changed on purpose by spec 024: `excluded` (the exclusion list of the row, if any).
# Old signature: probe(folder, *, with_y, scene, cached, tool, args).
async def probe(
    folder: Path,
    *,
    with_y: bool,
    scene: str,
    cached: bool,
    tool: str,
    args: dict[str, object],
    excluded: str | None = None,
) -> tuple[bool, str]:
    """Seed the record with a first call, let "New Client Y" appear, then make the probe call."""
    clock = [0.0]
    fake = build_world(with_y, scene, clock)
    server = make_server(fake, folder, clock)
    if excluded is not None:
        (folder / "excluded-chats.txt").write_text(excluded, encoding="utf-8")
    (folder / "opened-chats.txt").write_text(REVIEW, encoding="utf-8")
    seeded = await call(server, "read_messages", chat=ANNA.chat_id)
    assert not seeded[0], seeded
    assert (folder / "known-chats.json").exists()
    if scene == "review" and with_y:
        for chat in Y_CHATS:
            fake.add_chat(chat)
    if scene == "broken":
        (folder / "opened-chats.txt").write_text(BROKEN, encoding="utf-8")
    if not cached:
        clock[0] += 1000  # the 60-second cache has run out: the probe makes its own pass
    answer = await call(server, tool, **args)
    # Functional 2.7: nothing marks a chat read or changes the account.
    assert fake.write_requests == []
    assert not any("read" in name and name != "read_messages" for name, _ in fake.calls)
    return answer


@dataclass(frozen=True)
class Row:
    """One way a tool could reach "New Client Y". `refused`: world 1 may answer with the
    spec's refusal where world 2 says "not found" (Claude named the new chat or person)."""

    name: str
    tool: str
    args: dict[str, object] = field(default_factory=dict)
    refused: bool = False
    excluded: str | None = None  # spec 024 (changed on purpose): the row's exclusion list


ROWS: tuple[Row, ...] = (
    # read_messages with `pinned_only` (spec 037; changed on purpose by spec 037).
    Row(
        "pinned_group_by_number",
        "read_messages",
        {"chat": Y_GROUP.chat_id, "pinned_only": True},
        refused=True,
    ),
    Row(
        "pinned_channel_by_name",
        "read_messages",
        {"chat": "@new_client_y_news", "pinned_only": True},
        refused=True,
    ),
    Row("pinned_forward_in_anna", "read_messages", {"chat": ANNA.chat_id, "pinned_only": True}),
    Row(
        "pinned_sender_in_client_x",
        "read_messages",
        {"chat": CLIENT_X.chat_id, "pinned_only": True},
    ),
    # Spec 062: facts about a new chat, and a person, who has none.
    Row("facts_channel_by_name", "chat_info", {"chat": "@new_client_y_news"}, refused=True),
    Row("facts_group_by_number", "chat_info", {"chat": Y_GROUP.chat_id}, refused=True),
    Row("facts_of_a_person", "chat_info", {"chat": ANNA.chat_id}),
    # Spec 071: a card of a new person is refused; of a known one it is given.
    Row("card_of_new_person_by_number", "person_info", {"chat": Y_PERSON.chat_id}, refused=True),
    Row("card_of_a_person", "person_info", {"chat": ANNA.chat_id}),
    # Spec 074: new reactions of all chats, and of a new one.
    Row("new_reactions_of_all", "new_reactions"),
    Row("new_reactions_in_new_group", "new_reactions", {"chat": Y_GROUP.chat_id}, refused=True),
    Row("public_chats_by_words", "search_public_chats", {"words": "News"}),
    Row("reminders", "scheduled_messages"),
    # spec 069: without the offer, which the two worlds would not share
    Row("morning", "morning_digest", {"scheduled": True}),
    Row("morning_duet", "morning_digest", {"scheduled": True, "for_duet": True}),
    Row("scheduled_in_new_group", "scheduled_messages", {"chat": Y_GROUP.chat_id}, refused=True),
    # read_messages (path 1 of tech spec 2.7; forward and sender lines, path 11)
    Row("read_person_by_number", "read_messages", {"chat": Y_PERSON.chat_id}, refused=True),
    Row("read_group_by_number", "read_messages", {"chat": Y_GROUP.chat_id}, refused=True),
    Row("read_channel_by_name", "read_messages", {"chat": "@new_client_y_news"}, refused=True),
    Row("read_forward_in_anna", "read_messages", {"chat": ANNA.chat_id}),
    # Spec 061: the most viewed posts of a closed channel.
    Row(
        "top_posts_new_channel",
        "read_period",
        {"chat": "@new_client_y_news", "most_viewed": 3},
        refused=True,
    ),
    # Spec 061: a message link as `chat` answers as the @name does.
    Row(
        "read_channel_by_link",
        "read_messages",
        {"chat": "https://t.me/new_client_y_news/2"},
        refused=True,
    ),
    Row(
        "around_channel_by_link",
        "read_around",
        {"chat": "t.me/new_client_y_news/2"},
        refused=True,
    ),
    Row("read_sender_in_client_x", "read_messages", {"chat": CLIENT_X.chat_id}),
    # read_around (spec 017; changed on purpose by spec 017): a read by number in the closed
    # group, and windows over the forward from (in "Anna Test") and the message by "New Client Y"
    # (in "Client Project X": a person's chat cannot hold a message by another person).
    Row(
        "around_group_by_number",
        "read_around",
        {"chat": Y_GROUP.chat_id, "message": 1},
        refused=True,
    ),
    Row("around_forward_in_anna", "read_around", {"chat": ANNA.chat_id, "message": 2}),
    Row("around_sender_in_client_x", "read_around", {"chat": CLIENT_X.chat_id, "message": 4}),
    # read_replies (spec 017; changed on purpose by spec 017): a read by number in the closed
    # group; replies holding the forward from (in "Anna Test") and the message by "New Client Y"
    # (in "Client Project X"), and that message as the replies header.
    Row(
        "replies_group_by_number",
        "read_replies",
        {"chat": Y_GROUP.chat_id, "message": 1},
        refused=True,
    ),
    Row("replies_forward_in_anna", "read_replies", {"chat": ANNA.chat_id, "message": 2}),
    Row("replies_sender_in_client_x", "read_replies", {"chat": CLIENT_X.chat_id, "message": 4}),
    Row("replies_header_in_client_x", "read_replies", {"chat": CLIENT_X.chat_id, "message": 5}),
    # search_chat (paths 2, 3, 11)
    Row(
        "search_chat_in_new_group",
        "search_chat",
        {"chat": Y_GROUP.chat_id, "words": "budget"},
        refused=True,
    ),
    Row("search_chat_forward", "search_chat", {"chat": ANNA.chat_id, "words": "budget"}),
    Row("search_chat_sender_line", "search_chat", {"chat": CLIENT_X.chat_id, "words": "budget"}),
    Row("search_chat_canary_word", "search_chat", {"chat": ANNA.chat_id, "words": CANARY}),
    Row(
        "search_chat_new_person_as_sender",
        "search_chat",
        {"chat": CLIENT_X.chat_id, "sender": "@new_client_y"},
        refused=True,
    ),
    Row(
        "search_chat_new_person_number_as_sender",
        "search_chat",
        {"chat": CLIENT_X.chat_id, "words": "budget", "sender": Y_PERSON.chat_id},
        refused=True,
    ),
    # search_all_chats (paths 3, 4, 5)
    Row("search_all_words", "search_all_chats", {"words": "budget"}),
    Row("search_all_words_limit_1", "search_all_chats", {"words": "budget", "limit": 1}),
    Row("search_all_canary_word", "search_all_chats", {"words": CANARY}),
    Row("search_all_people", "search_all_chats", {"words": "budget", "chat_type": "people"}),
    Row(
        "search_all_words_and_sender",
        "search_all_chats",
        {"words": "budget", "sender": "@anna_test"},
    ),
    Row("search_all_sender_no_words", "search_all_chats", {"sender": "@anna_test"}),
    Row(
        "search_all_new_person_as_sender",
        "search_all_chats",
        {"sender": "@new_client_y"},
        refused=True,
    ),
    # search_public_posts (path 6)
    Row("public_posts_hashtag", "search_public_posts", {"hashtag": "#golden"}),
    Row("public_posts_hashtag_limit_1", "search_public_posts", {"hashtag": "golden", "limit": 1}),
    # find_chats (path 8)
    Row("find_by_name", "find_chats", {"text": "New Client"}),
    Row("find_by_canary", "find_chats", {"text": CANARY}),
    Row("find_by_public_name", "find_chats", {"text": "@new_client_y_news"}),
    Row("find_by_person_name", "find_chats", {"text": "@new_client_y"}),
    Row("find_by_short_text", "find_chats", {"text": "Test"}),
    # unread_chats (path 7)
    # list_chats (spec 060): the new chats have the newest messages.
    Row("list_default", "list_chats"),
    Row("list_limit_1", "list_chats", {"limit": 1}),
    Row("list_channels_muted", "list_chats", {"chat_type": "channels", "muted": True}),
    Row("list_archived", "list_chats", {"archived": True}),
    Row("list_drafts", "list_chats", {"only_drafts": True, "draft_text": True}),
    Row("list_draft_text_limit_1", "list_chats", {"draft_text": True, "limit": 1}),
    Row("list_later_part", "list_chats", {"next_part": "9999999999.0.9999999999"}),
    Row("unread_default", "unread_chats"),
    Row("unread_with_muted", "unread_chats", {"include_muted": True}),
    Row("unread_with_muted_limit_1", "unread_chats", {"include_muted": True, "limit": 1}),
    Row("unread_people", "unread_chats", {"chat_type": "people"}),
    Row("unread_groups_limit_1", "unread_chats", {"chat_type": "groups", "limit": 1}),
    # spec 041 (changed on purpose): the overview with messages, by name and by number
    Row("unread_per_chat", "unread_chats", {"per_chat": 3}),
    Row(
        "unread_per_chat_muted_limit_1",
        "unread_chats",
        {"per_chat": 3, "include_muted": True, "limit": 1},
    ),
    Row("unread_per_chat_named", "unread_chats", {"per_chat": 3, "chat": "Test"}),
    Row(
        "unread_per_chat_numbers",
        "unread_chats",
        {"per_chat": 3, "chats": [ANNA.chat_id, Y_PERSON.chat_id, Y_GROUP.chat_id]},
    ),
    Row("unread_per_chat_folder", "unread_chats", {"per_chat": 2, "folder": "All groups"}),
    # unanswered_chats (spec 019; changed on purpose by spec 019)
    Row("unanswered_default", "unanswered_chats"),
    Row("unanswered_limit_1", "unanswered_chats", {"limit": 1}),
    Row("unanswered_since_hours", "unanswered_chats", {"since_hours": 24}),
    Row("unanswered_min_waiting", "unanswered_chats", {"min_waiting_hours": 1}),
    # sent_chats (spec 022; changed on purpose by spec 022)
    Row("sent_default", "sent_chats"),
    Row("sent_limit_1", "sent_chats", {"limit": 1}),
    # changed on purpose by spec 022 (slice 3): the period and "not read only" rows; old
    # value: the two rows above only
    Row("sent_since_hours", "sent_chats", {"since_hours": 24}),
    Row("sent_not_read_only", "sent_chats", {"not_read_only": True}),
    # waiting_chats (spec 028; changed on purpose by spec 028)
    Row("waiting_default", "waiting_chats"),
    Row("waiting_limit_1", "waiting_chats", {"limit": 1}),
    Row("waiting_since_hours", "waiting_chats", {"since_hours": 24}),
    Row("waiting_min_waiting", "waiting_chats", {"min_waiting_hours": 1}),
    # waiting_chats with words (spec 058): the closed people are in no part and no number, and
    # their numbers read like unknown ones; "Anna Test" holds the forward from the new person.
    Row("waiting_words", "waiting_chats", {"per_chat": 3}),
    Row("waiting_words_limit_1", "waiting_chats", {"per_chat": 1, "limit": 1}),
    Row(
        "waiting_words_closed_numbers",
        "waiting_chats",
        {"per_chat": 1, "chats": [Y_PERSON.chat_id, ANNA.chat_id, Y_SENT.chat_id]},
    ),
    # unanswered_mentions (spec 031; changed on purpose by spec 031): the closed group by number
    # answers the same chat-not-found text as a chat that never existed, so no `refused` row.
    Row("mentions_default", "unanswered_mentions"),
    Row("mentions_limit_1", "unanswered_mentions", {"limit": 1}),
    Row("mentions_since_hours", "unanswered_mentions", {"since_hours": 24}),
    Row("mentions_min_waiting", "unanswered_mentions", {"min_waiting_hours": 1}),
    Row("mentions_group_by_number", "unanswered_mentions", {"chat": CLIENT_X.chat_id}),
    Row("mentions_closed_group_by_number", "unanswered_mentions", {"chat": Y_GROUP.chat_id}),
    # Spec 058: the same with the text of each mention.
    Row("mentions_with_text", "unanswered_mentions", {"with_text": True}),
    Row(
        "mentions_with_text_closed_group",
        "unanswered_mentions",
        {"chat": Y_GROUP.chat_id, "with_text": True},
    ),
    # saved_tags (spec 024; changed on purpose by spec 024)
    Row("saved_tags_default", "saved_tags"),
    # saved_by_tag (spec 024; changed on purpose by spec 024)
    Row("saved_by_tag_read_later", "saved_by_tag", {"tag": "Read later"}),
    Row("saved_by_tag_emoji_limit_1", "saved_by_tag", {"tag": "🔥", "limit": 1}),
    Row("saved_by_tag_with_words", "saved_by_tag", {"tag": "⭐", "words": "budget"}),
    # chat_folders (spec 024; changed on purpose by spec 024): the excluded folder's name holds
    # the canary (so a listed excluded folder fails the canary check) and it closes "Boris Test"
    # in "Family" too. No row without the exclusion: the folder would then be listed by design.
    Row(
        "chat_folders_excluded_folder",
        "chat_folders",
        excluded=f"folder: {WORK_FOLDER}\n",
    ),
    # folder_chats (spec 024; changed on purpose by spec 024): "Family" names the new person,
    # "All groups" takes the new group by type; the third row closes "Boris Test" through the
    # excluded folder. Old text: the table ended with the chat_folders row.
    Row("folder_chats_family", "folder_chats", {"folder": "Family"}),
    Row("folder_chats_all_groups_limit_1", "folder_chats", {"folder": "all groups ", "limit": 1}),
    Row(
        "folder_chats_family_excluded_folder",
        "folder_chats",
        {"folder": "Family"},
        excluded=f"folder: {WORK_FOLDER}\n",
    ),
    # people_counts (spec 026; changed on purpose by spec 026): an open group, the new group by
    # number and the new channel by @name. Old text: the table ended with the folder_chats rows.
    Row("people_counts_client_x", "people_counts", {"chat": CLIENT_X.chat_id}),
    Row(
        "people_counts_new_group_by_number",
        "people_counts",
        {"chat": Y_GROUP.chat_id},
        refused=True,
    ),
    Row(
        "people_counts_new_channel_by_name",
        "people_counts",
        {"chat": "@new_client_y_news", "days": 7},
        refused=True,
    ),
    # read_period (spec 026; changed on purpose by spec 026): the same three chats. Reading
    # has no joined test, so the closed channel is refused by the gate alone.
    Row("read_period_sender_in_client_x", "read_period", {"chat": CLIENT_X.chat_id}),
    Row(
        "read_period_new_group_by_number",
        "read_period",
        {"chat": Y_GROUP.chat_id},
        refused=True,
    ),
    Row(
        "read_period_new_channel_by_name",
        "read_period",
        {"chat": "@new_client_y_news", "days": 7},
        refused=True,
    ),
    # poll_voters (spec 026; changed on purpose by spec 026): the same three chats. The poll
    # does not exist in the fake, so the open group answers "No message with this number".
    Row("poll_voters_client_x", "poll_voters", {"chat": CLIENT_X.chat_id, "message": 1}),
    Row(
        "poll_voters_new_group_by_number",
        "poll_voters",
        {"chat": Y_GROUP.chat_id, "message": 1},
        refused=True,
    ),
    Row(
        "poll_voters_new_channel_by_name",
        "poll_voters",
        {"chat": "@new_client_y_news", "message": 1},
        refused=True,
    ),
    # message_reactions (spec 038; changed on purpose by spec 038): the same three chats. The
    # message does not exist in the fake, so the open group answers "No message with this number".
    Row("reactions_client_x", "message_reactions", {"chat": CLIENT_X.chat_id, "message": 1}),
    Row(
        "reactions_new_group_by_number",
        "message_reactions",
        {"chat": Y_GROUP.chat_id, "message": 1},
        refused=True,
    ),
    Row(
        "reactions_new_channel_by_name",
        "message_reactions",
        {"chat": "@new_client_y_news", "message": 1},
        refused=True,
    ),
    # attachment_text (spec 023; changed on purpose by spec 023): a read by number in the closed
    # group, and the text file in "Anna Test" that was forwarded from the new person (its
    # forward line must read like Telegram's own hidden source).
    Row(
        "attachment_group_by_number",
        "attachment_text",
        {"chat": Y_GROUP.chat_id, "messages": [1]},
        refused=True,
    ),
    Row("attachment_forward_in_anna", "attachment_text", {"chat": ANNA.chat_id, "messages": [4]}),
    # Slice 5 of spec 023 (changed on purpose by spec 023): the closed person by number, the
    # excluded chat by number and through an excluded folder, and a file sent by the new person
    # in "Client Project X" (the sender reads "a hidden sender").
    Row(
        "attachment_person_by_number",
        "attachment_text",
        {"chat": Y_PERSON.chat_id, "messages": [1]},
        refused=True,
    ),
    Row(
        "attachment_excluded_by_number",
        "attachment_text",
        {"chat": BORIS.chat_id, "messages": [1]},
        excluded=f"{BORIS.chat_id} Boris Test\n",
    ),
    Row(
        "attachment_excluded_by_folder",
        "attachment_text",
        {"chat": BORIS.chat_id, "messages": [1]},
        excluded=f"folder: {WORK_FOLDER}\n",
    ),
    Row(
        "attachment_sender_in_client_x",
        "attachment_text",
        {"chat": CLIENT_X.chat_id, "messages": [5]},
    ),
    # search_in_files (spec 052; changed on purpose by spec 052): the closed group and person,
    # the excluded chat by number and folder, the forwarded file of "Anna Test" and the file
    # that the new person sent in "Client Project X".
    Row(
        "files_group_by_number",
        "search_in_files",
        {"chat": Y_GROUP.chat_id, "words": "milk"},
        refused=True,
    ),
    Row(
        "files_person_by_number",
        "search_in_files",
        {"chat": Y_PERSON.chat_id, "words": "milk"},
        refused=True,
    ),
    Row(
        "files_excluded_by_number",
        "search_in_files",
        {"chat": BORIS.chat_id, "words": "hello"},
        excluded=f"{BORIS.chat_id} Boris Test\n",
    ),
    Row(
        "files_excluded_by_folder",
        "search_in_files",
        {"chat": BORIS.chat_id, "words": "hello"},
        excluded=f"folder: {WORK_FOLDER}\n",
    ),
    Row("files_forward_in_anna", "search_in_files", {"chat": ANNA.chat_id, "words": "milk"}),
    Row(
        "files_sender_in_client_x", "search_in_files", {"chat": CLIENT_X.chat_id, "words": "hello"}
    ),
    # view_picture (spec 050; changed on purpose by spec 050): the same reads by number.
    Row(
        "picture_group_by_number",
        "view_picture",
        {"chat": Y_GROUP.chat_id, "messages": [1]},
        refused=True,
    ),
    Row("picture_forward_in_anna", "view_picture", {"chat": ANNA.chat_id, "messages": [4]}),
    Row(
        "picture_person_by_number",
        "view_picture",
        {"chat": Y_PERSON.chat_id, "messages": [1]},
        refused=True,
    ),
    Row(
        "picture_excluded_by_number",
        "view_picture",
        {"chat": BORIS.chat_id, "messages": [1]},
        excluded=f"{BORIS.chat_id} Boris Test\n",
    ),
    # voice_text (spec 044; changed on purpose by spec 044): the closed group and person by
    # number, the excluded chat by number and folder, and the forwarded message of "Anna Test".
    # No speech model in these runs: an open chat answers with the question about the download.
    Row(
        "voice_group_by_number",
        "voice_text",
        {"chat": Y_GROUP.chat_id, "messages": [1]},
        refused=True,
    ),
    Row(
        "voice_person_by_number",
        "voice_text",
        {"chat": Y_PERSON.chat_id, "messages": [1]},
        refused=True,
    ),
    Row(
        "voice_excluded_by_number",
        "voice_text",
        {"chat": BORIS.chat_id, "messages": [1]},
        excluded=f"{BORIS.chat_id} Boris Test\n",
    ),
    Row(
        "voice_excluded_by_folder",
        "voice_text",
        {"chat": BORIS.chat_id, "messages": [1]},
        excluded=f"folder: {WORK_FOLDER}\n",
    ),
    Row("voice_forward_in_anna", "voice_text", {"chat": ANNA.chat_id, "messages": [4]}),
    # search_in_voice (spec 057; changed on purpose by spec 057): the same chats.
    Row(
        "voice_search_group_by_number",
        "search_in_voice",
        {"chat": Y_GROUP.chat_id, "words": "milk"},
        refused=True,
    ),
    Row(
        "voice_search_person_by_number",
        "search_in_voice",
        {"chat": Y_PERSON.chat_id, "words": "milk"},
        refused=True,
    ),
    Row(
        "voice_search_excluded_by_number",
        "search_in_voice",
        {"chat": BORIS.chat_id, "words": "hello"},
        excluded=f"{BORIS.chat_id} Boris Test\n",
    ),
    Row(
        "voice_search_excluded_by_folder",
        "search_in_voice",
        {"chat": BORIS.chat_id, "words": "hello"},
        excluded=f"folder: {WORK_FOLDER}\n",
    ),
    Row("voice_search_in_anna", "search_in_voice", {"chat": ANNA.chat_id, "words": "milk"}),
    # list_topics (spec 018; changed on purpose by spec 018): the closed group by number.
    Row("topics_group_by_number", "list_topics", {"chat": Y_GROUP.chat_id}, refused=True),
    Row(
        "topics_draft_text_group_by_number",
        "list_topics",
        {"chat": Y_GROUP.chat_id, "draft_text": True},
        refused=True,
    ),
    # spec 037 (changed on purpose by spec 037): `unread_only` on the closed group.
    Row(
        "topics_unread_group_by_number",
        "list_topics",
        {"chat": Y_GROUP.chat_id, "unread_only": True},
        refused=True,
    ),
    # read_messages and search_chat with `topic` (spec 018; changed on purpose by spec 018):
    # the closed group's refusal comes before any topic rule; an open chat that is no forum.
    Row("read_group_topic", "read_messages", {"chat": Y_GROUP.chat_id, "topic": 2}, refused=True),
    Row("read_anna_topic", "read_messages", {"chat": ANNA.chat_id, "topic": "Trips"}),
    Row(
        "search_chat_group_topic",
        "search_chat",
        {"chat": Y_GROUP.chat_id, "words": CANARY, "topic": 2},
        refused=True,
    ),
    Row("search_chat_anna_topic", "search_chat", {"chat": ANNA.chat_id, "words": "x", "topic": 1}),
    # Spec 029 (changed on purpose by spec 029): windows around search results, in the chat
    # with the forward from the new person ("Anna Test") and the one with its message ("Client
    # Project X"), and in search in all chats (a window never reaches into a closed chat);
    # a folder in the overview and in search in all chats ("Family" names the new person,
    # "All groups" takes the new group by type). Old text: the table ended with the row above.
    Row(
        "search_chat_windows_forward",
        "search_chat",
        {"chat": ANNA.chat_id, "words": "budget", "messages_before": 2, "messages_after": 2},
    ),
    Row(
        "search_chat_windows_sender",
        "search_chat",
        {"chat": CLIENT_X.chat_id, "words": "review", "messages_before": 1, "messages_after": 1},
    ),
    Row(
        "search_all_windows",
        "search_all_chats",
        {"words": "budget", "messages_before": 2, "messages_after": 2},
    ),
    Row(
        "search_all_sender_windows",
        "search_all_chats",
        {"sender": "@anna_test", "messages_before": 1},
    ),
    Row("unread_folder_family", "unread_chats", {"folder": "Family", "include_muted": True}),
    Row(
        "unread_folder_all_groups_limit_1",
        "unread_chats",
        {"folder": "All groups", "limit": 1},
    ),
    Row(
        "search_all_folder_all_groups",
        "search_all_chats",
        {"words": "budget", "folder": "All groups"},
    ),
    Row(
        "search_all_sender_folder_all_groups",
        "search_all_chats",
        {"sender": "@anna_test", "folder": "all groups"},
    ),
    Row(
        "unread_folder_family_excluded_folder",
        "unread_chats",
        {"folder": "Family", "include_muted": True},
        excluded=f"folder: {WORK_FOLDER}\n",
    ),
    # folder_digest (spec 034; changed on purpose by spec 034): "Family" names the new
    # person, "All groups" takes the new group by type; the third row closes "Boris Test"
    # through the excluded folder. Old text: the table ended with the status row.
    Row("folder_digest_family", "folder_digest", {"folder": "Family"}),
    Row("folder_digest_all_groups", "folder_digest", {"folder": "All groups"}),
    Row(
        "folder_digest_family_excluded_folder",
        "folder_digest",
        {"folder": "Family"},
        excluded=f"folder: {WORK_FOLDER}\n",
    ),
    # spec 059: the owner's own messages; an excluded chat changes nothing.
    Row("my_messages_default", "my_messages"),
    Row("chats_in_period_default", "chats_in_period", {"since": "2026-12-01"}),  # spec 076
    Row(
        "my_messages_folder_excluded_folder",
        "my_messages",
        {"folder": "Family"},
        excluded=f"folder: {WORK_FOLDER}\n",
    ),
    Row("status_default", "status"),
    # spec 046: no chat is read; in the tests the download cannot reach the network.
    Row("voice_model_download_default", "voice_model_download"),
    Row("voice_model_status_default", "voice_model_status"),
)


def tools_without_rows(tool_names: Iterable[str], rows: Sequence[Row] = ROWS) -> list[str]:
    """The tools the server offers that the table has no row for."""
    covered = {row.tool for row in rows}
    return sorted(name for name in tool_names if name not in covered)


async def server_tool_names(server: MCPServer) -> list[str]:
    return [tool.name for tool in await server.list_tools()]


def assert_every_tool_has_a_row(tool_names: Iterable[str]) -> None:
    missing = tools_without_rows(tool_names)
    assert not missing, f"tools with no row in the canary matrix: {missing}"


def without_echo(text: str, args: dict[str, object]) -> str:
    """Remove Claude's own words quoted back once ("...")—only those that hold the canary."""
    for value in args.values():
        if isinstance(value, str) and CANARY in value.casefold():
            text = text.replace(f'"{value}"', '""', 1)
    return text


def not_found_texts(row: Row) -> set[str]:
    target = row.args.get("sender", row.args.get("chat"))
    if linked := link_input.parse(str(target)):  # spec 061: the text names what the link names
        target = linked.chat
    return {errors.chat_not_found(str(target)), errors.sender_not_found(str(target))}


# Accepted residual, tech spec R3: "leaves a 60-second window in which the
# name of a just-created chat can show in a forward line". The cached pass lacks the new person,
# so name hiding treats it as outside the account. Strict xfail: if the window is ever closed,
# these cases pass, the xfail fails, and the entry goes.
_R3 = (
    "tech spec R3 (accepted residual): within the 60-second chat-list cache a just-created"
    " chat's name can show in forward and sender lines"
)
ACCEPTED_RESIDUAL_R3: dict[tuple[str, str, str], str] = {
    (name, "review", "cached"): _R3
    for name in (
        "read_forward_in_anna",
        "read_sender_in_client_x",
        "around_forward_in_anna",  # changed on purpose by spec 017
        "around_sender_in_client_x",  # changed on purpose by spec 017
        "replies_forward_in_anna",  # changed on purpose by spec 017
        "replies_sender_in_client_x",  # changed on purpose by spec 017
        "replies_header_in_client_x",  # changed on purpose by spec 017
        "attachment_forward_in_anna",  # changed on purpose by spec 023
        "picture_forward_in_anna",  # changed on purpose by spec 050
        "attachment_sender_in_client_x",  # changed on purpose by spec 023
        "search_chat_forward",
        "search_chat_sender_line",
        "search_all_words",
        "search_all_words_limit_1",
        "search_all_people",
        "search_all_words_and_sender",
        "search_all_sender_no_words",
        "saved_by_tag_read_later",  # changed on purpose by spec 024
        "saved_by_tag_emoji_limit_1",  # changed on purpose by spec 024
        "saved_by_tag_with_words",  # changed on purpose by spec 024
        "read_period_sender_in_client_x",  # changed on purpose by spec 026 (as read_messages)
        "pinned_forward_in_anna",  # changed on purpose by spec 037 (as read_messages)
        "pinned_sender_in_client_x",
        # changed on purpose by spec 029: windows show the same forward and sender lines
        # as the searches above, and a folder keeps the search's own lines
        "search_chat_windows_forward",
        "search_chat_windows_sender",
        "search_all_windows",
        "search_all_sender_windows",
        "search_all_folder_all_groups",
        # changed on purpose by spec 041: the same forward and sender lines as read_messages
        "unread_per_chat",
        "unread_per_chat_muted_limit_1",
        "unread_per_chat_named",
        "unread_per_chat_numbers",
        "unread_per_chat_folder",
        # changed on purpose by spec 058: the same forward line as read_messages
        "waiting_words",
        "waiting_words_limit_1",
        "waiting_words_closed_numbers",
        # spec 034: the digest shows the same forward and sender lines as read_messages. These
        # rows answered nothing (and so passed) while the clock was past their 24-hour period.
        "folder_digest_family",
        "folder_digest_all_groups",
        "folder_digest_family_excluded_folder",
    )
}


def _cases() -> list[object]:
    cases: list[object] = []
    for row in ROWS:
        for scene in ("review", "broken"):
            for cache in ("fresh", "cached"):
                gap = ACCEPTED_RESIDUAL_R3.get((row.name, scene, cache))
                marks = [pytest.mark.xfail(strict=True, reason=gap)] if gap else []
                cases.append(
                    pytest.param(
                        row, scene, cache == "cached", marks=marks, id=f"{row.name}-{scene}-{cache}"
                    )
                )
    return cases


class _DatetimeType(type):
    def __instancecheck__(cls, obj: object) -> bool:
        return isinstance(obj, datetime.datetime)


@pytest.fixture
def one_moment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both runs of a row read the same clock: a heading holds the current minute and a waiting
    time the current hour, so two runs on either side of one would differ. The clock stands just
    after the world's messages, so a default period (`read_period`: 7 days) holds them on any
    day the tests run."""
    moment = WHEN + datetime.timedelta(hours=1)

    class Frozen(datetime.datetime, metaclass=_DatetimeType):
        @classmethod
        def now(cls, tz: datetime.tzinfo | None = None) -> "Frozen":
            local = moment.astimezone(tz)
            return cls.combine(local.date(), local.time(), tz and local.tzinfo)

    module = types.ModuleType("datetime")
    module.__dict__.update(datetime.__dict__)
    module.datetime = Frozen  # type: ignore[attr-defined]
    for target in (digest, morning, my_messages, period_chats, service, waiting):
        monkeypatch.setattr(target, "datetime", module)


@pytest.mark.usefixtures("one_moment")
@pytest.mark.parametrize(("row", "scene", "cached"), _cases())
async def test_matrix_every_tool_equals_world_without_chat(
    tmp_path: Path, row: Row, scene: str, cached: bool
) -> None:
    # Changed on purpose by spec 024: `excluded` passed. Old: the four keys without it.
    kwargs = {
        "scene": scene,
        "cached": cached,
        "tool": row.tool,
        "args": row.args,
        "excluded": row.excluded,
    }
    with_chat = await probe(tmp_path / "with", with_y=True, **kwargs)  # type: ignore[arg-type]
    without = await probe(tmp_path / "without", with_y=False, **kwargs)  # type: ignore[arg-type]
    assert CANARY not in without_echo(with_chat[1], row.args).casefold()
    assert CANARY not in without_echo(without[1], row.args).casefold()
    if with_chat == without:
        return
    # The one stated exception: a refusal in world 1 where world 2 does not know the name.
    assert row.refused, (with_chat, without)
    assert with_chat in {(True, CHAT_NOT_OPEN), (True, PERSON_NOT_OPEN), (True, BROKEN_TEXT)}
    assert without[0] and without[1] in not_found_texts(row)


@pytest.mark.usefixtures("one_moment")
async def test_the_frozen_clock_reaches_the_tools() -> None:
    first = service.datetime.datetime.now(datetime.UTC)
    assert service.datetime.datetime.now(datetime.UTC) == first
    assert digest.datetime.datetime.now(datetime.UTC) == first
    assert waiting.datetime.datetime.now().astimezone() == first
    assert isinstance(datetime.datetime(2026, 1, 1), service.datetime.datetime)


async def test_matrix_covers_every_server_tool(tmp_path: Path) -> None:
    names = await server_tool_names(make_server(FakeTelegram(), tmp_path / "s", [0.0]))
    assert len(names) >= 6
    assert_every_tool_has_a_row(names)
    assert {row.tool for row in ROWS} <= set(names)  # no row for a tool that is gone


async def test_matrix_fails_for_a_tool_with_no_row(tmp_path: Path) -> None:
    """Whoever adds a tool must add its row: a new tool on the real server fails the check."""
    server = make_server(FakeTelegram(), tmp_path / "s", [0.0])

    @server.tool()
    def list_new_things() -> str:
        """A tool added later, with no row in the matrix."""
        return ""

    names = await server_tool_names(server)
    assert tools_without_rows(names) == ["list_new_things"]
    with pytest.raises(AssertionError, match="list_new_things"):
        assert_every_tool_has_a_row(names)


async def test_closed_chat_with_unread_is_refused_and_nothing_marks_read(
    tmp_path: Path,
) -> None:
    """Functional 2.7: a closed chat with unread messages is refused; no request marks it read
    or changes the account, and the closed chat's messages are never asked for."""
    clock = [1000.0]
    fake = build_world(True, "review", clock)
    folder = tmp_path / "w"
    server = make_server(fake, folder, clock)
    (folder / "opened-chats.txt").write_text(REVIEW, encoding="utf-8")
    assert not (await call(server, "read_messages", chat=ANNA.chat_id))[0]  # seeds
    for chat in Y_CHATS:
        fake.add_chat(chat)
    clock[0] += 1000
    assert Y_PERSON.unread is not None and Y_PERSON.unread.count > 0
    assert await call(server, "read_messages", chat=Y_PERSON.chat_id) == (True, CHAT_NOT_OPEN)
    assert fake.write_requests == []
    names = [name for name, _ in fake.calls]
    assert not any(word in name for name in names for word in ("mark", "history", "send"))
    reads = [args for name, args in fake.calls if name in ("read_messages", "search_messages")]
    assert all(args[0] not in Y_IDS for args in reads)


def test_read_only_allowlist_has_no_new_entry() -> None:
    """Tech spec 4.1: the read-only guard gains no entry. The values are those on `main`
    (tests/test_read_only.py); a new allowed name or a dropped write word
    fails here."""
    import test_read_only

    # Changed on purpose by spec 061: the two data fields of a message.
    expected = {"send_code_request", "send_code", "forward", "edit_date", "edit_hide"}
    assert expected == test_read_only._ALLOWED
    assert len(test_read_only._WRITE_WORDS) == 32
    assert test_read_only._WRITE_PREFIXES == (
        "set",
        "update",
        "create",
        "save",
        "start",
        "add",
        "remove",
    )


async def test_unanswered_canary_shows_without_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spec 019, row v: the new tool's rows can fail. With the gate removed by a test double,
    the canary person (last message theirs) shows in the answer of `unanswered_chats`."""
    clock = [0.0]
    fake = build_world(True, "review", clock)
    server = make_server(fake, tmp_path / "w", clock)
    (tmp_path / "w" / "opened-chats.txt").write_text(REVIEW, encoding="utf-8")
    assert not (await call(server, "read_messages", chat=ANNA.chat_id))[0]  # seeds
    for chat in Y_CHATS:
        fake.add_chat(chat)
    clock[0] += 1000
    guarded = await call(server, "unanswered_chats")
    assert CANARY not in guarded[1]
    monkeypatch.setattr(access.Access, "filter", lambda self, chats: list(chats))
    clock[0] += 1000
    open_door = await call(server, "unanswered_chats")
    assert CANARY in open_door[1]


async def test_sent_canary_shows_without_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spec 022, row x: the new tool's rows can fail. With the gate removed by a test double,
    the canary person (last message the owner's) shows in the answer of `sent_chats`."""
    clock = [0.0]
    fake = build_world(True, "review", clock)
    server = make_server(fake, tmp_path / "w", clock)
    (tmp_path / "w" / "opened-chats.txt").write_text(REVIEW, encoding="utf-8")
    assert not (await call(server, "read_messages", chat=ANNA.chat_id))[0]  # seeds
    for chat in Y_CHATS:
        fake.add_chat(chat)
    clock[0] += 1000
    guarded = await call(server, "sent_chats")
    assert CANARY not in guarded[1]
    monkeypatch.setattr(access.Access, "filter", lambda self, chats: list(chats))
    clock[0] += 1000
    open_door = await call(server, "sent_chats")
    assert CANARY in open_door[1]


async def test_window_and_folder_canary_shows_without_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spec 029: the new rows can fail. With the gate removed by a test double, the canary
    group shows in the overview of "All groups" and in a search with windows."""
    clock = [0.0]
    fake = build_world(True, "review", clock)
    server = make_server(fake, tmp_path / "w", clock)
    (tmp_path / "w" / "opened-chats.txt").write_text(REVIEW, encoding="utf-8")
    assert not (await call(server, "read_messages", chat=ANNA.chat_id))[0]  # seeds
    for chat in Y_CHATS:
        fake.add_chat(chat)
    clock[0] += 1000
    probes = (
        ("unread_chats", {"folder": "All groups", "include_muted": True}),
        ("search_all_chats", {"words": "budget", "messages_before": 1}),
    )
    for tool, args in probes:
        guarded = await call(server, tool, **args)
        assert CANARY not in guarded[1].casefold()
    monkeypatch.setattr(access.Access, "is_closed", lambda self, chat: False)  # no gate
    for tool, args in probes:
        clock[0] += 1000
        open_door = await call(server, tool, **args)
        assert CANARY in open_door[1].casefold(), (tool, open_door)


# --- Rows with an excluded topic (changed on purpose by spec 018) ------------------------
# World A: "Family Forum" with "Medical" (3) excluded by a `topic:` line; its messages hold
# the canary. World B: the same forum where "Medical" never existed. Every answer must be
# equal, except where Claude names the excluded topic or one of its messages (world A
# refuses with the excluded text, world B says "not found"), and the overview, whose line in
# world A carries the spec 018 note (functional 2.5).

TOPIC_NOTE = "  (a topic is excluded; the count may include it)"


def topic_world(excluded: bool, folder: Path) -> MCPServer:
    from test_forum_topics_privacy import FORUM, MEDICAL_LINE, scene

    secrets_store.save(CREDS)
    fake = scene()
    if not excluded:
        del fake.topics[FORUM.chat_id][3]
        fake.messages[FORUM.chat_id] = [m for m in fake.messages[FORUM.chat_id] if m.topic_id != 3]
        fake.global_pages[None] = GlobalPage((), None, True)
    folder.mkdir()
    path = folder / "excluded-chats.txt"
    path.write_text(MEDICAL_LINE if excluded else "", encoding="utf-8")
    (folder / "opened-chats.txt").touch()  # required; empty = mode A

    async def no_sleep(_: float) -> None:
        return None

    return build_server(lambda _creds: fake, no_sleep, path)


def _topic_rows() -> list[object]:
    from test_forum_topics_privacy import ANNA, CANARY, FORUM

    forum = FORUM.chat_id
    rows: list[tuple[str, dict[str, object], bool]] = [
        ("read_messages", {"chat": forum}, False),
        ("read_messages", {"chat": forum, "topic": 2}, False),
        ("read_messages", {"chat": forum, "topic": 3}, True),
        ("read_messages", {"chat": forum, "topic": "Medical"}, True),
        ("search_chat", {"chat": forum, "words": CANARY}, False),
        ("search_chat", {"chat": forum, "words": "reply"}, False),
        ("search_chat", {"chat": forum, "sender": ANNA.chat_id}, False),
        ("search_all_chats", {"words": CANARY}, False),
        ("search_all_chats", {"sender": ANNA.chat_id}, False),
        ("read_around", {"chat": forum, "message": 28}, False),
        ("read_around", {"chat": forum, "message": 29}, True),
        ("read_replies", {"chat": forum, "message": 30}, False),
        ("list_topics", {"chat": forum}, False),
        ("list_topics", {"chat": forum, "draft_text": True}, False),
        ("list_chats", {"only_drafts": True, "draft_text": True}, False),
        ("find_chats", {"text": "Family"}, False),
        ("unread_chats", {}, False),
        ("unanswered_chats", {}, False),
    ]
    return [
        pytest.param(tool, args, refused, id=f"topic-{tool}-{i}")
        for i, (tool, args, refused) in enumerate(rows)
    ]


@pytest.mark.parametrize(("tool", "args", "refused"), _topic_rows())
async def test_matrix_excluded_topic_equals_world_without_topic(
    tmp_path: Path, tool: str, args: dict[str, object], refused: bool
) -> None:
    with_topic = await call(topic_world(True, tmp_path / "a"), tool, **args)
    without = await call(topic_world(False, tmp_path / "b"), tool, **args)
    assert "CANARY" not in without_echo(with_topic[1], args).replace('"CANARY"', "")
    assert "Medical" not in with_topic[1]
    if refused:
        assert with_topic == (
            True,
            "This topic is excluded by the owner, so it cannot be read.",
        ), with_topic
        return
    assert with_topic[1].replace(TOPIC_NOTE, "") == without[1].replace(TOPIC_NOTE, "")
    assert with_topic[0] == without[0]


async def test_waiting_canary_shows_without_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spec 028: the `waiting_chats` rows can fail. With the gate removed by a test double, both
    canary people (one waits for the owner, one the owner waits for) show in the answer."""
    clock = [0.0]
    fake = build_world(True, "review", clock)
    server = make_server(fake, tmp_path / "w", clock)
    (tmp_path / "w" / "opened-chats.txt").write_text(REVIEW, encoding="utf-8")
    assert not (await call(server, "read_messages", chat=ANNA.chat_id))[0]  # seeds
    for chat in Y_CHATS:
        fake.add_chat(chat)
    clock[0] += 1000
    guarded = await call(server, "waiting_chats")
    assert CANARY not in guarded[1]
    monkeypatch.setattr(access.Access, "filter", lambda self, chats: list(chats))
    clock[0] += 1000
    open_door = (await call(server, "waiting_chats"))[1]
    you, them = open_door.split(errors.WAITING_FOR_THEM)
    assert Y_PERSON.name in you
    assert Y_SENT.name in them


async def test_waiting_words_canary_shows_without_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spec 058: the `per_chat` rows can fail. With the gate removed by a test double, the
    message of the canary person is read and shown; with it, no request is sent for the chat."""
    clock = [0.0]
    fake = build_world(True, "review", clock)
    server = make_server(fake, tmp_path / "w", clock)
    (tmp_path / "w" / "opened-chats.txt").write_text(REVIEW, encoding="utf-8")
    assert not (await call(server, "read_messages", chat=ANNA.chat_id))[0]  # seeds
    for chat in Y_CHATS:
        fake.add_chat(chat)
    clock[0] += 1000
    fake.calls.clear()
    guarded = (await call(server, "waiting_chats", per_chat=3))[1]
    assert CANARY not in guarded
    assert {args[0] for name, args in fake.calls if name == "read_messages"} == {
        ANNA.chat_id,
        BORIS.chat_id,
    }
    monkeypatch.setattr(access.Access, "is_unavailable", lambda self, chat: False)
    clock[0] += 1000
    open_door = (await call(server, "waiting_chats", per_chat=3))[1]
    assert Y_PERSON_MSG.text in open_door
    assert Y_SENT.name in open_door
