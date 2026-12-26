"""Unsent drafts of forum topics in `list_topics` (spec 060, AC-1, AC-14)."""

import datetime
from pathlib import Path

from fakes import FakeTelegram, FakeTopic
from list_chats_world import NOW, call, chat, lists, scene
from telethon.tl import types
from test_reader_topics_contract import FORUM as REAL_FORUM
from test_reader_topics_contract import StubClient, _reader, _top, _topic_at, _topics_answer

from tg_reader.telegram.models import ChatKind, DraftInfo

FORUM = -1001000000007
DRAFT = DraftInfo("zqsecret plan", NOW - datetime.timedelta(hours=1), (), None, 9, False)


def world(tmp_path: Path, excluded: str = "") -> tuple[FakeTelegram, Path]:
    fake = scene(chat(FORUM, ChatKind.SUPERGROUP, forum=True))
    fake.topics[FORUM] = {
        1: FakeTopic("General"),
        7: FakeTopic("Medical Test", draft=DRAFT),
        9: FakeTopic("Trips Test", draft=DRAFT),
    }
    return fake, lists(tmp_path, excluded=excluded)


async def topics(fake: FakeTelegram, path: Path, **args: object) -> str:
    return await call(fake, path, "list_topics", chat=FORUM, **args)


async def test_topic_with_draft_is_marked(tmp_path: Path) -> None:
    text = await topics(*world(tmp_path))
    marked = [line.split("  ")[0] for line in text.split("\n") if line.endswith("  draft")]
    assert marked == ["7", "9"]
    assert "zqsecret" not in text


async def test_draft_text_only_on_request(tmp_path: Path) -> None:
    lines = (await topics(*world(tmp_path), draft_text=True)).split("\n")
    at = next(n for n, line in enumerate(lines) if line.startswith("9  "))
    assert lines[at + 1].startswith("  Draft of ")
    assert lines[at + 2] == "  zqsecret plan"


async def test_excluded_topic_draft_is_never_listed(tmp_path: Path) -> None:
    fake, path = world(tmp_path, excluded=f"topic: {FORUM} 7\n")
    text = await topics(fake, path, draft_text=True)
    assert "Medical Test" not in text
    assert text.count("zqsecret") == 1


async def test_lines_without_draft_are_unchanged(tmp_path: Path) -> None:
    fake, path = world(tmp_path)
    fake.topics[FORUM] = {1: FakeTopic("General")}
    assert (await topics(fake, path)).split("\n")[1] == "1  General  last (none)"
    assert await topics(fake, path) == await topics(fake, path, draft_text=True)


async def test_reader_fills_the_draft_of_a_topic() -> None:
    topic = _topic_at(2, 52)
    topic.draft = types.DraftMessage(
        message="Bring the tent",
        date=NOW,
        reply_to=types.InputReplyToMessage(reply_to_msg_id=2),
    )
    client = StubClient()
    client.topics_pages = [_topics_answer([topic, _topic_at(3, 53)], [_top(52, 10)], 2)]
    page = await _reader(client).forum_topics(REAL_FORUM.chat_id, cursor=None)
    first, second = page.topics
    assert first.draft is not None and second.draft is None
    # The header that only names the topic is no reply.
    assert (first.draft.text, first.draft.topic_id, first.draft.reply_to) == (
        "Bring the tent",
        2,
        None,
    )
