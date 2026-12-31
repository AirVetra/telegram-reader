"""Plain data types the rest of the tool uses instead of Telethon objects."""

import datetime
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal


class ChatKind(StrEnum):
    """Values are the type words the chat list prints (functional spec 2.6)."""

    SAVED_MESSAGES = "saved messages"
    BOT = "bot"
    PERSON = "person"
    GROUP = "group"
    SUPERGROUP = "supergroup"
    CHANNEL = "channel"


@dataclass(frozen=True)
class GroupSuccessors:
    """What Telegram said about basic groups that are not in the chat list (spec 055):
    `upgraded`: old chat number -> the supergroup's number; `unexplained`: numbers with no
    new number in the answer (removed, left, unknown)."""

    upgraded: dict[int, int] = field(default_factory=dict)
    unexplained: frozenset[int] = frozenset()


@dataclass(frozen=True)
class Me:
    first_name: str
    last_name: str | None
    phone: str
    user_id: int = 0  # Telegram user number; 0 means "not known"
    premium: bool = False  # Telegram Premium; only an explicit True counts (spec 030)
    username: str | None = None  # the owner's own @name, without "@" (spec 031)

    @property
    def full_name(self) -> str:
        return " ".join(part for part in (self.first_name, self.last_name) if part)


@dataclass(frozen=True)
class QrToken:
    """A QR sign-in token. The URL is a short-lived login credential: never shown in repr."""

    url: str = field(repr=False)
    expires_in_seconds: float


class CallResult(StrEnum):
    """Values are the words of a call label (spec 025, functional 2.1)."""

    MISSED = "missed"
    DECLINED = "declined"
    NOT_ANSWERED = "not answered"
    ANSWERED = "answered"


@dataclass(frozen=True, slots=True)
class CallInfo:
    """What a call message says. `result` is `None` when Telegram gives no ending, or one
    that is not in the table of functional 2.1."""

    video: bool
    outgoing: bool
    result: CallResult | None
    duration: int | None


class EventKind(StrEnum):
    """One member per label shape of the service events of functional 2.3 (spec 025)."""

    SELF_JOIN = "joined"
    JOIN_BY_LINK = "joined by an invite link"
    JOIN_BY_REQUEST = "joined after an admin accepted the request"
    ADD = "added"
    LEAVE = "left"
    REMOVE = "removed"
    GROUP_CREATED = "group created"
    CHANNEL_CREATED = "channel created"
    TITLE_CHANGED = "title changed"
    PHOTO_CHANGED = "photo changed"
    PHOTO_REMOVED = "photo removed"
    PIN = "pinned a message"
    VIDEO_CHAT_STARTED = "video chat started"
    VIDEO_CHAT_ENDED = "video chat ended"
    UPGRADED_TO_SUPERGROUP = "upgraded to a supergroup"
    CREATED_FROM_GROUP = "created from a group"
    JOINED_TELEGRAM = "joined Telegram"
    CHECKLIST_MARKED = "checklist items marked"
    CHECKLIST_ADDED = "checklist items added"


@dataclass(frozen=True, slots=True)
class Person:
    """A person named in an event. `name` is `None` when Telegram gave none ("someone");
    `source` is the number and kind only (as `MessageInfo.sender_source`), `None` once hidden."""

    name: str | None
    source: "ChatInfo | None"


@dataclass(frozen=True, slots=True)
class EventInfo:
    """A service event as plain values (spec 025). No Telethon object; names only in `Person`."""

    kind: EventKind
    people: tuple[Person, ...] = ()  # at most five
    others: int = 0  # people beyond the five
    title: str | None = None
    duration: int | None = None
    # Spec 061, checklist events: item numbers only, with the texts of the added items. No
    # field for a person: who marked an item is never read.
    done: tuple[int, ...] = ()
    undone: tuple[int, ...] = ()
    added: tuple[tuple[int, str], ...] = ()


