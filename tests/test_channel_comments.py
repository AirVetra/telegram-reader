"""Spec 043, comments under a channel post: every answer through the real MCP server over a
fake Telegram. Synthetic names only; the lists live in `tmp_path`.

@spec: 043-channel-comments
"""

import datetime
from pathlib import Path
from typing import Any

import catchup_world
import pytest
from default_access_world import CHAT_EXCLUDED, CHAT_NOT_OPEN, CREDS, call, lists, serve
from fakes import FakeTelegram
from mcp.server.mcpserver import MCPServer

from tg_reader import errors, formatting, secrets_store
from tg_reader.access import FolderRule
from tg_reader.server import build_server
from tg_reader.telegram.models import (
    HIDDEN_SENDER,
    ChatInfo,
    ChatKind,
    CommentsPage,
    GlobalPage,
    Hit,
    MessageInfo,
    PostHit,
    PostsPage,
)

NOW = datetime.datetime.now(datetime.UTC).replace(microsecond=0) - datetime.timedelta(hours=1)
NEWS = ChatInfo(-1000000000500, ChatKind.CHANNEL, "News Test", "news_test", False)
TALK = ChatInfo(-1000000000700, ChatKind.SUPERGROUP, "News Test Chat", "news_test_chat", False)
PRIVATE = ChatInfo(-1000000000501, ChatKind.CHANNEL, "Closed News Test", None, False)
GROUP = ChatInfo(-1000000000900, ChatKind.SUPERGROUP, "Book Circle Test", None, False)
ANNA = ChatInfo(42, ChatKind.PERSON, "Anna Test", "anna_test", False)
MARIA = ChatInfo(44, ChatKind.PERSON, "Maria Test", "maria_test", False)
MARIA_SOURCE = ChatInfo(44, ChatKind.PERSON, "", None, False)

POST = 5
HIDDEN = (
    "The comments of this post are in a chat that is excluded or not open, so they cannot be read."  # noqa: E501
)
NO_SECTION = "This post has no comments section. For an album, ask for the number of the item that shows the comments."  # noqa: E501
NONE_YET = "No comments yet."
NO_OLDER = "No older comments."
REFUSED = "Telegram does not let the reader read the comments of this post."
NO_NUMBER = "No message with this number in this chat."
SHORTENED = "Shortened: some of the replies are left out."
ASK = "Ask for between 1 and 100 replies."


def post(n: int = POST, comments: int | None = 12, **extra: object) -> MessageInfo:
    fields: dict[str, object] = {
        "id": n,
        "date": NOW,
        "sender_name": "News Test",
        "sender_username": None,
        "text": f"post text {n}",
        "comments": comments,
        "comments_group": None if comments is None else TALK.chat_id,
        "link": f"https://t.me/news_test/{n}",
    }
    return MessageInfo(**{**fields, **extra})  # type: ignore[arg-type]


def comment(n: int, **extra: object) -> MessageInfo:
    fields: dict[str, object] = {
        "id": n,
        "date": NOW,
        "sender_name": "Anna Test",
        "sender_username": "anna_test",
        "text": f"comment text {n}",
        "reply_to": 1000,
    }
    return MessageInfo(**{**fields, **extra})  # type: ignore[arg-type]


def more_line(n: int) -> str:
    return f"More comments exist; ask for replies before message {n}."


def ids(text: str) -> list[int]:
    return [int(line.split()[0][1:]) for line in text.split("\n") if line.startswith("#")]


def comment_lines(text: str) -> list[str]:
    return [line for line in text.split("\n") if line.startswith("comments:")]


@pytest.fixture
def fake() -> FakeTelegram:
    secrets_store.save(CREDS)
    f = FakeTelegram()
    f.dialogs = [NEWS, TALK, GROUP, ANNA]
    f.messages[NEWS.chat_id] = [post()]
    f.discussions[NEWS.chat_id] = TALK.chat_id
    f.comments[(NEWS.chat_id, POST)] = [comment(n) for n in (12, 11, 10)]
    return f


def server_of(fake: FakeTelegram, tmp_path: Path, **kwargs: str) -> MCPServer:
    return serve(fake, lists(tmp_path, **kwargs))


