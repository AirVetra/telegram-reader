"""Spec 061, AC-11 to AC-14: edit time, views and forwards, from the Telegram object to the
line. Offline Telethon objects; synthetic names only.
"""

import dataclasses
import datetime
from typing import Any
from unittest.mock import MagicMock

import pytest
from telethon.tl import types

from tg_reader import formatting
from tg_reader.telegram.models import ChatInfo, ChatKind, Link, MessageInfo
from tg_reader.telegram.reader import _message_info

T0 = datetime.datetime(2026, 12, 20, 9, 0, tzinfo=datetime.UTC)
EDITED = datetime.datetime(2026, 12, 20, 9, 30, tzinfo=datetime.UTC)
CHANNEL = ChatInfo(-1001234567890, ChatKind.CHANNEL, "City News Test", "city_news_test", False)


def _raw(**fields: Any) -> Any:
    values: dict[str, Any] = {"id": 900, "peer_id": types.PeerChannel(1234567890)}
    values |= {"date": T0, "message": "The bridge opens on Monday."}
    return types.Message(**values | fields)


def _local(moment: datetime.datetime) -> str:
    return moment.astimezone().strftime("%Y-%m-%d %H:%M")


def _line(msg: MessageInfo) -> list[str]:
    body = formatting.message_body(msg)
    return [
        line for line in body.split("\n") if line.startswith(("views:", "forwards:", "edited:"))
    ]


def test_a_channel_post_has_the_line() -> None:
    raw = _raw(post=True, views=15234, forwards=311, edit_date=EDITED)
    info = _message_info(raw, CHANNEL)
    assert (info.views, info.forwards, info.edited) == (15234, 311, EDITED)
    assert _line(info) == [f"views: 15234, forwards: 311, edited: {_local(EDITED)}"]


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"views": 15234}, "views: 15234"),
        ({"forwards": 0}, "forwards: 0"),
        ({"views": 0, "forwards": 2}, "views: 0, forwards: 2"),
        ({"edit_date": EDITED}, "edited: {edited}"),
        ({"views": 5, "edit_date": EDITED}, "views: 5, edited: {edited}"),
    ],
)
def test_parts_that_are_missing_are_left_out(fields: dict[str, Any], expected: str) -> None:
    info = _message_info(_raw(post=True, **fields), CHANNEL)
    assert _line(info) == [expected.format(edited=_local(EDITED))]


def test_without_facts_there_is_no_line() -> None:
    info = _message_info(_raw(post=True), CHANNEL)
    assert (info.views, info.forwards, info.edited, _line(info)) == (None, None, None, [])


def test_a_hidden_edit_has_no_time() -> None:
    info = _message_info(_raw(post=True, edit_date=EDITED, edit_hide=True, views=3), CHANNEL)
    assert info.edited is None and _line(info) == ["views: 3"]


def test_a_group_message_has_no_counts_but_its_edit_time() -> None:
    raw = _raw(post=False, views=15, forwards=3, edit_date=EDITED)
    info = _message_info(raw, CHANNEL)
    assert (info.views, info.forwards) == (None, None)
    assert _line(info) == [f"edited: {_local(EDITED)}"]


def test_a_service_message_has_none_of_the_three() -> None:
    raw = types.MessageService(
        id=901,
        peer_id=types.PeerChannel(1234567890),
        date=T0,
        action=types.MessageActionPinMessage(),
        post=True,
    )
    raw.views, raw.forwards, raw.edit_date = 5, 2, EDITED
    info = _message_info(raw, CHANNEL)
    assert (info.views, info.forwards, info.edited, _line(info)) == (None, None, None, [])


@pytest.mark.parametrize("value", [MagicMock(), "5", True, -1])
def test_an_odd_value_gives_no_fact(value: object) -> None:
    raw = _raw(post=True)
    raw.views = raw.forwards = raw.edit_date = value
    info = _message_info(raw, CHANNEL)
    assert (info.views, info.forwards, info.edited) == (None, None, None)


def test_the_album_number_is_kept_and_never_printed() -> None:
    info = _message_info(_raw(post=True, grouped_id=778899), CHANNEL)
    assert info.album == 778899
    assert "778899" not in formatting.message_block(info)


def test_the_line_stands_after_reactions_and_comments_and_before_the_links() -> None:
    address = "https://example.org/a"
    info = dataclasses.replace(
        _message_info(_raw(post=True, views=9), CHANNEL),
        links=(Link(address, "here", True),),
        comments=14,
        comments_shown=True,
    )
    lines = formatting.message_block(info).split("\n")
    assert lines.index("views: 9") == lines.index("comments: 14") + 1
    assert lines[lines.index("views: 9") + 1].startswith("Hidden link:")
    assert lines[-1] == "https://t.me/city_news_test/900"


def test_a_message_text_cannot_be_taken_for_the_line() -> None:
    info = _message_info(_raw(message="hello\nviews: 9"), CHANNEL)
    assert "  views: 9" in formatting.message_block(info).split("\n")
    assert _line(info) == []


def test_a_message_without_facts_looks_as_before() -> None:
    plain = MessageInfo(900, T0, "Anna Test", None, "hi", link=None)
    assert formatting.message_block(plain).split("\n")[1:] == ["  hi", "no link"]