@dataclass(frozen=True, slots=True)
class ChecklistItem:
    """One item of a checklist (spec 061). `number` is Telegram's own item number."""

    number: int
    text: str
    done: bool


@dataclass(frozen=True, slots=True)
class ChecklistInfo:
    """The items of a checklist; its title is in the media label."""

    items: tuple[ChecklistItem, ...] = ()


@dataclass(frozen=True, slots=True)
class PollOption:
    """One option of a poll (spec 025). `votes` is `None` when Telegram gave no count."""

    text: str
    votes: int | None
    chosen: bool  # the owner voted for it
    correct: bool  # a quiz's right answer, when Telegram says which


@dataclass(frozen=True, slots=True)
class PollInfo:
    """A poll as plain values (spec 025). No field for a voter, a name or an explanation, so
    none can reach the answer."""

    quiz: bool
    closed: bool
    multiple: bool
    hide_results: bool
    voters: int | None
    options: tuple[PollOption, ...]


@dataclass(frozen=True, slots=True)
class UnreadState:
    """What the dialog pass says about unread messages of one chat (spec 006)."""

    count: int
    mentions: int
    marked_unread: bool  # the owner marked the chat unread by hand
    last_date: datetime.datetime | None  # date of the last message, aware UTC
    mute: bool | None  # the chat's own setting; None = follows the default of its type
    last_out: bool | None = None  # True: the owner wrote the last message; None: none or unknown
    last_signup: bool = False  # the last message is a "joined Telegram" notice
    last_id: int | None = None  # number of the last message; None: none or unknown
    last_service: bool = False  # the last message is a service message (call, join, ...)
    outbox_read_max: int | None = None  # highest own message the peer has read; None: unknown
    last_call: CallInfo | None = None  # the last message is a call: what it says (spec 025)
    inbox_read_max: int | None = None  # incoming messages up to here are read (spec 041)
    reactions: int = 0  # unread reactions to the owner's messages (spec 074)


@dataclass(frozen=True, slots=True)
class NotifyDefaults:
    """Telegram's notification defaults for the three types of chat (True = muted).

    A default with both `mute_until` and `silent` unset maps to False (not muted).
    """

    users: bool
    groups: bool
    channels: bool


@dataclass(frozen=True, slots=True)
class DraftInfo:
    """Text the owner typed in a chat or topic and did not send (spec 060). The text and the
    links are not in the printed form, so no log or error holds them."""

    text: str = field(repr=False)
    date: datetime.datetime | None
    links: tuple["Link", ...] = field(repr=False)
    reply_to: int | None  # a message number of this chat
    topic_id: int | None  # None: no reply header; UNKNOWN_TOPIC: a header without a number
    media: bool  # it holds something else than plain text


@dataclass(frozen=True)
class ChatInfo:
    chat_id: int
    kind: ChatKind
    name: str
    username: str | None
    archived: bool
    contact: bool | None = None  # person only: in the owner's contacts; None = unknown
    joined: bool = True  # False: a public chat found by @name that the owner has not joined
    marks: tuple[str, ...] = ()  # Telegram's flags, in order: "verified", "scam", "fake"
    kind_known: bool = (
        True  # False: kind guessed from a bare peer number (a channel may be a supergroup)
    )
    unread: UnreadState | None = None  # None: not built by the dialog pass
    deleted: bool = False  # person only: the account is deleted
    # The chat forbids saving and forwarding (`noforwards` of a group or channel; spec 023).
    protected: bool = False
    forum: bool = False  # supergroup only: topics are turned on (spec 018)
    usernames: tuple[str, ...] = ()  # every active @name of the chat (spec 054)
    forbidden: bool = False  # a basic group the owner has no access to (spec 055)
    # spec 060: never in the printed form, and no part of what makes two chats equal
    draft: DraftInfo | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class ChatFacts:
    """The facts of one group or channel (spec 062). There is no field for members, admins,
    bots, join requests or the invite link: the reader drops them."""

    about: str = ""
    members: int | None = None  # subscribers of a channel
    online: int | None = None
    linked: ChatInfo | None = None  # the discussion group, or the channel of a supergroup
    slow_mode: int | None = None  # seconds
    forum: bool = False
    join_request: bool = False
    hidden_history: bool = False
    protected: bool = False
    delete_after: int | None = None  # seconds
    paid_stars: int | None = None
    has_scheduled: bool = False
    marks: tuple[str, ...] = ()