async def replies(server: MCPServer, **args: object) -> tuple[bool, str]:
    args.setdefault("chat", NEWS.chat_id)
    args.setdefault("message", POST)
    return await call(server, "read_replies", **args)


def names_of(fake: FakeTelegram) -> list[str]:
    return [name for name, _ in fake.calls]


def reader_calls(fake: FakeTelegram) -> list[str]:
    checks = {"connect", "get_me", "list_dialogs", "list_folders", "export_peers", "disconnect"}
    return [name for name in names_of(fake) if name not in checks]


# --- 2.2 the count line ------------------------------------------------------


async def test_ac_1_the_count_line_and_no_new_request(fake: FakeTelegram, tmp_path: Path) -> None:
    server = server_of(fake, tmp_path)
    error, text = await call(server, "read_messages", chat=NEWS.chat_id)
    assert not error
    assert comment_lines(text) == ["comments: 12"]
    with_count = names_of(fake)
    fake.calls.clear()
    fake.messages[NEWS.chat_id] = [post(comments=None)]
    await call(server_of(fake, tmp_path), "read_messages", chat=NEWS.chat_id)
    assert names_of(fake) == with_count


@pytest.mark.parametrize("comments", [None, 0])
async def test_ac_2_no_line_without_comments(
    fake: FakeTelegram, tmp_path: Path, comments: int | None
) -> None:
    fake.messages[NEWS.chat_id] = [post(comments=comments)]
    error, text = await call(server_of(fake, tmp_path), "read_messages", chat=NEWS.chat_id)
    assert not error
    assert comment_lines(text) == []


def hide_group(fake: FakeTelegram, tmp_path: Path, how: str) -> MCPServer:
    """The server with "News Test Chat" hidden the given way."""
    if how == "number":
        return server_of(fake, tmp_path, excluded=f"{TALK.chat_id}\n")
    if how == "topic":
        return server_of(fake, tmp_path, excluded=f"topic: {TALK.chat_id} 7\n")
    if how == "folder":
        fake.folders = [FolderRule("Work", included_ids=frozenset({TALK.chat_id}))]
        return server_of(fake, tmp_path, excluded="folder: Work\n")
    assert how == "all groups"
    fake.folders = [FolderRule("Work", groups=True)]
    fake.dialogs.remove(TALK)
    fake.dialogs.remove(GROUP)
    return server_of(fake, tmp_path, excluded="folder: Work\n")


HOW = ["number", "topic", "folder", "all groups"]


@pytest.mark.parametrize("how", HOW)
async def test_ac_3_no_count_line_for_a_hidden_group_anywhere(
    fake: FakeTelegram, tmp_path: Path, how: str
) -> None:
    fake.messages[NEWS.chat_id] = [post(n=POST)]
    server = hide_group(fake, tmp_path, how)
    news = NEWS.chat_id
    hit = Hit(news, NOW, post())
    fake.global_pages[None] = GlobalPage((hit,), None, True)
    fake.posts_pages[None] = PostsPage((PostHit(NEWS, NOW, post()),), None, True)
    answers = [
        await call(server, "read_messages", chat=news),
        await call(server, "read_around", chat=news, message=POST),
        await call(server, "search_chat", chat=news, words="post"),
        await call(server, "search_all_chats", words="post"),
        await call(server, "search_public_posts", hashtag="#news"),
    ]
    for error, text in answers:
        assert not error, text
        assert "post text 5" in text
        assert comment_lines(text) == [], text


async def test_ac_3_the_review_gate_hides_the_count(fake: FakeTelegram, tmp_path: Path) -> None:
    fake.dialogs.remove(TALK)
    server = server_of(fake, tmp_path, opened="mode: review\n")
    await call(server, "read_messages", chat=NEWS.chat_id)  # writes the record
    fake.add_chat(TALK)  # joined after the review day, not opened
    error, text = await call(server, "read_messages", chat=NEWS.chat_id)
    assert not error
    assert comment_lines(text) == []


