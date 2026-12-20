"""Spec 030: the status line "Telegram Premium: yes|no" (functional 2.1 to 2.3, tech spec 4.1).

@spec: 030-premium-in-status

Fake Telegram only; no request leaves the process. The names, phone number and user number
below are synthetic.
"""

import dataclasses
from pathlib import Path
from types import SimpleNamespace

import pytest
from fakes import FakeTelegram
from mcp.types import TextContent
from telethon.tl import types

import tg_reader
from tg_reader import errors, secrets_store
from tg_reader.commands import dialogs, status
from tg_reader.errors import ApiKeysRejected, FloodWait, Offline, StoredSessionDamaged, TgError
from tg_reader.secrets_store import Credentials
from tg_reader.server import build_server
from tg_reader.telegram.models import ChatInfo, ChatKind, Me
from tg_reader.telegram.reader import TelegramPort, _me_from

SIGNED = Credentials(api_id=1, api_hash="h" * 32, session="secret-session-string")
SRC = Path(tg_reader.__file__).resolve().parent
YES = "Telegram Premium: yes"
NO = "Telegram Premium: no"
SESSIONS_1 = "Telegram Reader sessions in the Devices list: 1"
EXCLUDED_0 = "Excluded chats: 0 (by number: 0, by folder: 0)"
# What a signed-in status made before this spec: no request is added (functional 2.3).
CALLS_BEFORE = [("connect", ()), ("get_me", ()), ("count_sessions", (1,)), ("disconnect", ())]


async def _no_sleep(_: float) -> None:
    return None


def run(fake: FakeTelegram, **kw: Path | None) -> int:
    secrets_store.save(SIGNED)
    return status.run(lambda _: fake, _no_sleep, **kw)


def no_client(_: Credentials) -> TelegramPort:
    pytest.fail("no client may be built")


def lines(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return capsys.readouterr().out.splitlines()


def with_premium(fake: FakeTelegram, premium: bool) -> FakeTelegram:
    assert fake.me is not None
    fake.me = dataclasses.replace(fake.me, premium=premium)
    return fake


# --- the reader's rule: only an explicit True counts ------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [({"premium": True}, True), ({"premium": False}, False), ({}, False)],
)
def test_me_from_reads_the_flag_of_a_telethon_user(kwargs: dict[str, bool], expected: bool) -> None:
    user = types.User(id=5, first_name="Zed", access_hash=1, **kwargs)
    assert _me_from(user).premium is expected


@pytest.mark.parametrize("value", [None, False, "yes", 1, object()])
def test_me_from_counts_only_an_explicit_true(value: object) -> None:
    user = SimpleNamespace(id=5, first_name="Zed", last_name=None, phone="1", premium=value)
    assert _me_from(user).premium is False


def test_me_from_with_no_flag_at_all_is_no_premium() -> None:
    user = SimpleNamespace(id=5, first_name="Zed", last_name=None, phone="1")
    assert _me_from(user).premium is False


def test_a_me_built_without_the_flag_is_no_premium() -> None:
    assert Me("Zed", None, "1", 5).premium is False


# --- 2.1: the line in the signed-in status ----------------------------------------------------


def test_premium_account_shows_yes_after_the_sessions_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = with_premium(FakeTelegram(), True)
    assert run(fake) == 0
    assert lines(capsys) == [
        "Signed in: yes",
        "App keys stored: yes",
        SESSIONS_1,
        YES,
        EXCLUDED_0,
        "Access mode: open",
        "Call log: ok",
    ]


def test_account_without_premium_shows_no(capsys: pytest.CaptureFixture[str]) -> None:
    assert run(with_premium(FakeTelegram(), False)) == 0
    assert lines(capsys)[3] == NO


def test_an_answer_with_no_premium_information_shows_no(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Through the reader's own rule: a Telegram user object that carries no flag."""
    fake = FakeTelegram()
    fake.me = _me_from(types.User(id=5, first_name="Zed", access_hash=1))
    assert run(fake) == 0
    assert lines(capsys)[3] == NO


def test_output_holds_nothing_of_the_account(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.me = Me("Zedekiah", "Quillfeather", "+15550001111", 987654321, premium=True)
    assert run(fake) == 0
    out = capsys.readouterr().out
    assert YES in out
    for secret in ("Zedekiah", "Quillfeather", "15550001111", "987654321"):
        assert secret not in out


def test_in_review_mode_the_line_stays_after_the_sessions_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "opened-chats.txt").write_text("mode: review\n7\n", encoding="utf-8")
    fake = with_premium(FakeTelegram(), True)
    assert run(fake, exclusion_path=tmp_path / "excluded-chats.txt") == 0
    out = lines(capsys)
    assert out[2:4] == [SESSIONS_1, YES]
    assert out[4].startswith("Excluded chats")
    assert out[5] == "Access mode: review"
    assert out[6].startswith("Review day: ")
    assert out[7] == "Call log: ok"
    assert len(out) == 8


@pytest.mark.parametrize("premium", [True, False])
def test_the_state_is_read_at_every_run(premium: bool, capsys: pytest.CaptureFixture[str]) -> None:
    fake = with_premium(FakeTelegram(), premium)
    assert run(fake) == 0
    first = lines(capsys)
    fake = with_premium(FakeTelegram(), not premium)  # the subscription changed between runs
    assert run(fake) == 0
    second = lines(capsys)
    assert first[3] == (YES if premium else NO)
    assert second[3] == (NO if premium else YES)


# --- 2.2: no line when status cannot ask Telegram ---------------------------------------------


def test_nothing_stored_prints_no_premium_line(capsys: pytest.CaptureFixture[str]) -> None:
    assert status.run(no_client) == 0
    assert lines(capsys) == ["Signed in: no", "App keys stored: no", "Call log: ok"]


def test_keys_only_prints_no_premium_line(capsys: pytest.CaptureFixture[str]) -> None:
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32))
    assert status.run(no_client) == 0
    assert lines(capsys) == ["Signed in: no", "App keys stored: yes", "Call log: ok"]