@dataclass(frozen=True)
class PersonFacts:
    """The facts of one person (spec 071). There is no field for the phone number, the online
    status, the birthday and the other facts that the card leaves out: the reader drops them."""

    about: str = ""  # the bio
    contact: bool | None = None  # None: the answer does not say
    marks: tuple[str, ...] = ()
    usernames: tuple[str, ...] | None = None  # None: the answer does not say


@dataclass(frozen=True, slots=True)
class PublicChat:
    """A public group or channel found by words (spec 062)."""

    chat: ChatInfo
    members: int | None = None


@dataclass(frozen=True, slots=True)
class SimilarChannels:
    """The channels Telegram names as similar to one channel (spec 075). `cut`: Telegram gave
    a part of its list only (its count is not kept: it can include hidden channels)."""

    chats: tuple[PublicChat, ...]
    cut: bool


@dataclass(frozen=True, slots=True)
class Link:
    """An address carried by a message (spec 040). `hidden`: the words are not the address.
    `checked`: the hidden-chat rule has passed it; until then an address of a Telegram chat is
    shown as a hidden chat. `refs`: the `RichRef`s whose content holds it; if one of them is
    hidden, the link is dropped."""

    address: str
    words: str
    hidden: bool
    stand_in: str = ""  # the words shown in place of a label that leads to a hidden chat
    checked: bool = False
    chat_hidden: bool = False
    refs: tuple[int, ...] = ()
    # Where the words end in the message's text (spec 042); `None` for a link of a rich post.
    end: int | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class RichRef:
    """Content of a rich post that names a chat: shown only when that chat may be named,
    else `replacement` stands in its place. `chat` or `address` says which chat."""

    replacement: str
    chat: "ChatInfo | None" = None
    address: str | None = None


@dataclass(frozen=True, slots=True)
class RichLine:
    """One line of a rich post: `prefix` (indent, quote mark) and `body`, and the refs that
    guard it."""

    prefix: str
    body: str
    refs: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class Quote:
    """The quoted part of a reply (spec 077). `elsewhere`: the answered message is in another
    chat; `source` is that chat and `writers` who wrote it, each as number and kind, as far as
    the header names them."""

    text: str
    elsewhere: bool = False
    source: "ChatInfo | None" = None
    writers: "tuple[ChatInfo, ...]" = ()
    links: "tuple[Link, ...]" = ()  # hidden under words of the quoted text


@dataclass(frozen=True, slots=True)
class Preview:
    """The link preview of a message (spec 077)."""

    url: str
    title: str
    description: str
    kind: str = ""  # Telegram's type of the page, such as "telegram_message"


@dataclass(frozen=True, slots=True)
class Button:
    """A button under a message (spec 077); `url` only for one that opens a web address,
    `user` only for one that opens a profile."""

    label: str
    url: str | None = None
    user: "ChatInfo | None" = None