async def test_ac_3_an_open_group_shows_the_count_in_other_answers(
    fake: FakeTelegram, tmp_path: Path
) -> None:
    """The control of the hidden cases: the same calls with an open group show the line."""
    server = server_of(fake, tmp_path)
    fake.global_pages[None] = GlobalPage((Hit(NEWS.chat_id, NOW, post()),), None, True)
    fake.posts_pages[None] = PostsPage((PostHit(NEWS, NOW, post()),), None, True)
    for tool, args in (
        ("search_chat", {"chat": NEWS.chat_id, "words": "post"}),
        ("search_all_chats", {"words": "post"}),
        ("search_public_posts", {"hashtag": "#news"}),
    ):
        error, text = await call(server, tool, **args)
        assert not error
        assert comment_lines(text) == ["comments: 12"], tool


async def shown_by(fake: FakeTelegram, tmp_path: Path, tool: str, excluded: str) -> str:
    """`unread_chats` or `folder_digest` with a clock that leaves them time to read."""
    fake.dialogs = [
        catchup_world.chat(NEWS.chat_id, ChatKind.CHANNEL, "News Test", count=1, mark=POST - 1),
        TALK,
    ]
    fake.folders = [FolderRule("Family", included_ids=frozenset({NEWS.chat_id}))]
    server = catchup_world.serve(fake, lists(tmp_path, excluded=excluded))
    args: dict[str, object] = {"per_chat": 5} if tool == "unread_chats" else {"folder": "Family"}
    error, text = await call(server, tool, **args)
    assert not error, text
    assert f"post text {POST}" in text, text
    return text


@pytest.mark.parametrize("tool", ["unread_chats", "folder_digest"])
async def test_ac_3_messages_of_a_hidden_group(
    fake: FakeTelegram, tmp_path: Path, tool: str
) -> None:
    text = await shown_by(fake, tmp_path, tool, f"{TALK.chat_id}\n")
    assert comment_lines(text) == []


@pytest.mark.parametrize("tool", ["unread_chats", "folder_digest"])
async def test_ac_3_messages_of_an_open_group(
    fake: FakeTelegram, tmp_path: Path, tool: str
) -> None:
    assert comment_lines(await shown_by(fake, tmp_path, tool, "")) == ["comments: 12"]


async def test_ac_4_a_group_message_has_no_line(fake: FakeTelegram, tmp_path: Path) -> None:
    fake.messages[GROUP.chat_id] = [comment(8, reply_to=None)]
    error, text = await call(server_of(fake, tmp_path), "read_messages", chat=GROUP.chat_id)
    assert not error
    assert comment_lines(text) == []


# --- 2.3 the answer ----------------------------------------------------------


async def test_ac_5_post_and_comments_newest_first(fake: FakeTelegram, tmp_path: Path) -> None:
    fake.comments[(NEWS.chat_id, POST)] = [
        comment(12, reply_to=10, reply_top=1000),
        comment(11),
        comment(10, reply_top=1000),
    ]
    error, text = await replies(server_of(fake, tmp_path))
    assert not error, text
    lines = text.split("\n")
    assert lines[:3] == [formatting.HEADER, "", f"Comments under post {POST}"]
    assert lines[3].startswith(f"#{POST}  ")
    assert "comments: 12" in lines
    assert ids(text) == [POST, 12, 11, 10]
    assert [line for line in lines if line.startswith("reply to")] == ["reply to comment 10"]
    assert "Comments under post" in text and "More comments" not in text


async def test_ac_6_an_excluded_commenter_is_hidden(fake: FakeTelegram, tmp_path: Path) -> None:
    fake.dialogs.append(MARIA)
    fake.comments[(NEWS.chat_id, POST)] = [
        comment(
            12,
            sender_name="Maria Test",
            sender_username="maria_test",
            sender_source=MARIA_SOURCE,
        )
    ]
    error, text = await replies(server_of(fake, tmp_path, excluded=f"{MARIA.chat_id}\n"))
    assert not error
    assert HIDDEN_SENDER in text
    assert "Maria" not in text and "maria_test" not in text


@pytest.mark.parametrize(
    ("channel", "base"),
    [(NEWS, "https://t.me/news_test/5"), (PRIVATE, "https://t.me/c/501/5")],
    ids=["public", "private"],
)
async def test_ac_7_comment_links_point_at_the_post(
    fake: FakeTelegram, tmp_path: Path, channel: ChatInfo, base: str
) -> None:
    fake.dialogs.append(PRIVATE)
    fake.messages[channel.chat_id] = [post(link=base)]
    fake.discussions[channel.chat_id] = TALK.chat_id
    fake.comments[(channel.chat_id, POST)] = [comment(12), comment(11)]
    error, text = await replies(server_of(fake, tmp_path), chat=channel.chat_id)
    assert not error, text
    lines = text.split("\n")
    assert f"{base}?comment=12" in lines and f"{base}?comment=11" in lines
    for secret in ("News Test Chat", "news_test_chat", "700"):
        assert secret not in text