def test_ended_sign_in_prints_no_premium_line(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.me = None
    assert run(fake) == 1
    assert lines(capsys) == [
        errors.SIGN_IN_INVALID,
        "Signed in: no",
        "App keys stored: yes",
        "Call log: ok",
    ]


def test_damaged_sign_in_prints_no_premium_line(capsys: pytest.CaptureFixture[str]) -> None:
    fake = with_premium(FakeTelegram(), True)
    fake.errors["connect"] = StoredSessionDamaged("StoredSessionDamaged")
    assert run(fake) == 1
    assert lines(capsys) == [
        errors.STORED_SIGN_IN_DAMAGED,
        "Signed in: no",
        "App keys stored: yes",
        "Call log: ok",
    ]


@pytest.mark.parametrize("where", ["connect", "get_me", "count_sessions"])
def test_offline_prints_only_the_offline_text(
    where: str, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = with_premium(FakeTelegram(), True)
    fake.errors[where] = Offline("x")
    assert run(fake) == 1
    assert capsys.readouterr().out == errors.OFFLINE + "\n"


def test_a_failed_sessions_count_after_a_good_get_me_prints_no_premium_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = with_premium(FakeTelegram(), True)
    fake.errors["count_sessions"] = TgError("RpcCallFail")
    assert run(fake) == 1
    assert capsys.readouterr().out == errors.telegram_error("RpcCallFail") + "\n"


def test_long_wait_prints_only_its_text(capsys: pytest.CaptureFixture[str]) -> None:
    fake = with_premium(FakeTelegram(), True)
    fake.errors["get_me"] = FloodWait(3600)
    assert run(fake) == 1
    assert capsys.readouterr().out == errors.wait_long("1 hour") + "\n"


def test_rejected_keys_print_only_their_text(capsys: pytest.CaptureFixture[str]) -> None:
    fake = with_premium(FakeTelegram(), True)
    fake.errors["connect"] = ApiKeysRejected("ApiIdInvalid")
    assert run(fake) == 1
    assert capsys.readouterr().out == errors.API_KEYS_STORED_REJECTED + "\n"


# --- 2.3: nothing else changes ----------------------------------------------------------------


@pytest.mark.parametrize("premium", [True, False])
def test_status_sends_the_same_requests_as_before(premium: bool) -> None:
    fake = with_premium(FakeTelegram(), premium)
    assert run(fake) == 0
    assert fake.calls == CALLS_BEFORE
    assert fake.write_requests == []


def test_the_chat_list_command_shows_no_premium_line(capsys: pytest.CaptureFixture[str]) -> None:
    secrets_store.save(SIGNED)
    fake = with_premium(FakeTelegram(), True)
    fake.dialogs = [ChatInfo(42, ChatKind.PERSON, "Anna Test", None, False)]
    assert dialogs.run(lambda _: fake) == 0
    assert "Telegram Premium: " not in capsys.readouterr().out


async def test_actions_show_no_premium_line(tmp_path: Path) -> None:
    secrets_store.save(SIGNED)
    fake = with_premium(FakeTelegram(), True)
    fake.dialogs = [ChatInfo(42, ChatKind.PERSON, "Anna Test", None, False)]
    (tmp_path / "excluded-chats.txt").write_text("", encoding="utf-8")
    (tmp_path / "opened-chats.txt").write_text("", encoding="utf-8")
    server = build_server(lambda _creds: fake, _no_sleep, tmp_path / "excluded-chats.txt")
    for tool, args in (("find_chats", {"text": "Anna"}), ("unread_chats", {})):
        result = await server.call_tool(tool, args)
        text = "".join(b.text for b in result.content if isinstance(b, TextContent))
        assert "Telegram Premium: " not in text, tool
    assert YES not in str(fake.calls)


def test_the_premium_texts_are_used_by_the_status_command_alone() -> None:
    """The other commands and every action cannot show the line: the texts are referenced
    nowhere else (tech spec 4.1)."""
    users = {
        path.relative_to(SRC).as_posix()
        for path in SRC.rglob("*.py")
        if "STATUS_PREMIUM" in path.read_text(encoding="utf-8")
    }
    assert users == {"errors.py", "commands/status.py"}
    literal = {
        path.relative_to(SRC).as_posix()
        for path in SRC.rglob("*.py")
        if "Telegram Premium: " in path.read_text(encoding="utf-8")
    }
    assert literal == {"errors.py"}