@dataclass(frozen=True)
class MessageInfo:
    """One message, already reduced to plain values. Media is a label only (never fetched)."""

    id: int
    date: datetime.datetime  # timezone-aware, UTC as Telegram gives it
    sender_name: str
    sender_username: str | None
    text: str  # msg.message (the caption for media), never the markdown re-render
    media_label: str | None = None
    reply_to: int | None = None  # None for a plain forum-topic message
    forward: str | None = None  # "forwarded from <name>" / "... a hidden sender" / "... (unknown)"
    link: str | None = None
    # The chat a forward came from (number and kind only); read by the post search alone.
    forward_source: "ChatInfo | None" = None
    # The chat or person who wrote it (number and kind only); read by the name-hiding step.
    sender_source: "ChatInfo | None" = None
    # The first message of the reply thread (`reply_to_top_id`); not printed (spec 017).
    reply_top: int | None = None
    # The tag labels of the message (spec 024); filled only by the tag search.
    tags: tuple[str, ...] = ()
    # The raw forum topic number from the reply header (spec 018); `None` when there is none.
    # Never printed: `topic_of` applies the General rule.
    topic_id: int | None = None
    # The topic label of a forum group's message; set by the service only (spec 018).
    topic: "TopicLabel | None" = None
    # The service event the message is, when it is one of the listed kinds (spec 025).
    event: "EventInfo | None" = None
    # The contact the message shares (spec 048).
    contact: "SharedContact | None" = None
    # The poll the message carries, as plain values (spec 025).
    poll: "PollInfo | None" = None
    # A service message (any action: pin, join, title, call); never printed (spec 031).
    service: bool = False
    # The message names the owner (a name link or the owner's @name); set only by the mention
    # search, never printed: it decides "mention" or "reply" (spec 031).
    names_owner: bool = False
    # Spec 040. `text` of a rich post is built from `plain` and `rich_lines`, closed by default
    # (every guarded part replaced) until the hidden-chat rule rebuilds it.
    links: tuple[Link, ...] = ()
    rich: bool = False
    rich_part: bool = False  # Telegram gave only a part of the post
    rich_incomplete: bool = False  # something of the post is not shown
    rich_rest_failed: bool = False  # the request for the rest failed
    has_rich_files: bool = False
    plain: str = ""
    rich_lines: tuple[RichLine, ...] = ()
    rich_refs: tuple[RichRef, ...] = ()
    # Spec 043: the comment count of a channel post and the number of its discussion group.
    # Printed only when `comments_shown`, which the hidden-group check alone sets (closed by
    # default: a path that skips the check shows nothing).
    comments: int | None = None
    comments_group: int | None = None
    comments_shown: bool = False
    # Spec 045: the reaction counts that come with the message, in Telegram's order; empty
    # for no summary and for Saved Messages tags.
    reactions: "tuple[ReactionCountFacts, ...]" = ()
    # The owner sent it (Telegram's own mark); never printed: it decides the side of a message in
    # a one-to-one chat (spec 058).
    out: bool = False
    # Spec 061: facts that come with the message. `edited` is `None` when Telegram hides the
    # mark; `views` and `forwards` only for channel posts. `album` groups the items of one post
    # and is never printed.
    edited: datetime.datetime | None = None
    views: int | None = None
    forwards: int | None = None
    album: int | None = None
    # Spec 061: the checklist the message carries.
    checklist: "ChecklistInfo | None" = None
    # Spec 077: raw values until the hidden-chat rule turns them into `extra_lines`, which is
    # all that is ever printed.
    # Kept out of the text form of a message, so no log line can hold them.
    quote: Quote | None = field(default=None, repr=False)
    preview: Preview | None = field(default=None, repr=False)
    buttons: tuple[Button, ...] = field(default=(), repr=False)
    extra_lines: tuple[str, ...] = field(default=(), repr=False)


@dataclass(frozen=True, slots=True)
class ScheduledItem:
    """A message that waits in a schedule (spec 062). Its number belongs to the schedule."""

    message: MessageInfo
    when_online: bool = False  # sent when the person comes online, so it has no time
    processing: bool = False  # a video that Telegram still converts
    repeat: int | None = None  # seconds between two sends


