"""Entry script for the stdout test: the real server, a fake Telegram, an in-memory keyring.

Run as a subprocess by `test_serve_stdout.py`. It never touches the macOS Keychain or the network.
"""

import dataclasses
import datetime
import os
from dataclasses import dataclass, replace
from typing import Any

import keyring
import keyring.backend
from fakes import FakeTelegram, unread_chat


class _MemoryKeyring(keyring.backend.KeyringBackend):
    priority = 1  # type: ignore[assignment]

    def __init__(self) -> None:
        super().__init__()
        self.items: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.items.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.items[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.items.pop((service, username), None)


@dataclass(frozen=True)
class _Peer:
    channel_id: int
    access_hash: int


class _ReportTelegram(FakeTelegram):
    """Adds a scripted two-page search for "report" that honours `max_date` (the `before` hint)."""

    def __init__(self) -> None:
        super().__init__()
        self.report_newest: dict[Any, Any] = {}  # by cursor, when no max_date is sent
        self.report_older: Any = None  # the one page returned when max_date is sent
        self.dinner: Any = None  # one page for "dinner": mixed kinds and dates
        self.scenario: Any = None  # one page for "scenario": hidden forwards and senders
        self.plan_pages: Any = None  # review scene only: callable(cursor) -> page for "plan"
        self.posts_starship: Any = None  # one hashtag page for "starship"
        # Scripted hashtag pages by cursor for "paging" and "forwarded"; "paid" answers a 402.
        self.posts_by_tag: dict[str, dict[Any, Any]] = {}

    async def search_global_page(self, words: str, **kwargs: Any) -> Any:
        if words == "report":
            self._record("search_global_page", words, kwargs["cursor"], kwargs["max_date"])
            if kwargs["max_date"] is not None:
                return self.report_older
            return self.report_newest[kwargs["cursor"]]
        if words == "plan" and self.plan_pages is not None:
            self._record("search_global_page", words, kwargs["cursor"])
            return self.plan_pages(kwargs["cursor"])
        if words == "scenario":
            self._record("search_global_page", words, kwargs["cursor"])
            return self.scenario
        if words == "dinner":
            self._record("search_global_page", words, kwargs["chat_type"], kwargs["min_date"])
            return self.dinner
        return await super().search_global_page(words, **kwargs)

    async def search_posts_words_page(self, words: str, **kwargs: Any) -> Any:
        self._record("search_posts_words_page", words, kwargs["cursor"], kwargs["limit"])
        return self.posts_words

    async def search_posts_page(self, hashtag: str, **kwargs: Any) -> Any:
        if hashtag == "starship":
            self._record("search_posts_page", hashtag, kwargs["cursor"], kwargs["limit"])
            return self.posts_starship
        if hashtag == "paid":
            from tg_reader.errors import PaidSearchRefused

            self._record("search_posts_page", hashtag, kwargs["cursor"], kwargs["limit"])
            raise PaidSearchRefused()
        if hashtag in self.posts_by_tag:
            self.posts_pages = self.posts_by_tag[hashtag]
            return await super().search_posts_page(hashtag, **kwargs)
        return await super().search_posts_page(hashtag, **kwargs)


def main() -> None:
    backend = _MemoryKeyring()
    keyring.set_keyring(backend)
    from tg_reader import secrets_store

    assert not isinstance(keyring.get_keyring(), secrets_store.REAL_BACKENDS)
    from tg_reader.commands.serve import configure_logging
    from tg_reader.errors import FloodWait, TgError
    from tg_reader.server import build_server
    from tg_reader.telegram.models import (
        CallInfo,
        CallResult,
        ChatInfo,
        ChatKind,
        DraftInfo,
        GlobalPage,
        Hit,
        MessageInfo,
        NotifyDefaults,
        OutboxRead,
        PostHit,
        PostsCursor,
        PostsPage,
        PostsQuota,
        SearchCursor,
    )

    secrets_store.forbid_real_keychain()  # this child process never reaches the real Keychain
    secrets_store.ALLOWED_BACKENDS = (_MemoryKeyring,)
    secrets_store.save(secrets_store.Credentials(api_id=1, api_hash="h" * 32, session="s"))

    fake = _ReportTelegram()
    fake.dialogs = [
        ChatInfo(-1, ChatKind.GROUP, "Test Group 1", None, False),
        ChatInfo(-5, ChatKind.GROUP, "Secret Group 5", None, False),
        ChatInfo(-10, ChatKind.PERSON, "Dana Person", None, False),
        ChatInfo(-11, ChatKind.BOT, "Menu Bot", None, False),
        ChatInfo(-12, ChatKind.SAVED_MESSAGES, "Saved Messages", None, False),
        ChatInfo(-13, ChatKind.GROUP, "Cooks Group", None, False),
        ChatInfo(-14, ChatKind.CHANNEL, "Food Channel", None, False),
    ]
    fake.errors["list_dialogs"] = FloodWait(1)
    fake.notify_defaults_value = NotifyDefaults(users=False, groups=False, channels=True)

    # Scripted unread state for `unread_chats` (spec 006). Chat -5 is the one the stdio checks
    # put on the temporary exclusion list. Synthetic names only.
    def _utc(*args: int) -> datetime.datetime:
        return datetime.datetime(*args, tzinfo=datetime.UTC)

    fake.dialogs[1] = unread_chat(
        -5, ChatKind.GROUP, "Secret Group 5", count=3, last=_utc(2026, 11, 27, 10, 0)
    )
    fake.dialogs += [
        unread_chat(
            -1001000000401, ChatKind.SUPERGROUP, "Quiet Supergroup", count=12, mentions=1,
            last=_utc(2026, 11, 27, 9, 14), username="quiet_super",
        ),
        unread_chat(
            -1001000000402, ChatKind.CHANNEL, "Muted Archive Channel", marked_unread=True,
            last=_utc(2026, 11, 25, 8, 0), mute=True, archived=True,
        ),
        unread_chat(
            -1001000000403, ChatKind.CHANNEL, "Default Silent Channel", count=4,
            last=_utc(2026, 11, 27, 7, 0),
        ),
        unread_chat(
            -1001000000404, ChatKind.CHANNEL, "Unmuted Loud Channel", count=5,
            last=_utc(2026, 11, 27, 6, 0), mute=False,
        ),
        unread_chat(
            777, ChatKind.PERSON, "Line\nBreak  Friend", count=2, last=_utc(2026, 11, 26, 22, 3)
        ),
        unread_chat(778, ChatKind.PERSON, "Empty Friend", marked_unread=True),
    ]  # fmt: skip

    def _hit(chat_id: int, text: str) -> Hit:
        when = datetime.datetime(2026, 1, 2, 3, 4, tzinfo=datetime.UTC)
        return Hit(chat_id, when, MessageInfo(7, when, "Ann", None, text))

    # One hit from the readable chat, one from a chat the dialog list does not hold (dropped).
    fake.global_pages[None] = GlobalPage(
        (_hit(-1, "a test message"), _hit(-2, "a test from a hidden chat")), None, True
    )

    def _report(chat_id: int, message_id: int, day: int) -> Hit:
        when = datetime.datetime(2026, 1, day, 12, 0, tzinfo=datetime.UTC)
        return Hit(chat_id, when, MessageInfo(message_id, when, "Ann", None, f"report {day}"))

    # "report", first call: page 1 is only from the excluded chat -5; page 2 is from chat -1
    # (three hits, so a limit of 2 stops early). Second call (a `before` is sent): older hits.
    next_page = SearchCursor(1, None, 0)
    fake.report_newest = {
        None: GlobalPage(tuple(_report(-5, 40 + d, d) for d in (20, 19, 18)), next_page, False),
        next_page: GlobalPage(tuple(_report(-1, 30 + d, d) for d in (17, 16, 15)), None, True),
    }
    fake.report_older = GlobalPage(tuple(_report(-1, 30 + d, d) for d in (15, 14)), None, True)

    # "dinner": hits of every kind, each recent (2 hours ago) or old (3 days ago).
    now = datetime.datetime.now(datetime.UTC)

    def _dinner(chat_id: int, message_id: int, age: datetime.timedelta) -> Hit:
        when = now - age
        return Hit(chat_id, when, MessageInfo(message_id, when, "Ann", None, f"dinner {chat_id}"))

    recent, old = datetime.timedelta(hours=2), datetime.timedelta(days=3)
    fake.dinner = GlobalPage(
        (
            _dinner(-10, 1, recent),  # person, recent: shown
            _dinner(-11, 2, recent),  # bot, recent: shown
            _dinner(-12, 3, recent),  # saved messages, recent: shown
            _dinner(-13, 4, recent),  # group: wrong type
            _dinner(-14, 5, recent),  # channel: wrong type
            _dinner(-10, 6, old),  # person, but older than 24 hours: left out
        ),
        None,
        True,
    )

    # "starship": one post from a channel the owner has not joined, one from a joined channel.
    def _post(chat: ChatInfo, message_id: int, text: str) -> PostHit:
        when = datetime.datetime(2026, 11, 20, 9, 15, tzinfo=datetime.UTC)
        return PostHit(chat, when, MessageInfo(message_id, when, chat.name, None, text))

    star_open = ChatInfo(
        -1001000000101, ChatKind.CHANNEL, "Test Space News", "test_space_news", False,
        joined=False, marks=("verified",),
    )  # fmt: skip
    star_joined = ChatInfo(-1001000000102, ChatKind.CHANNEL, "Test Joined", "test_joined", False)
    fake.dialogs.append(star_joined)
    # Spec 065: a search by words finds one post; Telegram had 3 free searches of 10.
    fake.quota = PostsQuota(10, 3, False, None)
    fake.posts_words = PostsPage((_post(star_open, 21, "a post found by words"),), None, True)

    fake.posts_starship = PostsPage(
        (
            _post(star_open, 11, "starship test flight #starship"),
            _post(star_joined, 12, "joined channel post #starship"),
        ),
        None,
        True,
    )

    # "paging": page 1 holds one hit from an excluded channel (listed in TG_FAKE_EXCLUDED_LIST)
    # and three from an open one; page 2 holds one more and is the last.
    from telethon import types as tl

    def _tagged(chat: ChatInfo, message_id: int, tag: str, **extra: Any) -> PostHit:
        when = datetime.datetime(2026, 11, 20, 9, 15, tzinfo=datetime.UTC)
        info = MessageInfo(message_id, when, chat.name, None, f"{tag} post {message_id}", **extra)
        return PostHit(chat, when, info)

    page_open = ChatInfo(
        -1001000000202, ChatKind.CHANNEL, "Test Open Pager", "test_open_pager", False
    )
    page_hidden = ChatInfo(-1001000000201, ChatKind.CHANNEL, "Test Hidden Pager", None, False)
    page_two = PostsCursor(5, tl.InputPeerChannel(202, 7), 103)
    # Telethon peers are not hashable: the page is keyed by a stand-in the fake compares by value.
    two_key = PostsCursor(5, _Peer(202, 7), 103)
    fake.posts_by_tag["paging"] = {
        None: PostsPage(
            (
                _tagged(page_hidden, 101, "paging"),
                _tagged(page_open, 102, "paging"),
                _tagged(page_open, 103, "paging"),
                _tagged(page_open, 104, "paging"),
            ),
            page_two,
            False,
        ),
        two_key: PostsPage((_tagged(page_open, 105, "paging"),), None, True),
    }

    # "forwarded": one post forwarded from an excluded channel, one from an allowed one.
    fwd_hidden = ChatInfo(-1001000000301, ChatKind.CHANNEL, "Test Hidden Source", None, False)
    fwd_open = ChatInfo(-1001000000302, ChatKind.CHANNEL, "Test Open Source", "src_open", False)
    fake.posts_by_tag["forwarded"] = {
        None: PostsPage(
            (
                _tagged(
                    page_open, 111, "forwarded",
                    forward="forwarded from Test Hidden Source", forward_source=fwd_hidden,
                ),
                _tagged(
                    page_open, 112, "forwarded",
                    forward="forwarded from Test Open Source", forward_source=fwd_open,
                ),
            ),
            None,
            True,
        )
    }  # fmt: skip

    # Spec 005: forward and sender lines. Excluded (in the test's list): -21, -24, -30.
    def _msg(message_id: int, name: str, username: str | None, **extra: Any) -> MessageInfo:
        when = datetime.datetime(2026, 11, 21, 8, message_id, tzinfo=datetime.UTC)
        return MessageInfo(message_id, when, name, username, f"scenario text {message_id}", **extra)

    chan_hidden = ChatInfo(-21, ChatKind.CHANNEL, "Zed Hidden Channel", "zed_hidden", False)
    group_open = ChatInfo(-22, ChatKind.GROUP, "Yankee Open Group", None, False)
    group_number_only = ChatInfo(-24, ChatKind.GROUP, "Quebec Hidden Group", None, False)
    person_hidden = ChatInfo(-30, ChatKind.PERSON, "Hector Hidden", "hector_hidden", False)
    person_open = ChatInfo(-31, ChatKind.PERSON, "Olga Open", "olga_open", False)
    fake.dialogs += [
        ChatInfo(-20, ChatKind.GROUP, "Scenario Forwards", None, False),
        ChatInfo(-25, ChatKind.GROUP, "Scenario Senders", None, False),
        chan_hidden, group_open, person_hidden, person_open,
    ]  # fmt: skip
    fwd_msgs = [
        _msg(
            3, "Ann", None, forward="forwarded from Quebec Hidden Group",
            forward_source=group_number_only,
        ),
        _msg(
            2, "Ann", None, forward="forwarded from Yankee Open Group",
            forward_source=group_open,
        ),
        _msg(
            1, "Ann", None, forward="forwarded from Zed Hidden Channel (@zed_hidden)",
            forward_source=chan_hidden,
        ),
    ]  # fmt: skip
    fake.messages[-20] = fwd_msgs
    fake.messages[-25] = [
        _msg(3, "Sig Author Secret", None, sender_source=chan_hidden),
        _msg(2, "Olga Open", "olga_open", sender_source=person_open),
        _msg(1, "Hector Hidden", "hector_hidden", sender_source=person_hidden),
    ]
    # Spec 014: one person (-31, @olga_open) with a one-to-one chat and one shared group (-22),
    # each holding one message from her.
    fake.senders["olga_open"] = person_open
    fake.messages[-31] = [_msg(5, "Olga Open", "olga_open", sender_source=person_open)]
    fake.messages[-22] = [_msg(6, "Olga Open", "olga_open", sender_source=person_open)]
    fake.common_chats[-31] = [-22]
    # Spec 014: one person (-32, @pavel_poly) who shares 31 groups (-3001 ... -3031), one message
    # from him in each. More than 30, so the answer ends with a "Not searched" line.
    person_poly = ChatInfo(-32, ChatKind.PERSON, "Pavel Poly", "pavel_poly", False)
    fake.senders["pavel_poly"] = person_poly
    poly_ids = [-3000 - n for n in range(1, 32)]
    for n, poly_id in enumerate(poly_ids, start=1):
        fake.dialogs.append(ChatInfo(poly_id, ChatKind.GROUP, f"Poly Group {n}", None, False))
        fake.messages[poly_id] = [_msg(n, "Pavel Poly", "pavel_poly", sender_source=person_poly)]
    fake.common_chats[-32] = poly_ids
    scenario_when = datetime.datetime(2026, 11, 21, 8, 0, tzinfo=datetime.UTC)
    fake.scenario = GlobalPage(
        tuple(Hit(-20, scenario_when, m) for m in fwd_msgs)
        + tuple(Hit(-25, scenario_when, m) for m in fake.messages[-25]),
        None,
        True,
    )

    # Spec 017: a group (-40) with messages 1 to 100 one minute apart (newest first), message 52
    # deleted, and message 54 forwarded from the excluded chat -5.
    around_group = ChatInfo(-40, ChatKind.GROUP, "Around Group", None, False)
    fake.dialogs.append(around_group)
    around_source = ChatInfo(-5, ChatKind.GROUP, "Secret Group 5", None, False)

    def _around(n: int) -> MessageInfo:
        when = datetime.datetime(2026, 12, 1, 9, 0, tzinfo=datetime.UTC) + datetime.timedelta(
            minutes=n
        )
        extra: dict[str, Any] = {}
        if n == 54:
            extra = {"forward": "forwarded from Secret Group 5", "forward_source": around_source}
        return MessageInfo(n, when, "Ann", None, f"around text {n}", **extra)

    fake.messages[-40] = [_around(n) for n in range(100, 0, -1) if n != 52]

    # Spec 017 verify: a group (-41) where every message 1 to 100 holds 2,500 characters.
    long_group = ChatInfo(-41, ChatKind.GROUP, "Long Group", None, False)
    fake.dialogs.append(long_group)
    fake.messages[-41] = [
        MessageInfo(
            n,
            datetime.datetime(2026, 12, 1, 9, 0, tzinfo=datetime.UTC)
            + datetime.timedelta(minutes=n),
            "Ann",
            None,
            (f"long {n:03d} " * 500)[:2500],
        )
        for n in range(100, 0, -1)
    ]

    # Spec 017 verify: a group (-42) for `read_replies`. 51, 52 and 60 reply to 50, 61 replies to
    # 60; 53 replies to 50 and is written by the person -33 (put on the temporary exclusion list
    # by the driver); 70 has 30 replies, 71 to 100; 40 has none.
    replies_group = ChatInfo(-42, ChatKind.GROUP, "Replies Group", None, False)
    replies_person = ChatInfo(-33, ChatKind.PERSON, "Hector Replier", "hector_replier", False)
    fake.dialogs += [replies_group, replies_person]
    reply_parents = {51: 50, 52: 50, 53: 50, 60: 50, 61: 60, **{n: 70 for n in range(71, 101)}}

    def _replying(n: int) -> MessageInfo:
        when = datetime.datetime(2026, 12, 2, 9, 0, tzinfo=datetime.UTC) + datetime.timedelta(
            minutes=n
        )
        writer = replies_person if n == 53 else None
        return MessageInfo(
            n, when, writer.name if writer else "Ann", None, f"replies text {n}",
            reply_to=reply_parents.get(n), sender_source=writer,
        )  # fmt: skip

    fake.messages[-42] = [
        _replying(n) for n in range(100, 0, -1) if n in reply_parents or n in {40, 50, 70}
    ]

    # Spec 017 verify, slice 4: the reply thread. A supergroup (-43): 60 replies to 50, 61 replies
    # to 60 and sits in the thread of 50 (`reply_top` 50). A channel (-1001000000601) with post 10
    # whose comments live in the discussion group (-1001000000602), not in the channel. A second
    # supergroup (-44), same messages as -43, whose first thread request is refused with
    # MsgIdInvalid (the one scripted error of `messages_after`, so call -44 first).
    def _threaded(n: int, parent: int | None, top: int | None, text: str) -> MessageInfo:
        when = datetime.datetime(2026, 12, 3, 9, 0, tzinfo=datetime.UTC) + datetime.timedelta(
            minutes=n
        )
        return MessageInfo(n, when, "Ann", None, text, reply_to=parent, reply_top=top)

    def _thread_scene() -> list[MessageInfo]:
        return [
            _threaded(61, 60, 50, "thread text 61"),
            _threaded(60, 50, None, "thread text 60"),
            _threaded(50, None, None, "thread text 50"),
        ]

    thread_group = ChatInfo(-1001000000043, ChatKind.SUPERGROUP, "Thread Supergroup", None, False)
    refusing_group = ChatInfo(
        -1001000000044, ChatKind.SUPERGROUP, "Refusing Supergroup", None, False
    )
    post_channel = ChatInfo(-1001000000601, ChatKind.CHANNEL, "Post Channel", None, False)
    discussion_group = ChatInfo(-1001000000602, ChatKind.SUPERGROUP, "Post Discussion", None, False)
    fake.dialogs += [thread_group, refusing_group, post_channel, discussion_group]
    fake.messages[thread_group.chat_id] = _thread_scene()
    fake.messages[refusing_group.chat_id] = _thread_scene()
    # Spec 043: post 10 has 2 comments, one of them answering the other.
    fake.messages[post_channel.chat_id] = [
        dataclasses.replace(
            _threaded(10, None, None, "channel post 10"),
            comments=2,
            comments_group=discussion_group.chat_id,
            link="https://t.me/c/1000000601/10",
        )
    ]
    fake.messages[discussion_group.chat_id] = [_threaded(5, 10, 10, "comment secret text 5")]
    fake.discussions[post_channel.chat_id] = discussion_group.chat_id
    fake.comments[(post_channel.chat_id, 10)] = [
        _threaded(7, 5, 3, "comment text 7"),
        _threaded(5, 3, None, "comment text 5"),
    ]
    # Spec 018 scene: "Family Forum" (topics General 1, Trips 2, Medical 3, a deleted topic 4)
    # and "Plain Group" (not a forum). Global search for "packing" finds the Trips message.
    from fakes import FakeTopic

    forum = ChatInfo(-1001000000180, ChatKind.SUPERGROUP, "Family Forum", None, False, forum=True)
    plain = ChatInfo(-1001000000181, ChatKind.SUPERGROUP, "Plain Group", None, False)
    fake.dialogs += [forum, plain]

    # Slice 2 verify: last dates for `list_topics`, a locked topic 5 and "Big Forum" (25 topics).
    def _at(hour: int) -> datetime.datetime:
        return datetime.datetime(2026, 12, 18, hour, 0, tzinfo=datetime.UTC)

    fake.topics[forum.chat_id] = {
        1: FakeTopic("General", last_date=_at(9)),
        2: FakeTopic("Trips", last_date=_at(11)),
        3: FakeTopic("Medical", last_date=_at(10)),
        4: FakeTopic("Old Plans", deleted=True),
        5: FakeTopic("Plans", locked=True, last_date=_at(8)),
    }
    big = ChatInfo(-1001000000182, ChatKind.SUPERGROUP, "Big Forum", None, False, forum=True)
    fake.dialogs.append(big)
    fake.topics[big.chat_id] = {
        n: FakeTopic(f"Topic {n}", last_date=_at(n % 24)) for n in range(1, 26)
    }

    def _topic_msg(n: int, topic: int | None, text: str) -> MessageInfo:
        when = datetime.datetime(2026, 12, 18, 9, n, tzinfo=datetime.UTC)
        return MessageInfo(n, when, "Anna Test", None, text, topic_id=topic)

    fake.messages[forum.chat_id] = [
        _topic_msg(14, 3, "appointment on Monday"),
        _topic_msg(13, 2, "packing list for the trip"),
        _topic_msg(12, None, "welcome to the forum"),
        _topic_msg(11, 4, "old plan"),
    ]
    # Slice 3 verify: 3 "Trips" and 5 "General" messages in "Family Forum" (the word "picnic"
    # in two General and one Trips message); "Travel Forum" holds the 25-message "Trips" topic
    # and two topics named "Plans", so "exactly 3 Trips" stays true in "Family Forum".
    fake.messages[forum.chat_id] += [  # older than the slice 1 messages; index 1 unchanged
        _topic_msg(6, 2, "picnic by the lake on the trip"),
        _topic_msg(5, None, "picnic on Sunday"),
        _topic_msg(4, 2, "train tickets booked"),
        _topic_msg(3, 1, "picnic basket is ready"),
        _topic_msg(2, None, "dinner at seven"),
        _topic_msg(1, 1, "good morning"),
    ]
    travel = ChatInfo(-1001000000183, ChatKind.SUPERGROUP, "Travel Forum", None, False, forum=True)
    fake.dialogs.append(travel)
    fake.topics[travel.chat_id] = {
        1: FakeTopic("General"),
        2: FakeTopic("Trips"),
        3: FakeTopic("Plans"),
        4: FakeTopic("plans"),
    }
    fake.messages[travel.chat_id] = [_topic_msg(n, 2, f"trip note {n}") for n in range(25, 0, -1)]
    fake.messages[plain.chat_id] = [_topic_msg(5, None, "hello from the plain group")]
    forum_search = fake.search_global_page

    async def _forum_search(words: str, **kwargs: Any) -> Any:
        if words == "packing":
            fake._record("search_global_page", words, kwargs["cursor"])
            hit = fake.messages[forum.chat_id][1]
            return GlobalPage((Hit(forum.chat_id, hit.date, hit),), None, True)
        return await forum_search(words, **kwargs)

    fake.search_global_page = _forum_search  # type: ignore[method-assign]

    # Slice 4 verify, only with TG_FAKE_TOPICS_FLAG (a file path): "Family Forum" has 3 unread
    # messages, and the topic-check request fails while that file exists.
    topics_flag = os.environ.get("TG_FAKE_TOPICS_FLAG")
    if topics_flag:
        from tg_reader.telegram.models import UnreadState

        unread = UnreadState(3, 0, False, _at(11), None, False)
        fake.dialogs[fake.dialogs.index(forum)] = dataclasses.replace(forum, unread=unread)
        topic_titles = fake.topic_titles

        async def _topic_titles(chat_id: int, numbers: tuple[int, ...]) -> dict[int, str]:
            if os.path.exists(topics_flag):  # noqa: ASYNC240 (a test flag file)
                fake._record("topic_titles", chat_id, numbers)
                raise TgError("ChannelInvalid")
            return await topic_titles(chat_id, numbers)

        fake.topic_titles = _topic_titles  # type: ignore[method-assign]

        # Global search for "appointment" finds only the "Medical" message (#14).
        async def _medical_search(words: str, **kwargs: Any) -> Any:
            if words == "appointment":
                fake._record("search_global_page", words, kwargs["cursor"])
                hit = fake.messages[forum.chat_id][0]
                return GlobalPage((Hit(forum.chat_id, hit.date, hit),), None, True)
            return await _forum_search(words, **kwargs)

        fake.search_global_page = _medical_search  # type: ignore[method-assign]

    # Opt-in: only with TG_FAKE_REFUSE_THREAD=1 (like the other TG_FAKE_ variables), because the
    # error fires on the first `messages_after` call of the whole process, in any scene.
    if os.environ.get("TG_FAKE_REFUSE_THREAD") == "1":
        fake.errors["messages_after"] = TgError("MsgIdInvalid")

    # Spec 015 review-gate scene, only when TG_FAKE_REVIEW_SCENE=1 (the other stdio tests never
    # set it). "New Client Y" (-104) appears in the dialog list once the file named by
    # TG_FAKE_LATE_CHAT_FLAG exists, so it is a chat added after the review day. The server clock
    # jumps 100 s on every reading, so the 60 s chat-list cache never hides the new chat.
    clock = None
    if os.environ.get("TG_FAKE_REVIEW_SCENE") == "1":

        def _chat(chat_id: int, name: str, kind: ChatKind = ChatKind.PERSON) -> ChatInfo:
            # Every scene chat has unread messages (spec 015 verify: a closed chat with unread).
            count = {-101: 2, -102: 3, -103: 4, -104: 9}[chat_id]
            return unread_chat(
                chat_id, kind, name, count=count, last=_utc(2026, 12, 1, 9, 0),
                username="new_client_y" if chat_id == -104 else None,
            )  # fmt: skip

        fake.dialogs = [
            _chat(-101, "Anna Test"),
            _chat(-103, "Client Project X", ChatKind.GROUP),
        ]
        fake.errors.clear()
        late = _chat(-104, "New Client Y", ChatKind.GROUP)
        late_boris = _chat(-102, "Boris Test")  # also late: closed once the flag file exists
        fake.senders["boris_test"] = ChatInfo(
            -102, ChatKind.PERSON, "Boris Test", "boris_test", False
        )
        # Spec 015 slice 7: "New Client Y" is also a public chat the owner has joined.
        fake.public["new_client_y"] = ChatInfo(
            -104, ChatKind.CHANNEL, "New Client Y", "new_client_y", False, joined=False
        )
        fake.public["test_channel"] = ChatInfo(
            -1001000000500, ChatKind.CHANNEL, "Test Channel", "test_channel", False, joined=False
        )
        for cid in (-101, -102, -103, -104, -1001000000500):
            fake.messages[cid] = [
                MessageInfo(1, _utc(2026, 12, 1, 9, 0), "Ann", None, f"review scene text {cid}")
            ]
        # A word held only by New Client Y, and a message in Anna Test forwarded from it.
        fake.messages[-104] = [MessageInfo(2, _utc(2026, 12, 1, 9, 5), "Ann", None, "zebracanary")]
        fake.messages[-101].insert(
            0,
            MessageInfo(
                3, _utc(2026, 12, 1, 9, 10), "Ann", None, "walrusfox lunch",
                forward="forwarded from New Client Y", forward_source=late,
            ),
        )  # fmt: skip
        fake.global_pages[None] = GlobalPage(
            (Hit(-104, _utc(2026, 12, 1, 9, 5), fake.messages[-104][0]),), None, True
        )
        flag = os.environ.get("TG_FAKE_LATE_CHAT_FLAG")
        plain_dialogs = _ReportTelegram.list_dialogs

        # "plan": page 1 holds two newer hits (Anna Test 09:10, Client Project X 09:08) and, only
        # once the late-chat flag exists, the OLDEST hit (07:00) in New Client Y; the cursor says
        # more pages follow. The clock spends the search budget on page 1, so the answer ends with
        # "ask for results before <moment>", set by the oldest hit that may be shown.
        plan_next = SearchCursor(1, None, 3)

        def _plan_hit(chat_id: int, message_id: int, hour: int, minute: int) -> Hit:
            when = _utc(2026, 12, 1, hour, minute)
            return Hit(chat_id, when, MessageInfo(message_id, when, "Ann", None, "plan item"))

        def _plan_pages(cursor: Any) -> Any:
            if cursor is not None:
                return GlobalPage((), None, True)
            hits = [_plan_hit(-101, 10, 9, 10), _plan_hit(-103, 11, 9, 8)]
            if flag and os.path.exists(flag):  # noqa: ASYNC240 - a tiny local check in a test script
                hits.append(_plan_hit(-104, 12, 7, 0))
            return GlobalPage(tuple(hits), plan_next, False)

        fake.plan_pages = _plan_pages

        async def _list_dialogs(self: Any) -> Any:
            result = await plain_dialogs(self)
            if flag and os.path.exists(flag):  # noqa: ASYNC240 - a tiny local check in a test script
                result.extend((late, late_boris))
            return result

        _ReportTelegram.list_dialogs = _list_dialogs  # type: ignore[method-assign]
        ticks = [0.0]

        frozen = os.environ.get("TG_FAKE_FROZEN_CLOCK") == "1"  # keeps the 60 s cache live

        def clock() -> float:
            if not frozen:
                ticks[0] += 100.0
            return ticks[0]

    # Spec 019 scene, only when TG_FAKE_UNANSWERED_SCENE=1 (the other stdio tests never set it):
    # it replaces the dialog list. Last messages sit at 09:00, 06:00, 05:00 and 10:00 of today's
    # LOCAL date, so with the real clock they are in the past once it is later than 10:00 locally.
    if os.environ.get("TG_FAKE_UNANSWERED_SCENE") == "1":
        today = datetime.datetime.now().astimezone().replace(second=0, microsecond=0)

        def _at(hour: int) -> datetime.datetime:
            if os.environ.get("TG_FAKE_MISSED_CALLS_ONLY") == "1":
                # The stdio test must not depend on the time of day: the same order and gaps,
                # counted back from now (hour 12 of the scene is now).
                return (today - datetime.timedelta(hours=12 - hour)).astimezone(datetime.UTC)
            return today.replace(hour=hour, minute=0).astimezone(datetime.UTC)

        def _ago(hours: int) -> datetime.datetime:
            return datetime.datetime.now(datetime.UTC).replace(second=0, microsecond=0) - (
                datetime.timedelta(hours=hours)
            )

        person, saved = ChatKind.PERSON, ChatKind.SAVED_MESSAGES
        fake.dialogs = [
            unread_chat(2001, person, "Anna Test", last=_at(6), mute=True, last_out=False),
            unread_chat(2002, person, "Boris Test", last=_at(8), last_out=True),
            unread_chat(2003, person, "Clara Test", last=_at(9), archived=True, last_out=False),
            # A missed call is a service message from the other person: `last_out` is False.
            # Changed on purpose by spec 025: a missed call now carries a call, so its line says
            # so. Old line: `unread_chat(2004, person, "Dmitri Test", last=_at(5), last_out=False)`.
            unread_chat(2004, person, "Dmitri Test", last=_at(5), last_out=False,
                        last_call=CallInfo(False, False, CallResult.MISSED, None)),
            # Spec 025: an answered incoming call (not listed) and a missed video call (listed).
            unread_chat(2012, person, "Frank Test", last=_at(5), last_out=False,
                        last_call=CallInfo(False, False, CallResult.ANSWERED, 60)),
            unread_chat(2013, person, "Ivan Client", last=_at(4), last_out=False,
                        last_call=CallInfo(True, False, CallResult.MISSED, None)),
            unread_chat(2005, person, "Deleted Account", last=_at(7), last_out=False, deleted=True),
            unread_chat(2006, person, "Erin Test", last=_at(7), last_out=False, last_signup=True),
            unread_chat(777000, person, "Telegram", last=_at(7), last_out=False),
            unread_chat(2008, ChatKind.BOT, "Bot Test", last=_at(7), last_out=False),
            unread_chat(2009, ChatKind.GROUP, "Family Group", last=_at(7), last_out=False),
            unread_chat(2010, saved, "Saved Messages", last=_at(7), last_out=False),
            unread_chat(-5, person, "Excluded Person", last=_at(10), last_out=False),
            # Spec 019 slice 2: a person who has waited 3 days (72 hours before the real clock).
            unread_chat(2011, person, "Gleb Test", last=_ago(72), last_out=False),
        ]  # fmt: skip
        if os.environ.get("TG_FAKE_MISSED_CALLS_ONLY") == "1":
            # Spec 025 stdio test: no 72-hour waiter, so "waiting at least 48 hours" has nothing
            # to show; plus a muted and archived chat with a missed call (the line ends with
            # "missed call, muted, archived"). Only under this flag, other tests keep their scene.
            fake.dialogs = [d for d in fake.dialogs if d.chat_id != 2011]
            fake.dialogs.append(
                unread_chat(2014, person, "Olga Partner", last=_at(3), mute=True, archived=True,
                            last_out=False,
                            last_call=CallInfo(False, False, CallResult.MISSED, None))
            )  # fmt: skip
        fake.errors.clear()
        fake.notify_defaults_value = NotifyDefaults(users=False, groups=False, channels=False)
        for dialog in fake.dialogs:
            fake.messages[dialog.chat_id] = [
                MessageInfo(1, _utc(2026, 12, 1, 9, 0), "Ann", None, "pineapplecanary")
            ]

    # Spec 022 scene, only when TG_FAKE_SENT_SCENE=1: it replaces the dialog list. Times are
    # 18 Dec 2026 in LOCAL time. `outbox_read_max` below `last_id` means "not read yet".
    if os.environ.get("TG_FAKE_SENT_SCENE") == "1":

        def _local(hour: int, minute: int = 0, day: int = 18) -> datetime.datetime:
            return datetime.datetime(2026, 12, day, hour, minute).astimezone(datetime.UTC)

        person, saved = ChatKind.PERSON, ChatKind.SAVED_MESSAGES

        def _sent(chat_id: int, kind: ChatKind, name: str, when: Any, read: int, **kw: Any) -> Any:
            return unread_chat(
                chat_id,
                kind,
                name,
                last=when,
                last_out=True,
                last_id=100,
                outbox_read_max=read,
                **kw,
            )

        fake.dialogs = [
            _sent(3001, person, "Anna Test", _local(6), 90, mute=True),
            _sent(3002, person, "Boris Test", _local(9, 12, 16), 100),
            _sent(3003, person, "Clara Test", _local(10, 0, 16), 100, archived=True),
            _sent(3004, person, "Call Test", _local(8), 90, last_service=True),
            unread_chat(3005, person, "Egor Test", last=_local(8), last_out=False, last_id=100),
            _sent(3006, person, "Deleted Account", _local(8), 90, deleted=True),
            _sent(3007, ChatKind.BOT, "Bot Test", _local(8), 90),
            _sent(3008, ChatKind.GROUP, "Family Group", _local(8), 90),
            _sent(3009, saved, "Saved Messages", _local(8), 90),
            _sent(-5, person, "Excluded Person", _local(11), 90),
            _sent(3010, person, "Dana Test", _local(9, 0, 10), 100),
            _sent(3011, person, "Gleb Test", _local(9, 30, 17), 100),
        ]  # fmt: skip
        # Slice 2 read times: Boris answers 09:40 on 16 Dec; Clara's is hidden; Gleb's request
        # fails with an unexpected error. Dana's message is 8 days old: no request goes out.
        fake.outbox_reads = {
            3002: OutboxRead(_local(9, 40, 16)),
            3003: OutboxRead(None),
            3011: TgError("SOMETHING_ODD"),
        }
        fake.errors.clear()
        wait_seconds = os.environ.get("TG_FAKE_SENT_WAIT")  # a flood wait once, on the first ask
        if wait_seconds:
            fake.errors["outbox_read_date"] = FloodWait(int(wait_seconds))
        fake.notify_defaults_value = NotifyDefaults(users=False, groups=False, channels=False)
        for dialog in fake.dialogs:
            fake.messages[dialog.chat_id] = [
                MessageInfo(1, _utc(2026, 12, 1, 9, 0), "Ann", None, "pineapplecanary")
            ]
    # Spec 024 scene for `saved_tags`, only when TG_FAKE_TAGS_SCENE is set (the other stdio tests
    # never set it). The default dialog list already holds Saved Messages (-12). "basic": the tags
    # "⭐ Read later" (2) and "🔥" (1), listed fewest first so the sort shows; "none": no tags;
    # "custom": a named and an unnamed custom-emoji tag. Excluding Saved Messages is done by the
    # driver, with TG_FAKE_EXCLUDED_LIST holding -12.
    from tg_reader.telegram.models import SavedTag

    tags_scene = os.environ.get("TG_FAKE_TAGS_SCENE")
    if tags_scene == "basic":
        fake.saved_tags = [
            SavedTag("e:\U0001f525", "\U0001f525", None, 1),
            SavedTag("e:\u2b50", "\u2b50", "Read later", 2),
        ]
    elif tags_scene == "messages":
        # Spec 024 slice 2: the same tags plus three Saved Messages (-12), newest first.
        # 10 "Pasta recipe" [Read later], 11 "Flight times" [Read later, flame], 12 "Idea for the
        # trip" [none]. With TG_FAKE_TAGS_FORWARD=1, message 10 is a forward from chat -40, which
        # the driver puts on the temporary exclusion list.
        # Telegram's order is by count, highest first, and the labels of a message follow it.
        fake.saved_tags = [
            SavedTag("e:\u2b50", "\u2b50", "Read later", 2),
            SavedTag("e:\U0001f525", "\U0001f525", None, 1),
        ]

        def _saved(message_id: int, hour: int, text: str, **extra: Any) -> MessageInfo:
            when = datetime.datetime(2026, 12, 18, hour, 0, tzinfo=datetime.UTC)
            return MessageInfo(message_id, when, "Me Test", None, text, **extra)

        fwd: dict[str, Any] = {}
        if os.environ.get("TG_FAKE_TAGS_FORWARD") == "1":
            fwd = {
                "forward": "forwarded from Hidden Source Test",
                "forward_source": ChatInfo(-40, ChatKind.GROUP, "Hidden Source Test", None, False),
            }
        fake.messages[-12] = [
            _saved(12, 11, "Idea for the trip"),
            _saved(11, 10, "Flight times"),
            _saved(10, 9, "Pasta recipe", **fwd),
        ]
        fake.message_tags = {
            10: ("e:\u2b50",),
            11: ("e:\u2b50", "e:\U0001f525"),
        }
    elif tags_scene == "custom":
        fake.saved_tags = [
            SavedTag("c:101", None, None, 1),
            SavedTag("c:100", None, "Ideas", 3),
        ]

    # Spec 024 scene for `chat_folders`, only when TG_FAKE_FOLDERS_SCENE is set. "basic": folders
    # Family [Anna Test, Family Group], Projects [Trip Group Test], Work [Anna Test]; with
    # TG_FAKE_EXCLUDED_LIST holding "folder: Work", Anna Test is closed too. "none": no folders.
    # "unreadable": the folder list fails.
    from tg_reader.access import FolderRule

    folders_scene = os.environ.get("TG_FAKE_FOLDERS_SCENE")
    if folders_scene:
        last = datetime.datetime(2026, 12, 18, 9, 0, tzinfo=datetime.UTC)
        fake.dialogs = [
            unread_chat(-60, ChatKind.PERSON, "Anna Test", count=2, last=last),
            unread_chat(-61, ChatKind.GROUP, "Family Group", count=1, last=last),
            unread_chat(-62, ChatKind.GROUP, "Trip Group Test", last=last),
        ]
        fake.errors.clear()
        # The last message of Anna Test holds a distinctive word; no answer may show it.
        fake.messages[-60] = [
            MessageInfo(900, last, "Anna Test", None, "zebra crossing at noon"),
        ]
        if folders_scene == "basic":
            fake.folders = [
                FolderRule("Family", frozenset({-60, -61})),
                FolderRule("Projects", frozenset({-62})),
                FolderRule("Work", frozenset({-60})),
            ]
        elif folders_scene == "unreadable":
            fake.errors["list_folders"] = TgError("RpcCallFail")
        elif folders_scene == "family":
            # Family [Anna Test, Family Group (muted, read)], Work [Anna Test]; Boris Test in none.
            earlier = datetime.datetime(2026, 12, 18, 8, 0, tzinfo=datetime.UTC)
            fake.dialogs = [
                unread_chat(-60, ChatKind.PERSON, "Anna Test", count=2, last=last),
                unread_chat(-61, ChatKind.GROUP, "Family Group", last=earlier, mute=True),
                unread_chat(-63, ChatKind.PERSON, "Boris Test", count=1, last=last),
            ]
            fake.folders = [
                FolderRule("Family", frozenset({-60, -61})),
                FolderRule("Work", frozenset({-60})),
            ]
        elif folders_scene == "duplicate":
            fake.folders = [
                FolderRule("Family", frozenset({-60})),
                FolderRule("Family", frozenset({-61})),
            ]
        elif folders_scene in ("many21", "many120"):
            total = 21 if folders_scene == "many21" else 120
            fake.dialogs = [
                unread_chat(
                    -(1000 + n),
                    ChatKind.GROUP,
                    f"Bulk Group {n}",
                    last=last - datetime.timedelta(minutes=n),
                )
                for n in range(total)
            ]
            fake.folders = [FolderRule("Family", frozenset(c.chat_id for c in fake.dialogs))]
        elif folders_scene == "only_excluded":
            fake.folders = [FolderRule("Family", frozenset({-60}))]  # list holds "-60"
        elif folders_scene == "exclude_muted":
            # Every group by type, leaving out muted chats; Family Group is muted (added by name
            # a muted chat would stay, so it is only type-included here).
            fake.dialogs = [
                unread_chat(-61, ChatKind.GROUP, "Family Group", last=last, mute=True),
                unread_chat(-62, ChatKind.GROUP, "Trip Group Test", last=last),
            ]
            fake.folders = [FolderRule("Family", groups=True, exclude_muted=True)]
        elif folders_scene == "all_groups":
            fake.folders = [
                FolderRule("Family", groups=True, excluded_ids=frozenset({-62})),
            ]
        elif folders_scene == "shared":
            fake.folders = [FolderRule("Family", frozenset({-62}), is_chatlist=True)]
    # Spec 034 scene for `folder_digest`, only when TG_FAKE_DIGEST_SCENE is set. Folder
    # "Channels" holds "Trip Group Test" (active), "Family Group" (silent: its last message
    # is 30 hours old), "Muted Archived Test" (muted and archived) and "Work Forum" (a
    # forum whose topic 2 the test's exclusion list closes with a `topic:` line); folder
    # "Work" holds "Anna Test", who is outside "Channels" — the test's list excludes
    # "folder: Work", so she is closed too. Times are relative to the real clock.
    if os.environ.get("TG_FAKE_DIGEST_SCENE") == "1":
        now = datetime.datetime.now(datetime.UTC).replace(microsecond=0)

        def _ago(hours: float) -> datetime.datetime:
            return now - datetime.timedelta(hours=hours)

        person, group, supergroup = ChatKind.PERSON, ChatKind.GROUP, ChatKind.SUPERGROUP
        anna = unread_chat(4301, person, "Anna Test", last=_ago(1), last_out=False, last_id=5)
        trip = unread_chat(-1301, group, "Trip Group Test", last=_ago(1), last_out=False, last_id=9)
        family = unread_chat(-1302, group, "Family Group", last=_ago(30), last_out=False, last_id=4)
        muted_archived = unread_chat(
            -1303,
            group,
            "Muted Archived Test",
            last=_ago(2),
            last_out=False,
            mute=True,
            archived=True,
            last_id=3,
        )
        forum_chat = unread_chat(
            -1304, supergroup, "Work Forum", last=_ago(1), last_out=False, last_id=6
        )
        forum = replace(forum_chat, forum=True)
        fake.dialogs = [anna, trip, family, muted_archived, forum]
        fake.folders = [
            FolderRule(
                "Channels",
                frozenset({trip.chat_id, family.chat_id, muted_archived.chat_id, forum.chat_id}),
            ),
            FolderRule("Work", frozenset({anna.chat_id})),
        ]
        fake.errors.clear()
        fake.messages[trip.chat_id] = [
            MessageInfo(
                9, _ago(1), "Boris Test", None, "the cabin is booked", link="https://t.me/c/1301/9"
            ),
            MessageInfo(
                8, _ago(3), "Anna Test", None, "which weekend?", link="https://t.me/c/1301/8"
            ),
            MessageInfo(7, _ago(5), "Boris Test", None, "older plan", link="https://t.me/c/1301/7"),
            MessageInfo(6, _ago(7), "Anna Test", None, "oldest plan", link="https://t.me/c/1301/6"),
        ]
        fake.messages[muted_archived.chat_id] = [
            MessageInfo(
                3, _ago(2), "Anna Test", None, "archived hello", link="https://t.me/c/1303/3"
            ),
        ]
        fake.messages[forum.chat_id] = [
            MessageInfo(
                6,
                _ago(1),
                "Anna Test",
                None,
                "agenda for monday",
                topic_id=1,
                link="https://t.me/c/1304/6",
            ),
            MessageInfo(
                5,
                _ago(2),
                "Boris Test",
                None,
                "secret topic words",
                topic_id=2,
                link="https://t.me/c/1304/5",
            ),
        ]
        from fakes import FakeTopic

        fake.topics[forum.chat_id] = {
            1: FakeTopic("General"),
            2: FakeTopic("Secret"),
        }

    # Spec 023 (extended on purpose by spec 023): "Anna Test" (4200) with the file messages 70, 71,
    # 74 to 78 of functional spec 023 section 1; message 500 does not exist.
    from attachment_scene import add_scene

    add_scene(fake)

    # Spec 050 (additive, default off): the picture messages of `picture_scene`.
    if os.environ.get("TG_FAKE_PICTURE_SCENE"):
        from picture_scene import add_pictures

        add_pictures(fake)

    # Spec 035 verify (additive, default off): messages 101 to 104 (XLSX, PPTX, old formats).
    if os.environ.get("TG_FAKE_ATT_OFFICE"):
        from attachment_scene import add_office_scene

        add_office_scene(fake)

    # Spec 023 verify (additive, default off): the privacy scene of slice 5. TG_FAKE_ATT_PRIVACY=1
    # adds it with "Trip Group Test" (-1100) holding message 12 by "Boris Test"; "protected" makes
    # that group protected with PDF message 14. In the review scene the late chat -104 ("New
    # Client Y") gets the file message 3, so it is the closed chat once TG_FAKE_LATE_CHAT_FLAG
    # exists (the scene's own chat -1002 is dropped).
    privacy = os.environ.get("TG_FAKE_ATT_PRIVACY")
    if privacy:
        from attachment_scene import (
            NEW_CLIENT_Y,
            _file_message,
            _script_file,
            add_privacy_scene,
            contract_pdf,
            padded_to,
        )

        add_privacy_scene(fake, trip_protected=privacy == "protected")
        fake.dialogs.remove(NEW_CLIENT_Y)
        del fake.messages[NEW_CLIENT_Y.chat_id]
        del fake.facts[(NEW_CLIENT_Y.chat_id, 3)]
        del fake.files[(NEW_CLIENT_Y.chat_id, 3)]
        if os.environ.get("TG_FAKE_REVIEW_SCENE") == "1":
            _late = ChatInfo(-104, ChatKind.GROUP, "New Client Y", "new_client_y", False)
            _three = _file_message(_late, 3, _late, "y.pdf", 3)
            fake.messages[-104] = [_three, *fake.messages[-104]]
            _script_file(fake, _late, _three, "y.pdf", padded_to(contract_pdf(), 86_016, b"\n"))

    # Spec 023 verify (additive, default off): a small budget, file delays, a wait or a failed
    # delivery for the attachment tool. TG_FAKE_ATT_BUDGET=0.3, TG_FAKE_ATT_DELAYS="71=0.4,70=0.01",
    # TG_FAKE_ATT_WAIT=20 (one FloodWait before the first fetch), TG_FAKE_ATT_FAIL=71.
    if os.environ.get("TG_FAKE_ATT_BUDGET"):
        import functools

        from tg_reader import service as _service

        _service.attachment_text = functools.partial(  # type: ignore[assignment]
            _service.attachment_text, budget=float(os.environ["TG_FAKE_ATT_BUDGET"])
        )
    from fakes import FakeFile

    from tg_reader.errors import FloodWait, TgError

    for _pair in filter(None, os.environ.get("TG_FAKE_ATT_DELAYS", "").split(",")):
        _num, _sec = _pair.split("=")
        _key = (4200, int(_num))
        fake.files[_key] = FakeFile(fake.files[_key].content, delay=float(_sec))
    if os.environ.get("TG_FAKE_ATT_FAIL"):
        _key = (4200, int(os.environ["TG_FAKE_ATT_FAIL"]))
        fake.files[_key] = FakeFile(b"x", fail=TgError("FileReferenceExpired"))
    if os.environ.get("TG_FAKE_ATT_WAIT"):
        fake.sequences["fetch_file"] = [FloodWait(int(os.environ["TG_FAKE_ATT_WAIT"])), None]

    # Spec 026 scene for `people_counts`, only when TG_FAKE_PEOPLE_SCENE is set (the other stdio
    # tests never set it). The group "Friends" (-1001000000001) is dated a few hours before the
    # real clock, because the service takes `now` from it. "basic": Anna Test 3, Boris Test 2.
    # "mixed": replies, reactions, forwards and service events. "many25": 25 senders.
    from tg_reader.telegram.models import ActivityItem

    people_scene = os.environ.get("TG_FAKE_PEOPLE_SCENE")
    if people_scene:
        friends = ChatInfo(-1001000000001, ChatKind.GROUP, "Friends", None, False)
        anna = ChatInfo(1, ChatKind.PERSON, "Anna Test", "anna_test", False)
        boris = ChatInfo(2, ChatKind.PERSON, "Boris Test", None, False)
        clara = ChatInfo(3, ChatKind.PERSON, "Clara Test", None, False)
        base = datetime.datetime.now(datetime.UTC).replace(microsecond=0) - datetime.timedelta(
            hours=5
        )

        def _act(msg_id: int, who: ChatInfo | None, **kw: Any) -> ActivityItem:
            return ActivityItem(
                msg_id,
                base + datetime.timedelta(minutes=msg_id),
                sender_source=who,
                sender_name=who.name if who else "",
                sender_username=who.username if who else None,
                **kw,
            )

        senders = [anna, boris, clara]
        if people_scene == "basic":
            items = [_act(i, anna) for i in (1, 2, 3)] + [_act(i, boris) for i in (4, 5)]
        elif people_scene == "mixed":
            items = [
                _act(20, anna), _act(22, anna, reactions=3), _act(23, anna, reactions=4),
                _act(25, anna, reply_to=22),  # her own reply
                _act(26, anna),  # a Star reaction only: counts 0
                _act(21, boris, reply_to=20),  # a reply to Anna
                _act(27, boris, reply_to=3),  # a reply to a message before the period
                _act(28, clara, forwarded=True), _act(29, clara, forwarded=True),
                _act(30, None, service=True), _act(31, None, service=True, reply_to=20),
                _act(32, None, service=True),
            ]  # fmt: skip
        elif people_scene == "many25":
            senders = [
                ChatInfo(100 + n, ChatKind.PERSON, f"Sender {n:02d}", None, False)
                for n in range(25)
            ]
            items = [
                _act(1 + 2 * n + k, who)
                for n, who in enumerate(senders)
                for k in range(2 if n < 20 else 1)
            ]
        elif people_scene in ("big12000", "slow"):
            # Spec 026 slice 3: 12,000 messages one second apart ending an hour ago. "slow" has
            # a clock of 3 s per history page (`no_sleep` adds nothing), so 2 minutes pass
            # after 40 pages, which is 4,000 messages.
            end_of_chat = base + datetime.timedelta(hours=4)
            items = [
                ActivityItem(
                    n,
                    end_of_chat - datetime.timedelta(seconds=12_000 - n),
                    sender_source=anna if n % 2 else boris,
                    sender_name=(anna if n % 2 else boris).name,
                )
                for n in range(1, 12_001)
            ]
            if people_scene == "slow":

                def clock() -> float:
                    return 3.0 * sum(1 for name, _ in fake.calls if name == "activity_page")

        elif people_scene == "period":
            # Spec 026 slice 5, `read_period`: 400 messages of 300 characters in "Friends" on
            # 17 December 2026 (local time, 3 minutes apart), and 300 older ones on 1 December
            # (numbers 401 to 700 are not used; the old ones are numbered below the period).
            items = []
            local = datetime.datetime(2026, 12, 17, 0, 0).astimezone()
            old = datetime.datetime(2026, 12, 1, 9, 0).astimezone()
            history = [
                MessageInfo(n, old + datetime.timedelta(seconds=n), anna.name, anna.username,
                            "old " * 10, link=f"https://t.me/c/1000000001/{n}")
                for n in range(1, 301)
            ] + [
                MessageInfo(n, local + datetime.timedelta(minutes=3 * (n - 300)), anna.name,
                            anna.username, "x" * 300, link=f"https://t.me/c/1000000001/{n}")
                for n in range(301, 701)
            ]  # fmt: skip
            fake.messages[friends.chat_id] = sorted(history, key=lambda m: -m.id)
        elif people_scene == "polls":
            # Spec 026 slice 6, `poll_voters`: the Lunch poll 12 (Anna Test and the owner voted
            # Pizza, Boris Test and Ivan Client Sushi), and one poll per refusal.

            from tg_reader.telegram.models import PollFacts, PollOptionFacts, PollVote

            ivan = ChatInfo(5, ChatKind.PERSON, "Ivan Client", "ivan_client", False)
            owner = ChatInfo(9, ChatKind.SAVED_MESSAGES, "Owner Test", None, False)
            trip = ChatInfo(-1001000000005, ChatKind.CHANNEL, "Trip Channel", None, False)
            senders = [anna, boris, clara, ivan, trip]
            items = []
            pizza, sushi = b"\x00", b"\x01"

            def _vote(who: ChatInfo) -> PollVote:
                return PollVote(who, who.name, who.username)

            lunch = PollFacts(
                True,
                public=True,
                total=4,
                options=(PollOptionFacts(pizza, "Pizza", 2), PollOptionFacts(sushi, "Sushi", 2)),
                question="Lunch?",
                owner_voted=True,
            )
            fid = friends.chat_id
            fake.polls[(fid, 12)] = lunch
            fake.poll_voters[(fid, 12)] = [
                (pizza, _vote(anna)), (pizza, _vote(owner)),
                (sushi, _vote(boris)), (sushi, _vote(ivan)),
            ]  # fmt: skip
            fake.polls[(fid, 13)] = replace(lunch, public=False)
            fake.polls[(fid, 14)] = PollFacts(False)
            fake.polls[(fid, 15)] = replace(lunch, owner_voted=False)
            fake.polls[(fid, 16)] = replace(lunch, total=0, owner_voted=False)
            fake.polls[(fid, 17)] = replace(lunch, from_channel=True)  # forwarded from a channel
            fake.polls[(trip.chat_id, 3)] = replace(lunch, from_channel=True)
            fake.polls[(fid, 20)] = PollFacts(
                True,
                public=True,
                total=620,
                options=(PollOptionFacts(pizza, "Pizza", 620),),
                question="Big?",
                owner_voted=True,
            )
            fake.poll_voters[(fid, 20)] = [
                (pizza, PollVote(anna, f"Voter {n}", None)) for n in range(620)
            ]
            public = ChatInfo(
                -1001000000003, ChatKind.SUPERGROUP, "Public Group", "test_public_group", False,
                joined=False,
            )  # fmt: skip
            fake.public["test_public_group"] = public
            fake.polls[(public.chat_id, 1)] = lunch
        else:
            raise SystemExit(f"unknown TG_FAKE_PEOPLE_SCENE {people_scene!r}")
        fake.errors.clear()
        fake.dialogs = [friends, *senders]
        fake.activity[friends.chat_id] = sorted(items, key=lambda i: -i.id)

    # Spec 038 (additive, default off): the scene of `message_reactions`, group "Friends".
    if os.environ.get("TG_FAKE_REACTIONS_SCENE") == "1":
        from tg_reader.telegram.models import ReactionCountFacts, ReactionEntry, ReactionFacts

        friends = ChatInfo(-1001000000001, ChatKind.GROUP, "Friends", None, False)
        thumb = ReactionCountFacts("e:\U0001f44d", 2, True)
        fake.dialogs = [friends]
        fake.reactions[(friends.chat_id, 12)] = ReactionFacts((thumb,))
        fake.reactions[(friends.chat_id, 13)] = ReactionFacts()
        anna = ChatInfo(1, ChatKind.PERSON, "Anna Test", "anna_test", False)
        when = datetime.datetime(2026, 12, 24, 10, 15).astimezone()
        fake.reactions[(friends.chat_id, 14)] = ReactionFacts(
            (ReactionCountFacts("e:\U0001f44d", 1),), can_see_list=True
        )
        fake.reaction_lists[(friends.chat_id, 14)] = [
            ReactionEntry(anna, anna.name, "e:\U0001f44d", anna.username, when)
        ]
        fake.dialogs.append(anna)

    # Spec 029: the scene of `search_windows_world.py` (windows around search results and the
    # folder filter); message 49 of "Trip Group Test" is by "Boris Test", so a temporary list
    # that excludes him shows "a hidden sender". The clock stands still (no search budget end).
    if os.environ.get("TG_FAKE_SEARCH_WINDOWS_SCENE") == "1":
        import search_windows_world

        windows_fake = search_windows_world.scene()
        trip_id = search_windows_world.TRIP.chat_id
        boris = search_windows_world.BORIS
        windows_fake.messages[trip_id] = [
            replace(m, sender_name=boris.name, sender_username=boris.username, sender_source=boris)
            if m.id == 49
            else m
            for m in windows_fake.messages[trip_id]
        ]
        fake = windows_fake  # type: ignore[assignment]

        def clock() -> float:
            return 0.0

    async def no_sleep(_: float) -> None:
        return None

    # Spec 028 scene, only when TG_FAKE_WAITING_SCENE=1 (the other stdio tests never set it): it
    # replaces the dialog list. Times are relative to the real clock. The driver passes
    # TG_FAKE_EXCLUDED_LIST holding 4106 (an excluded person) and -4203 (an excluded group).
    if os.environ.get("TG_FAKE_WAITING_SCENE") == "1":
        now = datetime.datetime.now(datetime.UTC).replace(second=0, microsecond=0)

        def _ago(hours: float) -> datetime.datetime:
            return now - datetime.timedelta(hours=hours)

        person, group = ChatKind.PERSON, ChatKind.GROUP
        anna = unread_chat(4101, person, "Anna Test", last=_ago(6), last_out=False, last_id=5)
        family = unread_chat(-4201, group, "Family Group", last=_ago(1), last_out=False)
        fake.dialogs = [
            anna,
            unread_chat(4102, person, "Clara Test", last=_ago(3), last_out=False,
                        last_service=True,
                        last_call=CallInfo(False, False, CallResult.MISSED, None)),
            unread_chat(4103, person, "Boris Test", last=_ago(17), last_out=True, last_id=10,
                        outbox_read_max=9),
            unread_chat(4104, person, "Eva Test", last=_ago(30), last_out=True, last_id=10,
                        outbox_read_max=10, mute=True, archived=True),
            unread_chat(4105, person, "Dana Test", last=_ago(2), last_out=True, last_id=10,
                        last_service=True),
            unread_chat(4106, person, "Excluded Person", last=_ago(1), last_out=False),
            unread_chat(4107, ChatKind.BOT, "Bot Test", last=_ago(1), last_out=False),
            unread_chat(4108, ChatKind.SAVED_MESSAGES, "Saved Messages", last=_ago(1),
                        last_out=True),
            family,
            unread_chat(-4202, group, "Done Group", last=_ago(1), last_out=True),
            unread_chat(-4203, group, "Excluded Group", last=_ago(1), last_out=False),
        ]  # fmt: skip

        # Spec 031 stdio scene: "Family Group" has one unanswered mention by Anna and one
        # hit that does not name the owner (shown as a reply); "Done Group" has none.
        fake.mentions_hits[-4201] = [
            MessageInfo(
                8,
                _ago(4),
                "Anna Test",
                None,
                "hey @test_user",
                sender_source=anna,
                names_owner=True,
            ),
            MessageInfo(
                7,
                _ago(5),
                "Boris Test",
                None,
                "following up",
                sender_source=None,
            ),
        ]

        fake.errors.clear()
        fake.notify_defaults_value = NotifyDefaults(users=False, groups=False, channels=False)

    # Spec 033 stdio scene: chats for the `unread_chats(chat=…)` checks. -901 stays closed
    # by the review gate (the record written below knows every other dialog chat), -902 is
    # put on the temporary exclusion list by the driver. Synthetic names only.
    if os.environ.get("TG_FAKE_UNREAD_NAMED_SCENE") == "1":
        _last = _utc(2026, 12, 24, 9, 0)
        fake.dialogs += [
            unread_chat(9101, ChatKind.PERSON, "Kino Market Test", count=4, mentions=1,
                        last=_last, username="kino_market"),
            unread_chat(9102, ChatKind.PERSON, "Read Chat Test", count=0, last=_last),
            unread_chat(9103, ChatKind.PERSON, "Marked Test", count=0, marked_unread=True,
                        last=_last),
            unread_chat(9104, ChatKind.PERSON, "Muted Test", count=2, last=_last, mute=True),
            unread_chat(9105, ChatKind.PERSON, "Kino Маркет", count=1, last=_last),
            unread_chat(9106, ChatKind.PERSON, "777777", count=3, last=_last),
            unread_chat(-901, ChatKind.PERSON, "Waiting Test", count=5, last=_last),
            unread_chat(-902, ChatKind.PERSON, "Hidden Test", count=5, last=_last),
        ] + [
            unread_chat(9200 + n, ChatKind.PERSON, f"Spec0 Chat {n}", count=1, last=_last)
            for n in range(25)
        ]  # fmt: skip

    # Spec 060 stdio scene: a short chat list with two drafts; -702 is put on the temporary
    # exclusion list by the driver. Synthetic names only.
    if os.environ.get("TG_FAKE_LIST_SCENE") == "1":

        def _drafted(chat: ChatInfo, text: str) -> ChatInfo:
            draft = DraftInfo(text, _utc(2026, 6, 10, 8, 40), (), None, None, False)
            return replace(chat, draft=draft)

        fake.dialogs = [
            _drafted(
                unread_chat(701, ChatKind.PERSON, "Anna Test", count=0,
                            last=_utc(2026, 6, 10, 9, 5)),
                "Hi Anna, about Friday: I can come at six.",
            ),
            _drafted(
                unread_chat(-702, ChatKind.GROUP, "Hidden Test", count=1,
                            last=_utc(2026, 6, 10, 9, 0)),
                "zqsecret",
            ),
            unread_chat(-703, ChatKind.CHANNEL, "City News Test", count=12,
                        last=_utc(2026, 6, 10, 8, 30)),
            unread_chat(-704, ChatKind.GROUP, "Family Group Test", count=3,
                        last=_utc(2026, 6, 9, 21, 10)),
        ]  # fmt: skip

    # Never read a real excluded-chats.txt: use the test's temporary list, or an
    # empty one in a new temporary folder, next to an empty opened-chats.txt (a missing file of
    # either fails closed).
    import tempfile
    from pathlib import Path

    given = os.environ.get("TG_FAKE_EXCLUDED_LIST")
    if given:
        list_path = Path(given)
    else:
        list_path = Path(tempfile.mkdtemp()) / "excluded-chats.txt"
        list_path.touch()
        (list_path.parent / "opened-chats.txt").touch()

    if os.environ.get("TG_FAKE_UNREAD_NAMED_SCENE") == "1":
        # Review mode opens every dialog chat but -901; the record is its baseline.
        import json

        known = sorted({c.chat_id for c in fake.dialogs} - {-901})
        (list_path.parent / "opened-chats.txt").write_text("mode: review\n", encoding="utf-8")
        (list_path.parent / "known-chats.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "account": 123456789,
                    "review_day": "2026-12-24T00:00:00Z",
                    "chats": known,
                }
            ),
            encoding="utf-8",
        )

    # Spec 020: always an explicit CallLog; the default folder must never be used in this process.
    import tempfile

    from tg_reader import call_log

    def _no_default_folder() -> Path:
        raise AssertionError("serve_fake must pass an explicit CallLog folder")

    call_log.default_folder = _no_default_folder
    log_dir = os.environ.get("TG_FAKE_READER_LOG_DIR")
    _call_log = call_log.CallLog(
        Path(log_dir) if log_dir else Path(tempfile.mkdtemp()),
        actions=frozenset(
            {
                "find_chats", "list_chats", "read_messages", "search_chat", "search_all_chats",
                "search_public_posts", "unread_chats", "read_around", "read_replies",
                "unanswered_chats", "sent_chats",
                "saved_tags", "saved_by_tag", "chat_folders", "folder_chats",
                "attachment_text",
                "list_topics",
                "people_counts",
                "read_period", "poll_voters",
                "message_reactions",  # spec 038
                "view_picture",  # spec 050
                "waiting_chats",  # spec 028
                "unanswered_mentions",  # spec 031
                "folder_digest",  # spec 034
                "my_messages",  # spec 059
                "chats_in_period",  # spec 076
                "search_in_files",  # spec 052
                "search_in_voice",  # spec 057
                "scheduled_messages",  # spec 062
                "morning_digest",  # spec 069
                "search_public_chats",  # spec 062
                "chat_info",  # spec 062
                "person_info",  # spec 071
                "new_reactions",  # spec 074
            }
        ),
    )  # fmt: skip

    configure_logging()
    try:
        if clock is None:
            build_server(lambda _creds: fake, no_sleep, list_path, call_log=_call_log).run(
                transport="stdio"
            )
        else:
            build_server(lambda _creds: fake, no_sleep, list_path, clock, call_log=_call_log).run(
                transport="stdio"
            )
    finally:
        # Spec 015 verify: leave the calls the fake saw where the driver can read them.
        log_path = os.environ.get("TG_FAKE_CALL_LOG")
        if log_path:
            Path(log_path).write_text(
                repr({"calls": fake.calls, "write_requests": fake.write_requests})
            )


if __name__ == "__main__":
    main()
