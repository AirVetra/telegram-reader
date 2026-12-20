"""Spec 015, tech spec 2.6 and R3: the 60-second chat-list cache does not let a chat joined a
moment ago through in review mode. Each of the four spots that may reach a chat outside the
cached pass makes one fresh dialog pass, at most once per call; mode A makes none.

The server clock stands still here, so the cache always applies after the first call.
Synthetic chats only; the lists and the record live in `tmp_path`.
"""

from dataclasses import replace
from pathlib import Path

from default_access_world import (
    ANNA,
    BORIS,
    CHAT_NOT_OPEN,
    CLIENT_X,
    TEST_CHANNEL,
    WHEN,
    call,
    lists,
    message,
    read,
    reads_ok,
    world,
)
from fakes import FakeTelegram
from mcp.server.mcpserver import MCPServer

from tg_reader import errors
from tg_reader.server import build_server
from tg_reader.telegram.models import (
    ChatInfo,
    ChatKind,
    MessageInfo,
    PostHit,
    PostsCursor,
    PostsPage,
)

REVIEW = "mode: review\n"
PERSON_NOT_OPEN = "This person is not open yet. The owner has not opened their chat."
# A public channel the owner joins after the review day, inside the 60-second window.
NEW_Y = ChatInfo(-1003, ChatKind.CHANNEL, "New Client Y", "new_client_y", False)


def serve_still(fake: FakeTelegram, path: Path) -> MCPServer:
    """The real server over `fake` with a clock that never moves: the cache stays fresh."""

    async def no_sleep(_: float) -> None:
        return None

    return build_server(lambda _creds: fake, no_sleep, path, lambda: 0.0)


def passes(fake: FakeTelegram) -> int:
    return [name for name, _ in fake.calls].count("list_dialogs")


async def cached(tmp_path: Path, opened: str | None = REVIEW) -> tuple[FakeTelegram, MCPServer]:
    """The first call seeds the record (review mode) and fills the cache; then the owner joins
    "New Client Y" and Boris starts a chat with the owner."""
    fake = world(ANNA, CLIENT_X)
    fake.messages[NEW_Y.chat_id] = [message(NEW_Y)]
    server = serve_still(fake, lists(tmp_path, opened=opened))
    assert reads_ok(await read(server, ANNA), ANNA)
    assert passes(fake) == 1
    fake.add_chat(NEW_Y)
    fake.add_chat(BORIS)
    fake.public["new_client_y"] = replace(NEW_Y, joined=False)
    fake.senders["boris_test"] = BORIS
    return fake, server


def posts(*hits: tuple[ChatInfo, int]) -> PostsPage:
    return PostsPage(
        tuple(
            PostHit(
                replace(chat, joined=False),
                WHEN,
                MessageInfo(n, WHEN, "Anna Test", None, f"#golden post {n}"),
            )
            for chat, n in hits
        ),
        PostsCursor(1, None, 1),
        True,
    )


async def test_cache_window_resolve_public(tmp_path: Path) -> None:
    fake, server = await cached(tmp_path)
    assert await read(server, "@new_client_y") == (True, CHAT_NOT_OPEN)
    assert passes(fake) == 2


async def test_cache_window_find_chats(tmp_path: Path) -> None:
    """Also row t: the public part of `find_chats` goes through the gate."""
    fake, server = await cached(tmp_path)
    assert await call(server, "find_chats", text="@new_client_y") == (
        False,
        errors.no_chat_matches("@new_client_y"),
    )
    assert passes(fake) == 2


async def test_cache_window_resolve_sender(tmp_path: Path) -> None:
    fake, server = await cached(tmp_path)
    answer = await call(server, "search_chat", chat=ANNA.chat_id, sender="@boris_test")
    assert answer == (True, PERSON_NOT_OPEN)
    assert passes(fake) == 2
    assert "search_messages" not in [name for name, _ in fake.calls]


async def test_cache_window_public_hits(tmp_path: Path) -> None:
    """Several hits outside the cached pass: one fresh pass; the new channel's hit is dropped
    and "@test_channel" (outside the account) stays open."""
    fake, server = await cached(tmp_path)
    fake.posts_pages[None] = posts((NEW_Y, 3), (TEST_CHANNEL, 2), (TEST_CHANNEL, 1))
    is_error, text = await call(server, "search_public_posts", hashtag="#golden", limit=2)
    assert not is_error
    assert "#golden post 2" in text and "#golden post 1" in text
    assert "post 3" not in text and "New Client Y" not in text
    assert passes(fake) == 2


async def test_at_most_one_fresh_pass_per_call(tmp_path: Path) -> None:
    """Two spots in one call ask Telegram: the chat "@test_channel" and the sender "@boris_test"
    (both outside the account, so both stay open). One fresh pass serves both."""
    fake = world(ANNA)
    server = serve_still(fake, lists(tmp_path, opened=REVIEW))
    assert reads_ok(await read(server, ANNA), ANNA)  # seeds, fills the cache
    fake.senders["boris_test"] = BORIS  # a person the owner has no chat with
    answer = await call(server, "search_chat", chat="@test_channel", sender="@boris_test")
    assert not answer[0]
    assert passes(fake) == 2


async def test_channel_outside_account_open_after_refresh(tmp_path: Path) -> None:
    fake, server = await cached(tmp_path)
    assert reads_ok(await read(server, "@test_channel"), TEST_CHANNEL)
    assert passes(fake) == 2  # the fresh pass ran and still lacks the channel


async def test_fresh_call_makes_no_second_pass(tmp_path: Path) -> None:
    """A call that made its own dialog pass (no cache entry yet) needs no refresh."""
    fake = world(ANNA)
    server = serve_still(fake, lists(tmp_path, opened=REVIEW))
    assert reads_ok(await read(server, "@test_channel"), TEST_CHANNEL)
    assert passes(fake) == 1


async def test_mode_a_makes_no_second_pass(tmp_path: Path) -> None:
    """Mode A: the four spots behave as before (the cached pass decides) and add no pass."""
    fake, server = await cached(tmp_path, opened=None)
    assert reads_ok(await read(server, "@new_client_y"), NEW_Y)
    is_error, text = await call(server, "find_chats", text="@new_client_y")
    assert not is_error and "New Client Y" in text
    answer = await call(server, "search_chat", chat=ANNA.chat_id, sender="@boris_test")
    assert not answer[0]
    fake.posts_pages[None] = posts((NEW_Y, 3), (TEST_CHANNEL, 2))
    is_error, text = await call(server, "search_public_posts", hashtag="#golden", limit=2)
    assert not is_error and "#golden post 3" in text and "#golden post 2" in text
    assert passes(fake) == 1