# --- 2.4 order, limits, paging ----------------------------------------------


async def test_ac_8_paging_45_comments(fake: FakeTelegram, tmp_path: Path) -> None:
    fake.comments[(NEWS.chat_id, POST)] = [comment(n) for n in range(145, 100, -1)]
    server = server_of(fake, tmp_path)
    error, first = await replies(server)
    assert not error
    assert ids(first) == [POST, *range(145, 125, -1)]
    assert first.split("\n")[-1] == more_line(126)
    _, second = await replies(server, before_message=126)
    assert ids(second) == [POST, *range(125, 105, -1)]
    _, third = await replies(server, before_message=106)
    assert ids(third) == [POST, 105, 104, 103, 102, 101]
    assert "More comments" not in third
    seen = [n for page in (first, second, third) for n in ids(page)[1:]]
    assert sorted(seen) == list(range(101, 146))


async def test_ac_9_the_answer_limit(fake: FakeTelegram, tmp_path: Path) -> None:
    fake.comments[(NEWS.chat_id, POST)] = [comment(n, text="y" * 2500) for n in range(140, 100, -1)]
    error, text = await replies(server_of(fake, tmp_path), limit=100)
    assert not error
    assert len(text) <= 40_000
    lines = text.split("\n")
    shown = ids(text)[1:]
    assert 0 < len(shown) < 40
    assert lines[-2:] == [SHORTENED, more_line(shown[-1])]
    assert len([line for line in lines if line.startswith("https://") and "?comment=" in line]) == (
        len(shown)
    )


@pytest.mark.parametrize("limit", [0, 101])
async def test_ac_10_the_limit_is_checked_first(
    fake: FakeTelegram, tmp_path: Path, limit: int
) -> None:
    assert await replies(server_of(fake, tmp_path), limit=limit) == (True, ASK)
    assert fake.calls == []


@pytest.mark.parametrize("bad", [0, -3, 2_147_483_648])
async def test_a_paging_number_out_of_range(fake: FakeTelegram, tmp_path: Path, bad: int) -> None:
    answer = await replies(server_of(fake, tmp_path), before_message=bad)
    assert answer == (True, errors.NOT_A_REPLY)
    assert "comments_page" not in names_of(fake)


# --- 2.5 excluded and closed -------------------------------------------------


async def test_ac_11_an_excluded_channel(fake: FakeTelegram, tmp_path: Path) -> None:
    server = server_of(fake, tmp_path, excluded=f"{NEWS.chat_id}\n")
    assert await replies(server) == (True, CHAT_EXCLUDED)
    assert reader_calls(fake) == []


async def test_ac_11_a_closed_channel(fake: FakeTelegram, tmp_path: Path) -> None:
    fake.dialogs.remove(NEWS)
    server = server_of(fake, tmp_path, opened="mode: review\n")
    await call(server, "read_messages", chat=GROUP.chat_id)
    fake.add_chat(NEWS)
    fake.calls.clear()
    assert await replies(server) == (True, CHAT_NOT_OPEN)
    assert reader_calls(fake) == []


def assert_hidden(fake: FakeTelegram, answer: tuple[bool, str]) -> None:
    assert answer == (True, HIDDEN)
    assert reader_calls(fake) == ["messages_up_to"]


async def test_ac_12_a_group_excluded_by_number(fake: FakeTelegram, tmp_path: Path) -> None:
    server = server_of(fake, tmp_path, excluded=f"{TALK.chat_id}\n")
    answer = await replies(server)
    assert_hidden(fake, answer)
    for secret in ("News Test Chat", "news_test_chat", "700", "12", "t.me"):
        assert secret not in answer[1]


@pytest.mark.parametrize("how", ["topic", "folder", "all groups"])
async def test_ac_13_other_exclusions(fake: FakeTelegram, tmp_path: Path, how: str) -> None:
    assert_hidden(fake, await replies(hide_group(fake, tmp_path, how)))


