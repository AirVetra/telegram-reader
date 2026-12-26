"""The draft of a raw Telegram dialog (spec 060, AC-16). Telethon objects built offline."""

import datetime
import inspect
import re
from pathlib import Path
from typing import Any

import pytest
from telethon.tl import types

from tg_reader.telegram.models import UNKNOWN_TOPIC, DraftInfo
from tg_reader.telegram.reader import _draft_info

WHEN = datetime.datetime(2026, 6, 10, 8, 40, tzinfo=datetime.UTC)
SRC = Path(__file__).parents[1] / "src"


def draft(message: str = "Hi Anna", **kw: Any) -> types.DraftMessage:
    return types.DraftMessage(message=message, date=WHEN, **kw)


def test_draft_info_from_raw_dialog() -> None:
    link = types.MessageEntityTextUrl(offset=0, length=2, url="https://example.com/x")
    info = _draft_info(
        draft(entities=[link], reply_to=types.InputReplyToMessage(reply_to_msg_id=7, top_msg_id=3))
    )
    assert info is not None
    assert (info.text, info.date, info.reply_to, info.topic_id, info.media) == (
        "Hi Anna",
        WHEN,
        7,
        3,
        False,
    )
    assert [(link.address, link.hidden) for link in info.links] == [("https://example.com/x", True)]


@pytest.mark.parametrize(
    "raw",
    [
        None,
        types.DraftMessageEmpty(date=WHEN),
        draft(""),
        draft("  \n "),
        draft("", reply_to=types.InputReplyToMessage(reply_to_msg_id=7)),
    ],
)
def test_empty_and_reply_only_drafts_are_none(raw: object) -> None:
    assert _draft_info(raw) is None


def test_an_attachment_without_text_is_a_draft() -> None:
    info = _draft_info(draft("", media=types.InputMediaDice(emoticon="x")))
    assert info is not None and info.media


@pytest.mark.parametrize(
    ("header", "topic", "reply"),
    [
        (None, None, None),
        (types.InputReplyToMessage(reply_to_msg_id=7, top_msg_id=3), 3, 7),
        (types.InputReplyToMessage(reply_to_msg_id=7), UNKNOWN_TOPIC, 7),
        (types.InputReplyToStory(peer=types.InputPeerSelf(), story_id=1), UNKNOWN_TOPIC, None),
    ],
)
def test_topic_number_or_unknown_topic(header: Any, topic: int | None, reply: int | None) -> None:
    info = _draft_info(draft(reply_to=header))
    assert info is not None and (info.topic_id, info.reply_to) == (topic, reply)


def test_a_reply_to_another_chat_shows_no_number() -> None:
    header = types.InputReplyToMessage(reply_to_msg_id=7, reply_to_peer_id=types.InputPeerSelf())
    info = _draft_info(draft(reply_to=header))
    assert info is not None and info.reply_to is None


def test_installed_telethon_has_the_draft_fields() -> None:
    fields = set(inspect.signature(types.DraftMessage.__init__).parameters)
    assert {"message", "date", "entities", "reply_to", "media"} <= fields
    header = set(inspect.signature(types.InputReplyToMessage.__init__).parameters)
    assert {"reply_to_msg_id", "top_msg_id", "reply_to_peer_id"} <= header
    for carrier in (types.Dialog, types.ForumTopic):
        assert "draft" in inspect.signature(carrier.__init__).parameters


def test_the_printed_form_of_a_draft_holds_no_text() -> None:
    info = DraftInfo("secret words", WHEN, (), None, None, False)
    assert "secret" not in repr(info)


def test_reader_never_reads_the_wrapper_draft() -> None:
    """Telethon's `dialog.draft` can write (`set_message`, `send`, `delete`)."""
    for path in SRC.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert re.search(r"set_message|SaveDraft|\.draft\.|\bdialog\.draft\b", text) is None, path