@dataclass(frozen=True)
class CommentsPage:
    """One page of the comments of a post (spec 043), newest first. `more`: an older
    comment may exist, and `next_before` is the paging number that asks for the next part
    (the oldest message Telegram gave, also a dropped one)."""

    messages: tuple[MessageInfo, ...]
    more: bool
    next_before: int | None = None
    # Whether the owner is a member of the discussion group, as the answer's group entity says;
    # `None` when the answer holds no entity for it.
    member: bool | None = None


@dataclass(frozen=True)
class PictureSize:
    """One size Telegram offers of a picture (spec 050). `key` is Telegram's letter for it."""

    key: str
    width: int
    height: int
    size: int  # bytes


@dataclass(frozen=True)
class PictureFacts:
    """The picture of a message (spec 050): a Telegram photo, a JPEG or PNG sent as a file
    (`sizes` are then the smaller copies Telegram made), another picture type, or the picture of
    a link preview."""

    kind: Literal["photo", "file", "other", "preview"]
    sizes: tuple[PictureSize, ...] = ()


@dataclass(frozen=True)
class AttachmentFacts:
    """What is known about one message before any file is fetched (spec 023)."""

    message: MessageInfo
    has_file: bool  # a file, a video file or an audio file (not a sticker, GIF, voice, photo)
    file_name: str | None  # as Telegram states it; only for a message that has a file
    size: int | None  # bytes as Telegram states them; None when not stated
    protected: bool  # the message itself forbids saving (`noforwards`)
    timer: bool  # the media disappears after it is opened (`ttl_seconds`)
    # Spec 044: a voice message or a round video message, with what Telegram states of it;
    # spec 047: also an audio file.
    speech: Literal["voice", "round", "audio", "video"] | None = None
    duration: float | None = None  # seconds
    speech_size: int | None = None  # bytes
    picture: PictureFacts | None = None  # spec 050
    video: bool = False  # spec 078: a video, a round video message or an MP4 or MOV file
    silent: bool = False  # spec 078: Telegram states that the video has no sound


@dataclass(frozen=True)
class MessagePage:
    messages: tuple[MessageInfo, ...]
    more: bool  # an older message exists beyond `messages` (and within the period)
    # Set only when a search stopped for its time budget or scan cap: the date of the oldest
    # message looked at (aware, UTC). The next part starts before it.
    scanned_until: datetime.datetime | None = None
    # Spec 018: set only when a read of a forum group with excluded topics stopped at its cap
    # of 3,000 messages looked at: the number of the oldest message looked at.
    scanned_to: int | None = None
    # Spec 042: a second the search by type could not read to its end and leaves behind.
    not_looked_at: datetime.datetime | None = None
    # Spec 042: the second the answer's limit cut in two, with a message of it left out.
    not_shown_at: datetime.datetime | None = None
    # The part saw a match and holds none: its whole last second goes to the next part.
    moved: bool = False


@dataclass(frozen=True)
class AfterChunk:
    """Messages numbered above a given one, oldest first (spec 017).

    `end` is true when fewer messages were kept than asked for: the newest message was reached.
    """

    messages: tuple[MessageInfo, ...]
    end: bool


@dataclass(frozen=True)
class Hit:
    """One global-search result: the chat it came from (marked chat number) and the message."""

    chat_id: int
    date: datetime.datetime
    message: MessageInfo


@dataclass(frozen=True)
class SearchCursor:
    """Where the next global-search page starts. Opaque to the service: pass it back as given."""

    rate: int
    peer: Any  # the last hit's input peer, or an empty peer
    offset_id: int


@dataclass(frozen=True)
class GlobalPage:
    hits: tuple[Hit, ...]
    next_cursor: SearchCursor | None
    exhausted: bool  # Telegram has no more pages (a non-slice response)


@dataclass(frozen=True)
class CommonChatsPage:
    """One page of the groups shared with a person (spec 014): marked chat numbers only.

    `next_max_id` is opaque to the service: pass it back as `max_id`; `None` means no more.
    """

    chat_ids: tuple[int, ...]
    next_max_id: int | None


