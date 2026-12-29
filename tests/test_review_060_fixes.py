"""More cases of spec 060. Simulated Telegram, made-up names."""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from list_chats_world import NOW, call, chat, lists, no_sleep, scene
from telethon.tl import types
from test_list_chats_privacy import FORUM, drafted, forum, forum_scene
from test_reader_tags import _msg, _search, _star
from test_reader_topic_search_contract import StubClient as TopicStub
from test_reader_topic_search_contract import _msg as topic_msg
from test_reader_topic_search_contract import _read

from tg_reader import chat_list, instructions, service
from tg_reader.telegram.models import ChatKind, Paging
from tg_reader.telegram.reader import TelethonReader, _draft_info
from tg_reader.waits import FloodWaiter

# --- 1: the count ends a search only after a short page --------------------------------------


@pytest.mark.parametrize("count", [100, 7])
def test_a_full_page_goes_on_whatever_the_count(count: int) -> None:
    assert Paging().step(502, 100, count) == 502


def test_a_short_page_with_the_count_reached_ends() -> None:
    paging = Paging()
    assert paging.step(502, 100, 100) == 502
    assert paging.step(403, 99, 100) is None


class _Counted:
    """A full page with a count that is too low, then nothing."""

    _self_id = 1

    def __init__(self) -> None:
        self.pages = [[_msg(500 - i, 1 + i, _star()) for i in range(100)], []]
        self.requests: list[Any] = []

    def __getattr__(self, name: str) -> Any:
        return MagicMock()

    async def __call__(self, request: Any) -> object:
        self.requests.append(request)
        return types.messages.MessagesSlice(
            count=100, messages=self.pages.pop(0), topics=[], chats=[], users=[]
        )


async def test_tag_search_goes_on_after_a_full_page() -> None:
    client = _Counted()
    page = await _search(client, limit=200)
    assert [r.offset_id for r in client.requests] == [0, 401]
    assert (len(page.messages), page.more) == (100, False)


# --- 2: a topic read in which every message is dropped ---------------------------------------


async def test_topic_read_with_all_dropped_says_where_to_go_on() -> None:
    client = TopicStub()
    client.answers = [[topic_msg(200 - i, 3) for i in range(6)]]
    page = await _read(client, 2)
    assert (page.messages, page.more, page.scanned_to) == ((), True, 195)


# --- 3: the reader takes the draft from the raw dialog ----------------------------------------


async def test_list_dialogs_reads_the_draft_of_the_raw_dialog() -> None:
    user = types.User(id=42, first_name="Anna", access_hash=1)
    draft = types.DraftMessage(message="Hi Anna", date=NOW)
    dialog = SimpleNamespace(
        entity=user,
        id=42,
        name="Anna Test",
        date=NOW,
        message=None,
        dialog=types.Dialog(
            peer=types.PeerUser(42),
            top_message=0,
            read_inbox_max_id=0,
            read_outbox_max_id=0,
            unread_count=0,
            unread_mentions_count=0,
            unread_reactions_count=0,
            unread_poll_votes_count=0,
            notify_settings=types.PeerNotifySettings(),
            draft=draft,
        ),
    )

    class Client:
        def iter_dialogs(self, *, folder: int, ignore_migrated: bool) -> Any:
            async def items() -> Any:
                if folder == 0:
                    yield dialog

            return items()

    (found,) = await TelethonReader(Client()).list_dialogs()
    assert found.draft is not None and found.draft.text == "Hi Anna"


# --- 4: a review-mode refresh keeps no hidden draft either -----------------------------------


async def test_refreshed_list_has_no_hidden_draft(tmp_path: Path) -> None:
    fake = forum_scene(drafted(1), drafted(2), forum(7))
    path = lists(tmp_path, excluded=f"2\ntopic: {FORUM} 7\n", opened="mode: review\n")
    cache = service.ChatListCache(lambda: 0.0)
    waiter = FloodWaiter(no_sleep)
    await chat_list.list_chats(20, lambda _c: fake, waiter, path, cache)
    joined = chat(-1003, ChatKind.CHANNEL, "New Channel Test")
    fake.add_chat(joined)
    fake.public["new_channel_test"] = replace(joined, joined=False)

    await service.find_chats("@new_channel_test", lambda _c: fake, waiter, path, cache)

    assert [name for name, _ in fake.calls].count("list_dialogs") == 2
    kept = cache.get(service.load_signed_in().session or "")
    assert kept is not None
    drafts = {c.chat_id: c.draft is not None for c in kept.chats}
    assert drafts == {1: True, 2: False, FORUM: False, -1003: False}


# --- 5: the instructions say only what is true ------------------------------------------------


def test_instructions_about_a_cut_answer() -> None:
    assert (
        "A cut answer says so in its last lines, and how to go on if possible."  # spec 059: shorter
        in instructions.SERVER_INSTRUCTIONS
    )


# --- 7: a reply header that only names the topic ----------------------------------------------


def test_a_header_that_only_names_the_topic_is_no_reply() -> None:
    header = types.InputReplyToMessage(reply_to_msg_id=9, top_msg_id=9)
    info = _draft_info(types.DraftMessage(message="Hi", date=NOW, reply_to=header))
    assert info is not None and (info.topic_id, info.reply_to) == (9, None)


# --- 8: no time of a list that had no message -------------------------------------------------


async def test_moved_chats_without_a_first_time(tmp_path: Path) -> None:
    fake = scene(chat(1, minutes=None), chat(2, minutes=None))
    path = lists(tmp_path)
    first = await call(fake, path, limit=1)
    value = first.split('next_part "')[1].split('"')[0]
    fake.dialogs = [chat(1, minutes=None), chat(2, minutes=-1)]

    second = await call(fake, path, limit=1, next_part=value)

    assert "1 chat got new messages; ask without next_part to see them." in second
    assert "1970" not in second
