"""Single spaces in names at every call site (spec 013, slice 1)."""

import datetime

import pytest
from fakes import FakeTelegram

from tg_reader import formatting, secrets_store
from tg_reader.commands import dialogs
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import ChatInfo, ChatKind, MessageInfo
from tg_reader.telegram.reader import TelegramPort


def _msg(**kw: object) -> MessageInfo:
    base: dict[str, object] = {
        "id": 1,
        "date": datetime.datetime(2030, 1, 1, tzinfo=datetime.UTC),
        "text": "hi",
        "sender_name": "Anna Test",
        "sender_username": None,
        "reply_to": None,
        "forward": None,
        "media_label": None,
        "link": None,
    }
    base.update(kw)
    return MessageInfo(**base)  # type: ignore[arg-type]


def _chat(name: str, kind: ChatKind = ChatKind.GROUP, username: str | None = None) -> ChatInfo:
    return ChatInfo(-5, kind, name, username, False)


def test_find_chats_name() -> None:
    line = formatting.chat_line(_chat("Trip  Group"))
    assert "  Trip Group" in line and "Trip  Group" not in line


def test_find_chats_blank_name_is_no_name() -> None:
    assert formatting.chat_line(_chat("   ", username="blank_test")).endswith(
        "(no name)  @blank_test"
    )


def test_message_block_sender() -> None:
    first = formatting.message_block(_msg(sender_name="Bob  Smith")).splitlines()[0]
    assert first.endswith("  Bob Smith")


def test_forwarded_from_collapses() -> None:
    lines = formatting.message_block(_msg(forward="forwarded from Bob  Smith")).splitlines()
    assert "forwarded from Bob Smith" in lines


def test_forwarded_from_blank_source_is_no_name() -> None:
    lines = formatting.message_block(_msg(forward="forwarded from    ")).splitlines()
    assert "forwarded from (no name)" in lines


def test_media_label_keeps_double_spaces() -> None:
    block = formatting.message_block(_msg(media_label="[file: a  b.pdf]", text=""))
    assert "  [file: a  b.pdf]" in block.splitlines()


def test_chat_name_for_in_lines() -> None:
    assert formatting.chat_name(_chat("Trip  Group")) == "Trip Group"
    assert formatting.chat_name(_chat("   ")) == "(no name)"


def test_dialogs_format_line() -> None:
    assert dialogs.format_line(_chat("Trip  Group")) == "-5  group  Trip Group"
    assert dialogs.format_line(_chat("    ")) == "-5  group  (no name)"


def test_dialogs_prints_single_spaces(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.dialogs = [_chat("Trip  Group")]
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32, session="s"))

    def factory(_: Credentials) -> TelegramPort:
        return fake

    assert dialogs.run(factory) == 0
    assert "-5  group  Trip Group" in capsys.readouterr().out.splitlines()
