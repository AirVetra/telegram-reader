"""A fake Telegram client for tests: scripted results and errors, a call log."""

import asyncio
import dataclasses
import datetime
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from tg_reader import secrets_store
from tg_reader.access import FolderRule, Readable
from tg_reader.errors import TgError
from tg_reader.tags import tag_label
from tg_reader.telegram.models import (
    ActivityItem,
    ActivityPage,
    AfterChunk,
    AttachmentFacts,
    CallInfo,
    ChatFacts,
    ChatInfo,
    ChatKind,
    CommentsPage,
    CommonChatsPage,
    Content,
    ContentPage,
    DraftInfo,
    GlobalPage,
    GroupSuccessors,
    Me,
    Member,
    MentionsPage,
    MessageInfo,
    MessagePage,
    NotifyDefaults,
    OutboxRead,
    PersonFacts,
    PinnedPage,
    PollFacts,
    PollVote,
    PollVotesPage,
    PostsCursor,
    PostsPage,
    PostsQuota,
    PublicChat,
    QrToken,
    ReactionEntry,
    ReactionFacts,
    ReactionListPage,
    ReadMark,
    SavedTag,
    ScheduledItem,
    SearchCursor,
    SimilarChannels,
    TopicInfo,
    TopicsCursor,
    TopicSearchPage,
    TopicsPage,
    UnreadReactionsPage,
    UnreadState,
    topic_of,
)

# Test helper: this process must never reach the real macOS Keychain, also when a script
# imports this module outside pytest (see `secrets_store.forbid_real_keychain`).
secrets_store.forbid_real_keychain()

FAKE_USER_ID = 123456789  # the signed-in user number of `FakeTelegram.me`


@dataclass(frozen=True)
class FakeFile:
    """The file behind a message of `FakeTelegram` (spec 023): its bytes, how long the fetch
    takes (seconds, really slept) and an error to raise instead of delivering it."""

    content: bytes = b""
    delay: float = 0.0
    fail: TgError | None = None


def _cursor_signature(cursor: PostsCursor | None) -> tuple[object, ...] | None:
    """Compare cursors by value: Telethon input peers are not hashable, so a test keys its
    pages with a hashable stand-in and the service sends a real peer."""
    if cursor is None:
        return None
    peer = cursor.peer
    return (
        cursor.rate,
        cursor.offset_id,
        getattr(peer, "channel_id", peer),
        getattr(peer, "access_hash", None),
    )


def unread_chat(
    chat_id: int,
    kind: ChatKind,
    name: str,
    *,
    count: int = 0,
    mentions: int = 0,
    marked_unread: bool = False,
    last: datetime.datetime | None = None,
    mute: bool | None = None,
    archived: bool = False,
    username: str | None = None,
    last_out: bool | None = None,
    last_signup: bool = False,
    deleted: bool = False,
    last_id: int | None = None,
    last_service: bool = False,
    outbox_read_max: int | None = None,
    last_call: CallInfo | None = None,
) -> ChatInfo:
    """A chat as the dialog pass builds it, with its unread state (spec 006)."""
    state = UnreadState(
        count,
        mentions,
        marked_unread,
        last,
        mute,
        last_out,
        last_signup,
        last_id,
        last_service,
        outbox_read_max,
        last_call=last_call,
    )
    return ChatInfo(chat_id, kind, name, username, archived, unread=state, deleted=deleted)


@dataclass(frozen=True)
class FakeTopic:
    """One topic of a simulated forum group (spec 018)."""

    name: str
    locked: bool = False
    last_date: datetime.datetime | None = None
    deleted: bool = False
    unread: int | None = 0  # spec 037; None: Telegram gave no counts
    mentions: int | None = 0
    hidden: bool = False
    draft: DraftInfo | None = None  # spec 060


def of_content(message: MessageInfo, content: Content) -> bool:
    """Telegram's rule of a type, as the fake reads it from the message (spec 042)."""
    label = message.media_label or ""
    match content:
        case Content.LINKS:
            return bool(message.links)
        case Content.FILES:
            return label.startswith("[file")
        case Content.PHOTOS:
            return label == "[photo]"
        case Content.VOICE:
            return label.startswith(("[voice message", "[video message"))