async def test_ac_13_a_closed_group(fake: FakeTelegram, tmp_path: Path) -> None:
    fake.dialogs.remove(TALK)
    server = server_of(fake, tmp_path, opened="mode: review\n")
    await call(server, "read_messages", chat=GROUP.chat_id)
    fake.add_chat(TALK)
    fake.calls.clear()
    assert_hidden(fake, await replies(server))


async def test_an_opened_group_in_review_mode_reads(fake: FakeTelegram, tmp_path: Path) -> None:
    fake.dialogs.remove(TALK)
    server = server_of(fake, tmp_path, opened="mode: review\n")
    await call(server, "read_messages", chat=GROUP.chat_id)
    fake.add_chat(TALK)
    lists(tmp_path, opened=f"mode: review\n{TALK.chat_id}\n")
    error, text = await replies(server)
    assert not error, text
    assert ids(text) == [POST, 12, 11, 10]


@pytest.mark.parametrize("excluded", ["not a number\n", None], ids=["broken list", "missing list"])
async def test_ac_14_a_list_problem_sends_nothing(
    fake: FakeTelegram, tmp_path: Path, excluded: str | None
) -> None:
    path = lists(tmp_path, excluded=excluded or "")
    if excluded is None:
        path.unlink()
    error, text = await replies(serve(fake, path))
    assert error
    assert "list" in text
    assert fake.calls == []


# --- 2.6 a group not joined --------------------------------------------------


async def test_ac_15_a_group_not_joined_is_read(fake: FakeTelegram, tmp_path: Path) -> None:
    fake.dialogs.remove(TALK)
    error, text = await replies(server_of(fake, tmp_path))
    assert not error, text
    assert ids(text) == [POST, 12, 11, 10]
    assert fake.write_requests == []
    assert reader_calls(fake) == ["messages_up_to", "comments_page"]


async def test_ac_16_telegram_refuses(fake: FakeTelegram, tmp_path: Path) -> None:
    fake.errors["comments_page"] = errors.CommentsRefused("CommentsRefused")
    assert await replies(server_of(fake, tmp_path)) == (True, REFUSED)


# --- 2.7 posts without comments, deleted ------------------------------------


@pytest.mark.parametrize(
    ("make", "want"),
    [
        (lambda: post(comments=None), NO_SECTION),
        (lambda: post(comments=0), NONE_YET),
        (lambda: None, NO_NUMBER),
    ],
    ids=["no section", "zero", "no post"],
)
async def test_ac_17_no_comments_request(
    fake: FakeTelegram, tmp_path: Path, make: object, want: str
) -> None:
    made = make()  # type: ignore[operator]
    fake.messages[NEWS.chat_id] = [] if made is None else [made]
    error, text = await replies(server_of(fake, tmp_path))
    assert text == want
    assert error is (want == NO_NUMBER)
    assert reader_calls(fake) == ["messages_up_to"]


async def test_ac_17_telegram_gives_no_thread(fake: FakeTelegram, tmp_path: Path) -> None:
    fake.errors["comments_page"] = errors.NoCommentSection("NoCommentSection")
    assert await replies(server_of(fake, tmp_path)) == (False, NO_SECTION)


async def test_a_hidden_group_with_no_comments_is_still_refused(
    fake: FakeTelegram, tmp_path: Path
) -> None:
    fake.messages[NEWS.chat_id] = [post(comments=0)]
    assert_hidden(fake, await replies(server_of(fake, tmp_path, excluded=f"{TALK.chat_id}\n")))


async def test_all_comments_deleted(fake: FakeTelegram, tmp_path: Path) -> None:
    fake.comments[(NEWS.chat_id, POST)] = []
    assert await replies(server_of(fake, tmp_path)) == (False, NONE_YET)


async def test_ac_18_a_group_message_keeps_its_replies(fake: FakeTelegram, tmp_path: Path) -> None:
    fake.messages[GROUP.chat_id] = [comment(9, reply_to=8), comment(8, reply_to=None)]
    error, text = await replies(server_of(fake, tmp_path), chat=GROUP.chat_id, message=8)
    assert not error
    assert text.split("\n")[2] == "Replies to message 8"
    assert ids(text) == [8, 9]
    assert "comments_page" not in names_of(fake)