@dataclass(frozen=True)
class PostsCursor:
    """The start of a Telegram page of public posts. Opaque to the service."""

    rate: int
    peer: Any = field(repr=False)  # InputPeerChannel of the last hit, or InputPeerEmpty
    offset_id: int


@dataclass(frozen=True)
class PostHit:
    """One public post: the channel it came from (built from the hit's own Channel entity)."""

    chat: ChatInfo  # joined=False until the service sets it
    date: datetime.datetime
    message: MessageInfo


@dataclass(frozen=True)
class PostsQuota:
    """Telegram's numbers for the free searches of public posts by words (spec 065)."""

    total_daily: int
    remains: int
    free: bool  # this search uses no free search
    next_free_at: datetime.datetime | None


@dataclass(frozen=True)
class PostsPage:
    hits: tuple[PostHit, ...]
    next_cursor: PostsCursor | None
    exhausted: bool  # Telegram has no more pages (a non-slice response)
    quota: PostsQuota | None = None  # what this answer said about free searches, if clearly


@dataclass(frozen=True, slots=True)
class TopicLabel:
    """The topic a message belongs to (spec 018). `name` is `None` when it cannot be learned."""

    number: int
    name: str | None


@dataclass(frozen=True, slots=True)
class TopicInfo:
    """One live forum topic (spec 018). `last_date` is the date of its last message."""

    number: int
    name: str
    locked: bool
    last_date: datetime.datetime | None
    # The owner's unread messages and mentions in the topic; `None`: Telegram gave no
    # counts (spec 037).
    unread: int | None = 0
    mentions: int | None = 0
    hidden: bool = False  # only General can be hidden
    draft: DraftInfo | None = field(default=None, repr=False, compare=False)  # spec 060


@dataclass(frozen=True, slots=True)
class TopicsCursor:
    """Where the next page of forum topics starts. Opaque to the service."""

    offset_date: datetime.datetime | None
    offset_id: int
    offset_topic: int


@dataclass(frozen=True, slots=True)
class TopicsPage:
    topics: tuple[TopicInfo, ...]
    total: int
    next: TopicsCursor | None  # None: no more pages


@dataclass(frozen=True, slots=True)
class TopicSearchPage:
    messages: tuple[MessageInfo, ...]
    next_offset_id: int | None  # None: no more pages
    total: int | None = None  # Telegram's count of all matches; None: the answer had none
    received: int = 0  # messages of this answer, also the empty and the dropped ones


class Content(StrEnum):
    """A type of content a search can ask Telegram for (spec 042)."""

    LINKS = "links"
    FILES = "files"
    PHOTOS = "photos"
    VOICE = "voice"  # spec 057: voice messages and round videos, for `search_in_voice` only


@dataclass(frozen=True, slots=True)
class ContentPage:
    """One page of one chat's messages of one type, newest first (spec 042)."""

    messages: tuple[MessageInfo, ...]
    next_offset_id: int | None  # None: no more pages
    oldest: datetime.datetime | None  # date of the oldest message of the page, kept or not
    # Spec 052: of a page of files, one per message of `messages`, in the same order.
    facts: tuple[AttachmentFacts, ...] = ()
    total: int | None = None  # Telegram's count of all matches; None: the answer had none
    received: int = 0  # messages of this answer, also the empty and the dropped ones


@dataclass(frozen=True, slots=True)
class PinnedPage:
    """One page of one chat's pinned messages, newest first (spec 037)."""

    messages: tuple[MessageInfo, ...]
    next_offset_id: int | None  # None: no more pages
    total: int | None = None  # Telegram's count of all matches; None: the answer had none
    received: int = 0  # messages of this answer, also the empty and the dropped ones


@dataclass(frozen=True, slots=True)
class MentionsPage:
    """One page of one group's "messages that mention me" search (spec 031)."""

    messages: tuple[MessageInfo, ...]
    next_offset_id: int | None  # None: no more pages
    total: int | None = None  # Telegram's count of all matches, also those of other pages
    received: int = 0  # messages of this answer, also the empty and the dropped ones