class FakeTelegram:
    """Implements `TelegramPort`. No network, no real account.

    Script a result by setting an attribute; script an error by putting an
    exception in `errors[method_name]` (raised once, then cleared).
    """

    def __init__(self) -> None:
        self.me: Me | None = Me("Test", "User", "+10000001234", FAKE_USER_ID)
        self.password_needed = False
        self.code_hash = "hash-1"
        self.session = "fake-session"
        self.logout_result = True
        self.dialogs: list[ChatInfo] = []
        self.folders: list[FolderRule] = []
        self.notify_defaults_value = NotifyDefaults(False, False, False)
        self.public: dict[str, ChatInfo] = {}  # resolve_public results by @name (no "@")
        self.senders: dict[str, ChatInfo] = {}  # resolve_sender results by @name (no "@")
        self.messages: dict[int, list[MessageInfo]] = {}  # per chat id, newest first
        # Channel number -> its discussion group's number (spec 017). A thread request in such
        # a channel answers from the discussion group's messages (the comments), as Telegram
        # does: another chat, which the service must never ask for.
        self.discussions: dict[int, int] = {}
        # Spec 043: the comments of one post by (channel number, post number), newest first.
        self.comments: dict[tuple[int, int], list[MessageInfo]] = {}
        # What the answer's group entity says of the owner's membership, by group number; an
        # unscripted group: a member when it is in `dialogs`. `None`: the entity is missing.
        self.group_member: dict[int, bool | None] = {}
        # A scripted page by (channel number, post number, paging number), for the odd ones.
        self.comment_pages: dict[tuple[int, int, int | None], CommentsPage] = {}
        # Global-search pages by the cursor that asks for them (None = the first page).
        # An unscripted cursor gets an empty, exhausted page.
        self.global_pages: dict[SearchCursor | None, GlobalPage] = {}
        self.on_global_page: Callable[[], None] | None = None  # e.g. advance a fake clock
        self.on_scan: Callable[[], None] | None = None  # per message looked at by search_messages
        # Hashtag-post pages by the cursor that asks for them (None = the first page).
        self.posts_pages: dict[PostsCursor | None, PostsPage] = {}
        self.on_posts_page: Callable[[], None] | None = None
        # Spec 065: the answer to the question about free word searches (None: unclear), and
        # an action to run when it is asked (for example advance a fake clock).
        self.quota: PostsQuota | None = PostsQuota(10, 10, False, None)
        self.on_posts_quota: Callable[[], None] | None = None
        # Chats shared with a sender: sender number -> chat numbers, in Telegram's order.
        self.common_chats: dict[int, list[int]] = {}
        self.session_count = 1
        self.errors: dict[str, TgError] = {}
        # Per-method sequence of outcomes, one per call: an error, or None to succeed.
        self.sequences: dict[str, list[TgError | None]] = {}
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self.qr_url = "tg://login?token=SYNTHETIC"
        self.qr_expires_in = 30.0
        # One outcome per `qr_wait` call: `Me`, `None` (two-step password needed) or an
        # error to raise (for example `QrExpired`). An empty list means "succeed with `me`".
        self.qr_results: list[Me | TgError | None] = []
        self.qr_start_count = 0
        # Requests that would mark a chat read or change the account. The fake has no such
        # method, so this stays empty; a test that adds one must log it here.
        self.write_requests: list[tuple[str, tuple[object, ...]]] = []
        self.peers_loaded: list[dict[int, object]] = []  # each `load_peers` argument
        # Read time answers by chat number (spec 022); an unscripted chat gets OutboxRead(None).
        self.outbox_reads: dict[int, OutboxRead | TgError] = {}
        # Tags of Saved Messages in Telegram's order (spec 024). Script `TagsNeedPremium` with
        # `errors["list_saved_tags"]`.
        self.saved_tags: list[SavedTag] = []
        # Tag keys per message id of Saved Messages, in message order (spec 024). Script
        # `TagsNeedPremium` with `errors["search_tagged"]`.
        self.message_tags: dict[int, tuple[str, ...]] = {}
        # Spec 023: facts and file bytes by (chat number, message number). Facts not scripted
        # are built from the message in `messages` (a file label gives a file with no name).
        self.facts: dict[tuple[int, int], AttachmentFacts] = {}
        self.files: dict[tuple[int, int], FakeFile] = {}
        self.pictures: dict[tuple[int, int, str], FakeFile] = {}  # spec 050
        # Spec 018: the topic table per forum chat number -> topic number -> topic. The forum
        # flag lives on `ChatInfo.forum`, the topic number on `MessageInfo.topic_id`.
        self.topics: dict[int, dict[int, FakeTopic]] = {}
        # Counting facts per chat number, newest first (spec 026): reactions, forwards,
        # deleted reply targets (a `reply_to` with no item) and service events are all data.
        self.activity: dict[int, list[ActivityItem]] = {}
        # Polls by (chat number, message number); a message with no entry is not found (spec 026).
        self.polls: dict[tuple[int, int], PollFacts] = {}
        # Pinned messages per chat number, newest first (spec 037): the fake's answer to the
        # pinned search. It does not drop excluded topics: the service must do that itself.
        self.pinned: dict[int, list[MessageInfo]] = {}
        # Spec 040: the whole rich post by (chat number, message number), the answer to the
        # one request for the rest; no entry means Telegram gives nothing.
        self.rest: dict[tuple[int, int], MessageInfo] = {}
        # "Messages that mention me" hits per chat number, newest first (spec 031): the fake's
        # answer to one group's mention search; an unscripted chat has none. `min_date` is not
        # applied here: the service filters the period itself, as it must when Telegram
        # ignores `min_date`. Excluded topics are dropped like the reader does.
        self.mentions_hits: dict[int, list[MessageInfo]] = {}
        self.on_mentions_page: Callable[[], None] | None = None  # e.g. advance a fake clock
        # Voters by (chat number, message number): (option key, voter) in Telegram's order.
        # Script `BroadcastForbidden` or `PollVoteRequired` with `errors["poll_votes_page"]`.
        # Each page call is recorded in `calls`; the fake has no method that votes.
        self.poll_voters: dict[tuple[int, int], list[tuple[bytes, PollVote]]] = {}
        # Spec 038: reaction facts by (chat number, message number); no entry is no message.
        self.reactions: dict[tuple[int, int], ReactionFacts] = {}
        # Spec 062: the facts of a group or channel by chat number.
        self.chat_facts_by: dict[int, ChatFacts] = {}
        # Spec 071: the facts of a person by chat number.
        self.person_facts_by: dict[int, PersonFacts] = {}
        self.public_chats: tuple[PublicChat, ...] = ()  # spec 062: the answer of any words
        self.similar_by: dict[int, SimilarChannels] = {}  # spec 075
        self.read_by: dict[tuple[int, int], tuple[ReadMark, ...]] = {}  # spec 073
        self.members_by: dict[int, dict[int, Member]] = {}
        self.reaction_pages: dict[int, Any] = {}  # spec 074: page, error or {offset_id: page}
        self.scheduled: dict[int, tuple[ScheduledItem, ...]] = {}  # spec 062, by chat number
        # Spec 038: the people of each message, in Telegram's order, paged by a number offset.
        self.reaction_lists: dict[tuple[int, int], list[ReactionEntry]] = {}

    def add_chat(self, chat: ChatInfo) -> None:
        """A chat appears between two calls (a new dialog)."""
        self.dialogs.append(chat)

    def remove_chat(self, chat_id: int) -> None:
        """A chat disappears between two calls (left, deleted)."""
        self.dialogs = [c for c in self.dialogs if c.chat_id != chat_id]

    def _record(self, name: str, *args: object) -> None:
        self.calls.append((name, args))
        error = self.errors.pop(name, None)
        if error is None and self.sequences.get(name):
            error = self.sequences[name].pop(0)
        if error is not None:
            raise error

    async def connect(self) -> None:
        self._record("connect")

    async def get_me(self) -> Me | None:
        self._record("get_me")
        return self.me

    async def send_code(self, phone: str) -> str:
        self._record("send_code", phone)
        return self.code_hash

    async def sign_in_code(self, phone: str, code: str, code_hash: str) -> Me | None:
        self._record("sign_in_code", phone, code, code_hash)
        return None if self.password_needed else self.me

    async def sign_in_password(self, password: str) -> Me:
        self._record("sign_in_password", password)
        assert self.me is not None
        return self.me

    async def qr_start(self) -> QrToken:
        self._record("qr_start")
        self.qr_start_count += 1
        return QrToken(self.qr_url, self.qr_expires_in)

    async def qr_wait(self, timeout: float) -> Me | None:  # noqa: ASYNC109 - mirrors Telethon wait()
        self._record("qr_wait", timeout)
        if not self.qr_results:
            return self.me
        outcome = self.qr_results.pop(0)
        if isinstance(outcome, TgError):
            raise outcome
        return outcome

    async def list_dialogs(self) -> list[ChatInfo]:
        self._record("list_dialogs")
        return list(self.dialogs)

    def upgraded_groups(self) -> dict[int, int]:
        return {}

    async def group_successors(self, numbers: Sequence[int]) -> GroupSuccessors:
        """No group was upgraded: every number that is asked has no new one (spec 055)."""
        self._record("group_successors", tuple(numbers))
        return GroupSuccessors({}, frozenset(numbers))

    async def list_folders(self) -> list[FolderRule]:
        self._record("list_folders")
        return list(self.folders)

    async def notify_defaults(self) -> NotifyDefaults:
        self._record("notify_defaults")
        return self.notify_defaults_value

    async def resolve_public(self, username: str) -> ChatInfo | None:
        self._record("resolve_public", username)
        return self.public.get(username)

    async def resolve_sender(self, username: str) -> ChatInfo | None:
        self._record("resolve_sender", username)
        return self.senders.get(username)

    async def read_messages(
        self,
        chat: Readable,
        *,
        limit: int,
        before: int | None,
        since: datetime.datetime | None,
        topic: int | None = None,
        after: int | None = None,
    ) -> MessagePage:
        # The chat id is logged so tests can assert an excluded chat never reaches the reader.
        # Old tests see the four old values; a call with a topic also records it (spec 018).
        # A call with a read mark records it last (spec 041).
        mark = () if after is None else (after,)
        if topic is None:
            self._record("read_messages", chat.chat.chat_id, limit, before, since, *mark)
        else:
            self._record("read_messages", chat.chat.chat_id, limit, before, since, topic, *mark)
        found = [
            m
            for m in self.messages.get(chat.chat.chat_id, [])
            if (before is None or m.id < before)
            and (since is None or m.date >= since)
            and (after is None or m.id > after)
            and (topic is None or topic_of(chat.chat, m) == topic)
        ]
        if topic is None and chat.skip_topics:
            return _skipping_topics(chat, found, limit)
        found = [m for m in found if chat.allows(m)]
        older = (
            after is not None
            and since is not None
            and any(
                m.id > after and m.date < since for m in self.messages.get(chat.chat.chat_id, [])
            )
        )
        return MessagePage(tuple(found[:limit]), len(found) > limit or older)

    async def messages_up_to(
        self, chat: Readable, *, message: int, limit: int
    ) -> tuple[MessageInfo, ...]:
        self._record("messages_up_to", chat.chat.chat_id, message, limit)
        found = [m for m in self.messages.get(chat.chat.chat_id, []) if m.id <= message]
        return tuple(found[:limit])

    async def full_rich(self, chat: Readable, *, message: int) -> MessageInfo | None:
        self._record("full_rich", chat.chat.chat_id, message)
        return self.rest.get((chat.chat.chat_id, message))

    async def messages_after(
        self, chat: Readable, *, after: int, limit: int, thread: int | None = None
    ) -> AfterChunk:
        self._record("messages_after", chat.chat.chat_id, after, limit, thread)
        source = chat.chat.chat_id
        if thread is not None:
            source = self.discussions.get(source, source)
        found = [
            m
            for m in reversed(self.messages.get(source, []))
            if m.id > after and (thread is None or _in_thread(m, thread))
        ][:limit]
        return AfterChunk(tuple(found), len(found) < limit)

    async def comments_page(
        self, chat: Readable, *, post: int, group: int, before: int | None, limit: int
    ) -> CommentsPage:
        self._record("comments_page", chat.chat.chat_id, post, group, before, limit)
        scripted = self.comment_pages.get((chat.chat.chat_id, post, before))
        if scripted is not None:
            return scripted
        found = [
            m
            for m in self.comments.get((chat.chat.chat_id, post), [])
            if before is None or m.id < before
        ]
        asked = min(limit + 1, 100)
        page = found[:asked]
        more = len(page) > limit or len(page) == asked == 100
        joined = any(c.chat_id == group for c in self.dialogs)
        answer = CommentsPage(tuple(page[:limit]), more)
        # `replace` keeps the fake usable before the field exists (the failing run).
        if "member" in {f.name for f in dataclasses.fields(CommentsPage)}:
            answer = dataclasses.replace(answer, member=self.group_member.get(group, joined))
        return answer

    async def attachment_facts(self, chat: Readable, *, message: int) -> AttachmentFacts | None:
        self._record("attachment_facts", chat.chat.chat_id, message)
        key = (chat.chat.chat_id, message)
        if key in self.facts:
            return self.facts[key]
        found = next((m for m in self.messages.get(key[0], []) if m.id == message), None)
        if found is None:
            return None
        return self._facts_of(key[0], found)

    def _facts_of(self, chat_id: int, found: MessageInfo) -> AttachmentFacts:
        if (chat_id, found.id) in self.facts:
            return self.facts[(chat_id, found.id)]
        label = found.media_label or ""
        # Spec 025: labels carry a length and a size, so match the word, not the whole label.
        has_file = label.startswith(("[file", "[video]", "[video:", "[audio]", "[audio:"))
        return AttachmentFacts(found, has_file, None, None, False, False)

    async def fetch_file(self, chat: Readable, *, message: int, max_bytes: int) -> bytes | None:
        self._record("fetch_file", chat.chat.chat_id, message, max_bytes)
        file = self.files.get((chat.chat.chat_id, message))
        if file is None:
            raise TgError("FileNotFound")
        if file.delay:
            await asyncio.sleep(file.delay)
        if file.fail is not None:
            raise file.fail
        return None if len(file.content) > max_bytes else file.content

    async def fetch_picture(
        self, chat: Readable, *, message: int, size: str, max_bytes: int
    ) -> bytes | None:
        self._record("fetch_picture", chat.chat.chat_id, message, size, max_bytes)
        file = self.pictures.get((chat.chat.chat_id, message, size))
        if file is None:
            raise TgError("FileNotFound")
        if file.delay:
            await asyncio.sleep(file.delay)
        if file.fail is not None:
            raise file.fail
        return None if len(file.content) > max_bytes else file.content

    async def first_in_period(self, chat: Readable, *, start: datetime.datetime) -> int | None:
        self._record("first_in_period", chat.chat.chat_id, start)
        dated = [m for m in self.messages.get(chat.chat.chat_id, []) if m.date >= start]
        return min((m.id for m in dated), default=None)

    async def search_messages(
        self,
        chat: Readable,
        *,
        words: str | None,
        limit: int,
        sender: int | None = None,
        since: datetime.datetime | None = None,
        before: datetime.datetime | None = None,
        should_stop: Callable[[], bool] | None = None,
        scan_limit: int = 3000,
    ) -> MessagePage:
        # Old tests see the three old values; a call with a new limit also records the others.
        if sender is None and since is None and before is None:
            self._record("search_messages", chat.chat.chat_id, words, limit)
        else:
            self._record("search_messages", chat.chat.chat_id, words, limit, sender, since, before)
        needles = (words or "").casefold().split()
        found: list[MessageInfo] = []
        scanned = 0
        for m in self.messages.get(chat.chat.chat_id, []):
            if not all(n in m.text.casefold() for n in needles):
                continue  # Telegram's own search never returns it
            if before is not None and m.date >= before:
                continue
            if since is not None and m.date < since:
                break
            scanned += 1
            by_sender = sender is None or (
                m.sender_source is not None and m.sender_source.chat_id == sender
            )
            if by_sender and chat.allows(m):  # the reader skips excluded topics (spec 018)
                if len(found) == limit:
                    second = m.date.replace(microsecond=0)
                    split = bool(found) and found[-1].date.replace(microsecond=0) == second
                    return MessagePage(tuple(found), True, not_shown_at=second if split else None)
                found.append(m)
            if self.on_scan is not None:
                self.on_scan()
            if (should_stop is not None and should_stop()) or scanned >= scan_limit:
                return MessagePage(tuple(found), True, m.date)
        return MessagePage(tuple(found), False)

    async def content_page(
        self,
        chat: Readable,
        *,
        content: Content,
        words: str | None,
        sender: int | None,
        offset_id: int,
        min_date: datetime.datetime | None,
        max_date: datetime.datetime | None,
    ) -> ContentPage:
        """Pages of 100 messages of one type from `messages`, newest first (spec 042). Excluded
        topics are dropped like the reader does; `oldest` covers the dropped ones too."""
        self._record(
            "content_page", chat.chat.chat_id, content, words, sender, offset_id, min_date, max_date
        )
        needles = (words or "").casefold().split()

        def by_sender(m: MessageInfo) -> bool:
            source = m.sender_source
            return sender is None or (source is not None and source.chat_id == sender)

        found = [
            m
            for m in self.messages.get(chat.chat.chat_id, [])
            if of_content(m, content)
            and all(n in m.text.casefold() for n in needles)
            and (offset_id == 0 or m.id < offset_id)
            and (min_date is None or m.date > min_date)
            and (max_date is None or m.date <= max_date)
        ]
        page = found[:100]
        following = page[-1].id if len(found) > 100 else None
        oldest = page[-1].date if page else None
        kept = tuple(m for m in page if chat.allows(m) and by_sender(m))
        facts: tuple[AttachmentFacts, ...] = ()
        if content in (Content.FILES, Content.VOICE):  # the facts of `attachment_facts`
            facts = tuple(self._facts_of(chat.chat.chat_id, m) for m in kept)
        return ContentPage(kept, following, oldest, facts, received=len(page))

    async def search_global_page(
        self,
        words: str,
        *,
        chat_type: str | None,
        min_date: datetime.datetime | None,
        max_date: datetime.datetime | None,
        cursor: SearchCursor | None,
        limit: int,
        folder_id: int | None = None,
        content: Content | None = None,
    ) -> GlobalPage:
        args = (words, chat_type, min_date, max_date, cursor, limit, folder_id)
        # Old tests see the seven old values; a search by type also records the type.
        self._record("search_global_page", *args, *(() if content is None else (content,)))
        if self.on_global_page is not None:
            self.on_global_page()
        page = self.global_pages.get(cursor, GlobalPage((), None, True))
        if content is None:
            return page
        needles = words.casefold().split()
        hits = tuple(
            hit
            for hit in page.hits
            if of_content(hit.message, content)
            and all(n in hit.message.text.casefold() for n in needles)
        )
        return dataclasses.replace(page, hits=hits)

    async def common_chats_page(self, user: int, *, max_id: int, limit: int) -> CommonChatsPage:
        self._record("common_chats_page", user, max_id, limit)
        ids = self.common_chats.get(user, [])
        end = max_id + limit  # max_id is opaque to the service: here, the index to start from
        return CommonChatsPage(tuple(ids[max_id:end]), end if end < len(ids) else None)

    async def search_posts_page(
        self, hashtag: str, *, cursor: PostsCursor | None, limit: int
    ) -> PostsPage:
        self._record("search_posts_page", hashtag, cursor, limit)
        if self.on_posts_page is not None:
            self.on_posts_page()
        want = _cursor_signature(cursor)
        for key, page in self.posts_pages.items():
            if _cursor_signature(key) == want:
                return page
        return PostsPage((), None, True)

    async def posts_quota(self, words: str) -> PostsQuota | None:
        self._record("posts_quota", words)
        if self.on_posts_quota is not None:
            self.on_posts_quota()
        return self.quota

    async def search_posts_words_page(
        self, words: str, *, cursor: PostsCursor | None, limit: int
    ) -> PostsPage:
        self._record("search_posts_words_page", words, cursor, limit)
        if self.on_posts_page is not None:
            self.on_posts_page()
        want = _cursor_signature(cursor)
        for key, page in self.posts_pages.items():
            if _cursor_signature(key) == want:
                return page
        return PostsPage((), None, True)

    async def outbox_read_date(self, chat_id: int, message_id: int) -> OutboxRead:
        self._record("outbox_read_date", chat_id, message_id)
        outcome = self.outbox_reads.get(chat_id, OutboxRead(None))
        if isinstance(outcome, TgError):
            raise outcome
        return outcome

    async def topic_titles(self, chat_id: int, numbers: tuple[int, ...]) -> dict[int, str]:
        self._record("topic_titles", chat_id, numbers)
        table = self.topics.get(chat_id, {})
        return {n: table[n].name for n in numbers if n in table and not table[n].deleted}

    async def forum_topics(self, chat_id: int, *, cursor: TopicsCursor | None) -> TopicsPage:
        """Pages of 100 over the topic table, newest last message first (no date last, then by
        number); deleted topics take a place in the page but are left out, like Telegram's
        `forumTopicDeleted`. The cursor names the last live topic of the previous page."""
        self._record("forum_topics", chat_id, cursor)
        table = self.topics.get(chat_id, {})
        order = sorted(
            table,
            key=lambda n: (
                table[n].last_date is None,
                -(d.timestamp()) if (d := table[n].last_date) is not None else 0.0,
                n,
            ),
        )
        start = 0 if cursor is None else order.index(cursor.offset_topic) + 1
        raw = order[start : start + 100]
        live = [n for n in raw if not table[n].deleted]
        topics = tuple(
            TopicInfo(
                n,
                table[n].name,
                table[n].locked,
                table[n].last_date,
                table[n].unread,
                table[n].mentions,
                table[n].hidden,
                table[n].draft,
            )
            for n in live
        )
        total = sum(1 for t in table.values() if not t.deleted)
        following = None
        if len(raw) == 100 and len(raw) < total and live:  # as the real reader
            last = table[live[-1]]
            following = TopicsCursor(last.last_date, 0, live[-1])
        return TopicsPage(topics, total, following)

    async def search_topic_page(
        self,
        chat: Readable,
        *,
        topic: int,
        words: str | None,
        sender: int | None,
        offset_id: int,
        max_date: datetime.datetime | None,
    ) -> TopicSearchPage:
        """Pages of 100 matches of one topic, newest first, as Telegram's search with
        `top_msg_id` answers (spec 018): every word, the sender, older than `offset_id`, not
        after `max_date`."""
        self._record(
            "search_topic_page", chat.chat.chat_id, topic, words, sender, offset_id, max_date
        )
        needles = (words or "").casefold().split()
        found = [
            m
            for m in self.messages.get(chat.chat.chat_id, [])
            if topic_of(chat.chat, m) == topic
            and all(n in m.text.casefold() for n in needles)
            and (
                sender is None
                or (m.sender_source is not None and m.sender_source.chat_id == sender)
            )
            and (offset_id == 0 or m.id < offset_id)
            and (max_date is None or m.date <= max_date)
        ]
        page = found[:100]
        return TopicSearchPage(tuple(page), page[-1].id if len(found) > 100 else None)

    async def chat_facts(self, chat: Readable) -> ChatFacts:
        self._record("chat_facts", chat.chat.chat_id)
        return self.chat_facts_by.get(chat.chat.chat_id, ChatFacts())

    async def person_facts(self, person: Readable) -> PersonFacts:
        self._record("person_facts", person.chat.chat_id)
        return self.person_facts_by.get(person.chat.chat_id, PersonFacts())

    async def search_public_chats(self, words: str) -> tuple[PublicChat, ...]:
        self._record("search_public_chats", words)
        return self.public_chats

    async def channel_recommendations(self, chat: Readable) -> SimilarChannels:
        self._record("channel_recommendations", chat.chat.chat_id)
        return self.similar_by.get(chat.chat.chat_id, SimilarChannels((), False))

    async def scheduled_messages(self, chat: Readable) -> tuple[ScheduledItem, ...]:
        self._record("scheduled_messages", chat.chat.chat_id)
        return self.scheduled.get(chat.chat.chat_id, ())

    async def pinned_page(self, chat: Readable, *, offset_id: int) -> PinnedPage:
        """Pages of 100 pinned messages, newest first, older than `offset_id` (spec 037)."""
        self._record("pinned_page", chat.chat.chat_id, offset_id)
        found = [
            m for m in self.pinned.get(chat.chat.chat_id, []) if offset_id == 0 or m.id < offset_id
        ]
        page = found[:100]
        return PinnedPage(tuple(page), page[-1].id if len(page) == 100 else None)

    async def mentions_page(
        self,
        chat: Readable,
        *,
        min_date: datetime.datetime | None,
        offset_id: int,
        limit: int,
        owner_id: int,
        owner_username: str | None,
    ) -> MentionsPage:
        """Pages of `mentions_hits` of one chat, newest first, older than `offset_id`
        (spec 031), paged as the real reader does it (spec 054): the excluded topic is dropped
        from a page, a full page offers a next one, and `total` counts every match."""
        self._record("mentions_page", chat.chat.chat_id, min_date, offset_id, limit)
        if self.on_mentions_page is not None:
            self.on_mentions_page()
        hits = self.mentions_hits.get(chat.chat.chat_id, [])
        page = [m for m in hits if offset_id == 0 or m.id < offset_id][:limit]
        total = sum(1 for m in hits if min_date is None or m.date >= min_date)
        following = page[-1].id if len(page) >= limit else None
        kept = tuple(m for m in page if chat.allows(m))
        return MentionsPage(kept, following, total, len(page))

    def export_peers(self) -> dict[int, object]:
        return {c.chat_id: f"peer-{c.chat_id}" for c in self.dialogs}

    def load_peers(self, peers: dict[int, object]) -> None:
        self.peers_loaded.append(dict(peers))

    async def count_sessions(self, api_id: int) -> int:
        self._record("count_sessions", api_id)
        return self.session_count

    def export_session(self) -> str:
        self.calls.append(("export_session", ()))
        return self.session

    async def log_out(self) -> bool:
        self._record("log_out")
        return self.logout_result

    async def disconnect(self) -> None:
        self._record("disconnect")

    async def list_saved_tags(self) -> tuple[SavedTag, ...]:
        self._record("list_saved_tags")
        return tuple(self.saved_tags)

    async def search_tagged(
        self,
        chat: Readable,
        tag: SavedTag,
        known: tuple[SavedTag, ...],
        *,
        words: str | None,
        limit: int,
        before: datetime.datetime | None,
    ) -> MessagePage:
        self._record("search_tagged", chat.chat.chat_id, tag.key, words, limit, before)
        needles = (words or "").casefold().split()
        found: list[MessageInfo] = []
        for m in self.messages.get(chat.chat.chat_id, []):
            keys = self.message_tags.get(m.id, ())
            if tag.key not in keys or not all(n in m.text.casefold() for n in needles):
                continue
            if before is not None and m.date >= before:
                continue
            if len(found) == limit:
                second = m.date.replace(microsecond=0)
                split = bool(found) and found[-1].date.replace(microsecond=0) == second
                return MessagePage(tuple(found), True, not_shown_at=second if split else None)
            labels = tuple(tag_label(t) for t in known if t.key in keys)
            found.append(dataclasses.replace(m, tags=labels))
        return MessagePage(tuple(found), False)

    async def activity_page(
        self, chat: Readable, *, before: int | None, newest: datetime.datetime | None, limit: int
    ) -> ActivityPage:
        self._record("activity_page", chat.chat.chat_id, before, newest, limit)
        found = [
            i
            for i in self.activity.get(chat.chat.chat_id, [])
            if (before is None or i.id < before) and (newest is None or i.date <= newest)
        ]
        # As the reader: a page is `limit` messages looked at, then excluded topics are dropped.
        shown = [i for i in found[:limit] if (i.topic_id or 1) not in chat.skip_topics]
        return ActivityPage(tuple(shown), len(found) <= limit)

    async def poll_facts(self, chat: Readable, *, message: int) -> PollFacts | None:
        self._record("poll_facts", chat.chat.chat_id, message)
        facts = self.polls.get((chat.chat.chat_id, message))
        if facts is not None and (facts.topic_id or 1) in chat.skip_topics:
            return None  # as the reader: a poll in an excluded topic does not exist
        return facts

    async def reaction_facts(self, chat: Readable, *, message: int) -> ReactionFacts | None:
        self._record("reaction_facts", chat.chat.chat_id, message)
        facts = self.reactions.get((chat.chat.chat_id, message))
        if facts is not None and (facts.topic_id or 1) in chat.skip_topics:
            return None  # as the reader
        return facts

    async def read_marks(self, chat: Readable, *, message: int) -> tuple[ReadMark, ...]:
        self._record("read_marks", chat.chat.chat_id, message)
        return self.read_by.get((chat.chat.chat_id, message), ())

    async def member_names(self, chat: Readable, wanted: frozenset[int]) -> dict[int, Member]:
        self._record("member_names", chat.chat.chat_id, wanted)
        known = self.members_by.get(chat.chat.chat_id, {})
        return {n: m for n, m in known.items() if n in wanted}

    async def unread_reactions(
        self, chat: Readable, *, limit: int, offset_id: int = 0
    ) -> UnreadReactionsPage:
        self._record("unread_reactions", chat.chat.chat_id, limit, offset_id)
        found = self.reaction_pages.get(chat.chat.chat_id, UnreadReactionsPage((), False))
        if isinstance(found, dict):  # one page per `offset_id`
            found = found.get(offset_id, UnreadReactionsPage((), False))
        if isinstance(found, Exception):
            raise found
        return found

    async def reaction_list_page(
        self, chat: Readable, *, message: int, offset: str | None, limit: int
    ) -> ReactionListPage:
        self._record("reaction_list_page", chat.chat.chat_id, message, offset, limit)
        rows = self.reaction_lists.get((chat.chat.chat_id, message), [])
        start = int(offset) if offset else 0
        end = start + limit
        shown = tuple(e for e in rows[start:end] if e.key != "p")  # as the reader
        return ReactionListPage(shown, str(end) if end < len(rows) else None)

    async def poll_votes_page(
        self, chat: Readable, *, message: int, option: bytes | None, offset: str | None, limit: int
    ) -> PollVotesPage:
        self._record("poll_votes_page", chat.chat.chat_id, message, option, offset, limit)
        rows = [
            v
            for key, v in self.poll_voters.get((chat.chat.chat_id, message), [])
            if option is None or key == option
        ]
        start = int(offset) if offset else 0
        end = start + limit
        return PollVotesPage(tuple(rows[start:end]), str(end) if end < len(rows) else None)


READ_SCAN_CAP = 3000  # the reader's cap for a read that skips excluded topics (spec 018)


def _skipping_topics(chat: Readable, newest_first: list[MessageInfo], limit: int) -> MessagePage:
    """A read that skips excluded topics, as the reader does: at most 3,000 messages looked
    at; when the cap stops it, `scanned_to` names the oldest one looked at."""
    found: list[MessageInfo] = []
    for scanned, m in enumerate(newest_first, start=1):
        if chat.allows(m):
            if len(found) == limit:
                return MessagePage(tuple(found), True)
            found.append(m)
        if scanned >= READ_SCAN_CAP:
            return MessagePage(tuple(found), True, scanned_to=m.id)
    return MessagePage(tuple(found), False)


def _in_thread(m: MessageInfo, thread: int) -> bool:
    """As Telegram files it: a message with a thread top belongs to that top's thread only;
    a direct reply to the first message has no top and belongs by its parent."""
    return (m.reply_top if m.reply_top is not None else m.reply_to) == thread