async def test_ac_19_one_post_request_and_one_comments_request(
    fake: FakeTelegram, tmp_path: Path
) -> None:
    error, _ = await replies(server_of(fake, tmp_path))
    assert not error
    assert reader_calls(fake) == ["messages_up_to", "comments_page"]
    assert fake.write_requests == []
    [args] = [a for n, a in fake.calls if n == "comments_page"]
    assert args == (NEWS.chat_id, POST, TALK.chat_id, None, 20)


# --- short and empty pages ----------------------------------------------------


async def test_an_empty_page_with_more_gives_the_paging_number(
    fake: FakeTelegram, tmp_path: Path
) -> None:
    """Every message of the page was dropped (empty or of another chat): not "No comments
    yet.", and the next part can be asked."""
    fake.comment_pages[(NEWS.chat_id, POST, None)] = CommentsPage((), True, 40)
    error, text = await replies(server_of(fake, tmp_path))
    assert not error, text
    assert NONE_YET not in text
    assert ids(text) == [POST]
    assert text.split("\n")[-1] == more_line(40)
    fake.comment_pages[(NEWS.chat_id, POST, 40)] = CommentsPage((comment(30),), False)
    _, second = await replies(server_of(fake, tmp_path), before_message=40)
    assert ids(second) == [POST, 30]


async def test_a_short_page_with_more(fake: FakeTelegram, tmp_path: Path) -> None:
    fake.comment_pages[(NEWS.chat_id, POST, None)] = CommentsPage(
        (comment(45), comment(44)), True, 43
    )
    _, text = await replies(server_of(fake, tmp_path))
    assert ids(text) == [POST, 45, 44]
    assert text.split("\n")[-1] == more_line(43)


async def test_no_older_comments(fake: FakeTelegram, tmp_path: Path) -> None:
    answer = await replies(server_of(fake, tmp_path), before_message=10)
    assert answer == (False, NO_OLDER)


# --- a rich comment -------------------------------------------------------------


@pytest.mark.parametrize("part", [True, False], ids=["partial", "cut"])
async def test_a_partial_or_cut_rich_comment_does_not_point_at_read_around(
    fake: FakeTelegram, tmp_path: Path, part: bool
) -> None:
    text = "words " * 10 if part else "y" * 2500
    fake.comments[(NEWS.chat_id, POST)] = [
        comment(12, text=text, plain=text, rich=True, rich_part=part, rich_incomplete=part)
    ]
    error, answer = await replies(server_of(fake, tmp_path))
    assert not error, answer
    assert "read_around" not in answer
    assert answer.split("\n").count(errors.RICH_PART_NOT_SHOWN) == 1


# --- the chat list is not read again for every unknown group ------------------


async def cached_server(fake: FakeTelegram, tmp_path: Path, mode: str, excluded: str = "") -> Any:
    """A server whose chat list stays cached: one read fills it, then the calls are cleared."""

    async def no_sleep(_: float) -> None:
        return None

    path = lists(tmp_path, opened=f"mode: {mode}\n", excluded=excluded)
    server = build_server(lambda _creds: fake, no_sleep, path, lambda: 0.0)
    await call(server, "read_messages", chat=NEWS.chat_id)
    fake.calls.clear()
    return server


def passes(fake: FakeTelegram) -> int:
    return names_of(fake).count("list_dialogs")


MODES = ["review", "open"]


@pytest.mark.parametrize("mode", MODES)
async def test_a_known_group_needs_no_chat_list(
    fake: FakeTelegram, tmp_path: Path, mode: str
) -> None:
    server = await cached_server(fake, tmp_path, mode)
    error, text = await replies(server)
    assert not error, text
    assert passes(fake) == 0
    assert reader_calls(fake) == ["messages_up_to", "comments_page"]


@pytest.mark.parametrize("mode", MODES)
async def test_a_group_not_joined_needs_no_chat_list(
    fake: FakeTelegram, tmp_path: Path, mode: str
) -> None:
    fake.dialogs.remove(TALK)
    server = await cached_server(fake, tmp_path, mode)
    for _ in range(2):
        error, text = await replies(server)
        assert not error, text
        assert ids(text) == [POST, 12, 11, 10]
    assert passes(fake) == 0