@dataclass
class Paging:
    """When a search over pages of one chat has given everything. Telegram may give a page
    shorter than asked before the end, and its count may be too low (`inexact`). So the count
    of the first answer ends a search only after a short page: else go on while the page is
    not empty and the next offset number is lower than the last one."""

    offset: int = 0  # the offset number of the request just answered
    total: int | None = None
    received: int = 0

    def step(
        self, following: int | None, received: int, total: int | None, asked: int = 100
    ) -> int | None:
        """The offset number of the next request, or None when there is nothing more."""
        if self.total is None:
            self.total = total
        self.received += received
        reached = self.total is not None and self.received >= self.total
        if following is None or (reached and received < asked):
            return None
        if self.offset and following >= self.offset:
            return None
        self.offset = following
        return following


# The topic number of a message whose reply header says "a topic message" and does not tell the
# topic (spec 054). Never a real topic number.
UNKNOWN_TOPIC = -1


def topic_of(chat: ChatInfo, message: MessageInfo) -> int | None:
    """The topic of a message: its topic number, or 1 (General) in a forum group; `None` in
    any other chat. The one place the General rule lives (spec 018). An unknown topic shows
    as General, which only a group without excluded topics can see (`in_excluded_topic`).
    """
    if not chat.forum:
        return None
    if message.topic_id == UNKNOWN_TOPIC:
        return 1
    return message.topic_id or 1


def in_excluded_topic(topic_id: int | None, excluded: frozenset[int]) -> bool:
    """True when a message with this topic number must be left out (spec 018): no number is
    General (1). A message of an unknown topic may be in any topic, so it is left out whenever
    the group has excluded topics (spec 054).
    """
    if topic_id == UNKNOWN_TOPIC:
        return bool(excluded)
    return (topic_id or 1) in excluded


def message_link(chat: ChatInfo, message_id: int) -> str | None:
    """A t.me link for a message of a channel or supergroup; `None` for any other chat."""
    if chat.kind not in (ChatKind.CHANNEL, ChatKind.SUPERGROUP):
        return None
    if chat.username:
        return f"https://t.me/{chat.username}/{message_id}"
    channel_id = -chat.chat_id - 10**12  # marked channel number -100<id> -> <id>
    return f"https://t.me/c/{channel_id}/{message_id}"


@dataclass(frozen=True)
class SavedTag:
    """One tag of Saved Messages as Telegram lists it (spec 024). `key` is `e:<emoticon>` for an
    emoji and `c:<document id>` for a custom emoji, so no Telethon object leaves the reader."""

    key: str
    emoji: str | None
    title: str | None
    count: int


# The two texts that replace a hidden name (functional spec 005). They live here, not in the
# reader or the service, so that both use one copy.
HIDDEN_FORWARD = "forwarded from a hidden sender"
HIDDEN_SENDER = "a hidden sender"


@dataclass(frozen=True, slots=True)
class OutboxRead:
    """The answer of one read time request (spec 022, tech spec 2.2). `date`: aware UTC, or
    `None` when Telegram gave no time. `owner_blocked`: the owner's own privacy setting blocks
    read times, so no further request helps in this call."""

    date: datetime.datetime | None
    owner_blocked: bool = False


@dataclass(frozen=True)
class ActivityItem:
    """One message reduced to what counting needs (spec 026, tech spec 2.2). It carries no
    text and no label. `date`: aware UTC. `service`: a join, a pin notice or another event.
    `reply_to`: a message of this same chat, else `None`. `reactions`: ordinary reactions only."""

    id: int
    date: datetime.datetime
    service: bool = False
    sender_source: ChatInfo | None = None
    sender_name: str = ""
    sender_username: str | None = None
    reply_to: int | None = None
    forwarded: bool = False
    reactions: int = 0
    topic_id: int | None = None


