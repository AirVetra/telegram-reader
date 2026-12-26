"""Drafts in `list_chats` and what may never show (spec 060, AC-6, AC-12, AC-13, AC-15)."""

import datetime
import logging
from dataclasses import replace
from pathlib import Path

import pytest
from fakes import FakeTelegram, FakeTopic
from list_chats_world import NOW, call, chat, lists, numbers, scene

from tg_reader import access, chat_list, service
from tg_reader.access import FolderRule
from tg_reader.telegram.models import (
    UNKNOWN_TOPIC,
    ChatInfo,
    ChatKind,
    DraftInfo,
    Link,
    NotifyDefaults,
)
from tg_reader.waits import FloodWaiter

WORDS = "zqsecret plan"
DRAFTED = NOW - datetime.timedelta(hours=1)


def draft(text: str = WORDS, topic: int | None = None, **kw: object) -> DraftInfo:
    values: dict[str, object] = {"links": (), "reply_to": None, "media": False}
    values.update(kw)
    return DraftInfo(text, DRAFTED, topic_id=topic, **values)  # type: ignore[arg-type]


def drafted(number: int, **kw: object) -> ChatInfo:
    text = str(kw.pop("text", WORDS))
    return replace(chat(number, minutes=number, **kw), draft=draft(text))  # type: ignore[arg-type]


def hidden_world(tmp_path: Path) -> tuple[FakeTelegram, Path]:
    """Chat 1 is open; 2 is excluded by number; 3 by its folder."""
    fake = scene(drafted(1), drafted(2), drafted(3))
    fake.folders = [FolderRule("Private Test", included_ids=frozenset({3}))]
    return fake, lists(tmp_path, excluded="2\nfolder: Private Test\n")


FILTERS = [
    {},
    {"only_drafts": True},
    {"draft_text": True},
    {"archived": False, "muted": False, "chat_type": "people", "only_drafts": True},
    {"limit": 1, "draft_text": True},
    {"next_part": "9999999999.0.9999999999", "draft_text": True},
]


@pytest.mark.parametrize("args", FILTERS)
async def test_excluded_closed_and_folder_chats_are_in_no_line_or_number(
    tmp_path: Path, args: dict[str, object]
) -> None:
    fake, path = hidden_world(tmp_path)
    text = await call(fake, path, **args)
    assert numbers(text) == [1]
    assert "more" not in text and "Chat 2" not in text and "Chat 3" not in text
    assert text.count("zqsecret") == (1 if args.get("draft_text") else 0)


async def test_fails_without_the_access_filter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, path = hidden_world(tmp_path)
    monkeypatch.setattr(access.Access, "filter", lambda _self, chats: list(chats))
    text = await call(fake, path)
    assert sorted(numbers(text)) == [1, 2, 3]  # so the test above guards the filter


async def test_closed_chat_in_review_mode(tmp_path: Path) -> None:
    fake = scene(drafted(1), drafted(2))
    path = lists(tmp_path, opened="mode: review\n1\n")
    await call(fake, path)  # makes the record of the account
    fake.dialogs.append(drafted(4))
    text = await call(fake, path, draft_text=True)
    assert 4 not in numbers(text)


async def test_hidden_link_in_a_draft(tmp_path: Path) -> None:
    links = (
        Link("https://example.com/page", "our page", hidden=True),
        Link("https://t.me/c/1000000002/5", "that chat", hidden=True),
    )
    fake = scene(
        replace(chat(1), draft=draft("our page and that chat", links=links)),
        chat(-1001000000002, ChatKind.SUPERGROUP, "Hidden Group Test"),
    )
    text = await call(fake, lists(tmp_path, excluded="-1001000000002\n"), draft_text=True)
    assert "https://example.com/page" in text
    assert "t.me/c/1000000002" not in text
    assert "hidden chat" in text


FORUM = -1001000000007


def forum(topic: int | None) -> ChatInfo:
    return replace(chat(FORUM, ChatKind.SUPERGROUP, forum=True), draft=draft(topic=topic))


def forum_scene(*chats: ChatInfo) -> FakeTelegram:
    fake = scene(*chats)
    fake.topics[FORUM] = {n: FakeTopic(f"Topic {n} Test") for n in (1, 7, 9)}
    return fake


@pytest.mark.parametrize(
    ("excluded", "topic", "shown"),
    [
        ("7", 7, False),
        ("7", UNKNOWN_TOPIC, False),
        ("7", 9, True),
        ("7", None, True),
        ("1", None, False),
        ("", UNKNOWN_TOPIC, True),
    ],
)
async def test_excluded_topic_drafts(
    tmp_path: Path, excluded: str, topic: int | None, shown: bool
) -> None:
    fake = forum_scene(forum(topic))
    line = f"topic: {FORUM} {excluded}\n" if excluded else ""
    path = lists(tmp_path, excluded=line)
    text = await call(fake, path, draft_text=True)
    assert ("zqsecret" in text) is shown
    assert (text.split("\n")[1].split("  ").count("draft") == 1) is shown
    only = await call(fake, path, only_drafts=True)
    assert (numbers(only) == [FORUM]) is shown


async def test_kept_list_has_no_hidden_draft(tmp_path: Path) -> None:
    fake = forum_scene(drafted(1), drafted(2), forum(7))
    path = lists(tmp_path, excluded=f"2\ntopic: {FORUM} 7\n")
    cache = service.ChatListCache(lambda: 0.0)

    async def no_sleep(_: float) -> None:
        return None

    await chat_list.list_chats(20, lambda _c: fake, FloodWaiter(no_sleep), path, cache)
    kept = cache.get(service.load_signed_in().session or "")
    assert kept is not None
    assert {c.chat_id: c.draft is not None for c in kept.chats} == {1: True, 2: False, FORUM: False}


async def test_repr_and_logs_hold_no_draft_text(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    fake = scene(drafted(1))
    with caplog.at_level(logging.DEBUG):
        await call(fake, lists(tmp_path), draft_text=True)
        shown = drafted(1)
        result = chat_list.ListResult(
            (shown,), 0, NotifyDefaults(False, False, False), frozenset(), False, 0, None
        )
        logging.getLogger("tg_reader").warning("%r %r", shown, result)
    assert "zqsecret" not in caplog.text


async def test_no_file_holds_draft_text(tmp_path: Path) -> None:
    fake = scene(drafted(1))
    await call(fake, lists(tmp_path), draft_text=True)
    for path in tmp_path.rglob("*"):  # noqa: ASYNC240
        assert not path.is_file() or b"zqsecret" not in path.read_bytes(), path