@pytest.mark.parametrize("mode", MODES)
async def test_a_group_with_no_entity_reads_the_list_once(
    fake: FakeTelegram, tmp_path: Path, mode: str
) -> None:
    """No group entity: the list is read once (review mode; open mode has no gate to ask)."""
    fake.dialogs.remove(TALK)
    fake.group_member[TALK.chat_id] = None
    server = await cached_server(fake, tmp_path, mode)
    error, text = await replies(server)
    assert not error, text
    assert ids(text) == [POST, 12, 11, 10]
    assert passes(fake) == (1 if mode == "review" else 0)


@pytest.mark.parametrize("mode", MODES)
async def test_a_member_of_an_unlisted_group_needs_no_chat_list(
    fake: FakeTelegram, tmp_path: Path, mode: str
) -> None:
    """A member is checked as one of the owner's chats, without reading the list."""
    fake.dialogs.remove(TALK)
    fake.group_member[TALK.chat_id] = True
    server = await cached_server(fake, tmp_path, mode)
    answer = await replies(server)
    if mode == "review":
        assert answer == (True, HIDDEN)
    else:
        assert not answer[0], answer[1]
        assert ids(answer[1]) == [POST, 12, 11, 10]
    assert passes(fake) == 0


@pytest.mark.parametrize("how", ["opened", "record"])
async def test_a_member_of_an_open_unlisted_group_reads(
    fake: FakeTelegram, tmp_path: Path, how: str
) -> None:
    """On the opened list, or in the record of the review day: still readable."""
    if how == "record":
        first = await cached_server(fake, tmp_path, "review")  # writes the record with TALK
        assert first is not None
    fake.dialogs.remove(TALK)
    fake.group_member[TALK.chat_id] = True
    opened = f"mode: review\n{TALK.chat_id}\n" if how == "opened" else "mode: review\n"

    async def no_sleep(_: float) -> None:
        return None

    server = build_server(
        lambda _creds: fake, no_sleep, lists(tmp_path, opened=opened), lambda: 0.0
    )
    await call(server, "read_messages", chat=NEWS.chat_id)
    fake.calls.clear()
    error, text = await replies(server)
    assert not error, text
    assert ids(text) == [POST, 12, 11, 10]
    assert "comments: 12" in text
    assert passes(fake) == 0


@pytest.mark.parametrize("member", [True, None], ids=["member", "no entity"])
async def test_a_group_joined_a_moment_ago_is_refused_in_review_mode(
    fake: FakeTelegram, tmp_path: Path, caplog: pytest.LogCaptureFixture, member: bool | None
) -> None:
    fake.dialogs.remove(TALK)
    fake.group_member[TALK.chat_id] = member
    server = await cached_server(fake, tmp_path, "review")
    fake.add_chat(TALK)  # joined after the review day, after the list was cached
    with caplog.at_level("DEBUG"):
        assert await replies(server) == (True, HIDDEN)
    assert passes(fake) == (0 if member else 1)
    wanted = ("messages_up_to", "comments_page", "list_dialogs")
    order = [n for n in names_of(fake) if n in wanted]
    assert order == list(wanted if member is None else wanted[:2])
    for secret in ("News Test Chat", "news_test_chat", "comment text"):
        assert secret not in caplog.text


@pytest.mark.parametrize("mode", MODES)
async def test_a_post_with_no_comments_needs_no_chat_list(
    fake: FakeTelegram, tmp_path: Path, mode: str
) -> None:
    fake.dialogs.remove(TALK)
    fake.messages[NEWS.chat_id] = [post(comments=0)]
    server = await cached_server(fake, tmp_path, mode)
    assert await replies(server) == (False, NONE_YET)
    assert passes(fake) == 0
    assert reader_calls(fake) == ["messages_up_to"]


@pytest.mark.parametrize("mode", MODES)
async def test_an_excluded_folder_of_all_groups_refuses_before_the_request(
    fake: FakeTelegram, tmp_path: Path, mode: str
) -> None:
    fake.dialogs.remove(TALK)
    fake.dialogs.remove(GROUP)
    fake.folders = [FolderRule("Work", groups=True)]
    server = await cached_server(fake, tmp_path, mode, excluded="folder: Work\n")
    assert await replies(server) == (True, HIDDEN)
    assert passes(fake) == 0
    assert reader_calls(fake) == ["messages_up_to"]