@dataclass(frozen=True)
class ActivityPage:
    items: tuple[ActivityItem, ...]  # newest first
    end: bool  # the history has no older message than the last item
    # The lowest message looked at, also one of an excluded topic: the next page starts here.
    last_id: int | None = None
    last_date: datetime.datetime | None = None


@dataclass(frozen=True)
class SharedContact:
    """A shared contact (spec 048). No field for a phone number or a vCard. `source` is the
    Telegram user of the contact, `None` when it has none; then `name` is `None` too. Closed by
    default: the name is shown only when `shown` is set, after the hidden-name check."""

    name: str | None = None
    source: "ChatInfo | None" = None
    shown: bool = False


@dataclass(frozen=True)
class PollOptionFacts:
    """One option of a poll: Telegram's key for it, its text and its vote count."""

    key: bytes
    text: str
    votes: int


@dataclass(frozen=True)
class PollFacts:
    """What the refusal table of `poll_voters` needs (spec 026, tech spec 2.2). `owner_voted`
    is `None` when Telegram sent a `min` result, which holds no "chosen"."""

    is_poll: bool
    from_channel: bool = False
    public: bool = False
    total: int = 0
    options: tuple[PollOptionFacts, ...] = ()
    question: str = ""
    owner_voted: bool | None = None
    topic_id: int | None = None


@dataclass(frozen=True)
class PollVote:
    """One voter entry: number and kind for the hidden test (as `ActivityItem.sender_source`),
    then the name and @name."""

    source: ChatInfo
    name: str
    username: str | None = None


@dataclass(frozen=True)
class PollVotesPage:
    """One page of voters as Telegram gave it; `next_offset` is `None` on the last page."""

    votes: tuple[PollVote, ...]
    next_offset: str | None = None


@dataclass(frozen=True)
class ReactionCountFacts:
    """One reaction of a message (spec 038): `key` is `e:<emoji>`, `c:<document id>` or `p`
    (paid, where `count` is Stars). `chosen`: the owner put it."""

    key: str
    count: int
    chosen: bool = False


@dataclass(frozen=True)
class ReactionFacts:
    """What `message_reactions` needs about one message (spec 038). `tags`: the reactions are
    the owner's Saved Messages tags. `can_see_list`: Telegram offers the list of people."""

    counts: tuple[ReactionCountFacts, ...] = ()
    can_see_list: bool = False
    tags: bool = False
    topic_id: int | None = None
    outgoing: bool = False  # spec 073: the owner sent the message


@dataclass(frozen=True)
class ReadMark:
    """One reader of a message of a small group (spec 073): Telegram gives no name."""

    user_id: int
    date: datetime.datetime | None


@dataclass(frozen=True)
class Member:
    """The name of one reader (spec 073), and the number and kind for the hidden test."""

    source: ChatInfo
    name: str
    username: str | None


@dataclass(frozen=True)
class ReactedMessage:
    """One message of the owner's with unread reactions (spec 074); `reactions`: the unread
    ones Telegram names, maybe none."""

    message: "MessageInfo"
    reactions: tuple["ReactionEntry", ...]


@dataclass(frozen=True)
class UnreadReactionsPage:
    """One page of them (spec 074). `full`: Telegram holds more than the page; `older`: then
    the `offset_id` of the next, older page."""

    items: tuple[ReactedMessage, ...]
    full: bool
    older: int | None = None


@dataclass(frozen=True)
class ReactionEntry:
    """One person in a message's reaction list (spec 038): number and kind for the hidden test
    (as `PollVote.source`), then the name, the reaction key and the time."""

    source: ChatInfo
    name: str
    key: str
    username: str | None = None
    date: datetime.datetime | None = None


@dataclass(frozen=True)
class ReactionListPage:
    """One page of the list as Telegram gave it; `next_offset` is `None` on the last page."""

    entries: tuple[ReactionEntry, ...]
    next_offset: str | None = None
