"""Spec 054, finding 1: the text of an unknown error never reaches stderr, a log or an answer.

An error's text can hold message text of any chat, also of an excluded one: Telethon's
`TypeNotFoundError` holds the unread rest of Telegram's answer.
"""

import asyncio
import gc
import io
import logging
import struct
import sys
import threading
import warnings
from collections.abc import Iterator
from typing import Any

import pytest
from fakes import FakeTelegram
from mcp.client import Client
from readable_world import CREDS, _no_sleep
from telethon.extensions import BinaryReader
from telethon.tl import functions, types
from whole_review_world import Telegram, exclude, group, text_message

from tg_reader import cli, secrets_store
from tg_reader.commands import logout, serve
from tg_reader.server import build_server
from tg_reader.telegram.reader import TelethonReader

CANARY = "Biopsy result of an excluded chat"


@pytest.fixture
def stderr(monkeypatch: pytest.MonkeyPatch) -> Iterator[io.StringIO]:
    """The process as `tg-reader serve` sets it up, with stderr in a buffer."""
    buffer = io.StringIO()
    root = logging.getLogger()
    before = root.handlers[:]
    monkeypatch.setattr(sys, "stderr", buffer)
    root.handlers = []
    serve.configure_logging()
    try:
        yield buffer
    finally:
        root.handlers = before


def _unknown_type_answer() -> bytes:
    """An answer whose first message has a type this Telethon does not know, then a message of
    an excluded chat."""

    def one(number: int, chat: int, text: str) -> Any:
        return types.Message(
            id=number,
            peer_id=types.PeerChat(chat),
            date=text_message(1, group()).date,
            message=text,
            from_id=types.PeerUser(7),
        )

    data = bytes(
        types.messages.Messages(
            messages=[one(2, 3, "hello"), one(1, 77, CANARY)], topics=[], chats=[], users=[]
        )
    )
    at = data.index(struct.pack("<I", types.Message.CONSTRUCTOR_ID))
    return data[:at] + b"\x01\x02\x03\x04" + data[at + 4 :]


async def _ask(telegram: Telegram, tool: str, **arguments: Any) -> str:
    """The whole MCP path: the SDK's own error handling and logging included."""
    secrets_store.save(CREDS)
    server = build_server(lambda _c: TelethonReader(telegram.client), _no_sleep)
    async with Client(server) as client:
        result = await client.call_tool(tool, arguments)
    assert result.is_error
    return str(result.content[0].text)


async def test_an_unknown_answer_type_shows_no_text(stderr: io.StringIO) -> None:
    def answer(request: Any) -> Any:
        if isinstance(request, functions.messages.SearchGlobalRequest):
            with BinaryReader(_unknown_type_answer()) as reader:  # as mtprotosender does
                return request.read_result(reader)
        return None

    exclude("-77 Medical group\n")
    text = await _ask(Telegram([group()], answer=answer), "search_all_chats", words="hello")

    assert "Biopsy" not in text
    assert "Biopsy" not in stderr.getvalue()


@pytest.mark.parametrize("tool", ["find_chats", "read_messages", "unread_chats"])
async def test_an_unknown_error_shows_its_class_and_place_only(
    stderr: io.StringIO, tool: str
) -> None:
    def answer(request: Any) -> Any:
        try:
            raise KeyError(CANARY + " (the cause)")
        except KeyError as exc:
            raise RuntimeError(CANARY) from exc

    telegram = Telegram([group()], answer=answer)
    telegram.client.iter_dialogs.side_effect = lambda **_: answer(None)
    arguments = {"find_chats": {"text": "x"}, "read_messages": {"chat": -10}, "unread_chats": {}}
    text = await _ask(telegram, tool, **arguments[tool])

    logged = stderr.getvalue()
    assert "Biopsy" not in text + logged
    assert f"Unexpected error in {tool}" in logged
    assert "RuntimeError" in logged
    assert "KeyError" in logged  # the cause, by class
    assert "telegram/reader.py:" in logged  # and where it happened


async def test_the_loggers_of_other_packages_show_no_text(stderr: io.StringIO) -> None:
    try:
        raise ValueError(CANARY)
    except ValueError as exc:
        logging.getLogger("telethon.network.mtprotosender").exception("Unhandled error %s", exc)
        logging.getLogger("telethon.network.mtprotosender").warning("Security error: %s", exc)
        logging.getLogger("mcp.server").error(f"failed: {exc}")
        logging.getLogger().error(CANARY)

    logged = stderr.getvalue()
    assert "Biopsy" not in logged
    assert "telethon.network.mtprotosender" in logged
    assert "ValueError" in logged
    assert "test_whole_review_01_no_foreign_text.py:" in logged


async def test_an_error_no_one_fetched_from_a_task_shows_no_text(stderr: io.StringIO) -> None:
    async def fail() -> None:
        raise ValueError(CANARY)

    task = asyncio.get_running_loop().create_task(fail())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    del task
    gc.collect()

    logged = stderr.getvalue()
    assert "Biopsy" not in logged
    assert "ValueError" in logged


def test_a_warning_shows_no_text(stderr: io.StringIO, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stderr", stderr)  # pytest takes stderr back for the test itself
    with warnings.catch_warnings():
        warnings.simplefilter("always")
        warnings.showwarning = _installed_showwarning()
        warnings.warn(CANARY, RuntimeWarning, stacklevel=1)

    logged = stderr.getvalue()
    assert "Biopsy" not in logged
    assert "RuntimeWarning" in logged


def _installed_showwarning() -> Any:
    """pytest replaces `showwarning` inside a test: take the one the reader installs."""
    from tg_reader import safe_log

    return safe_log.show_warning


def test_an_uncaught_error_shows_no_text(
    stderr: io.StringIO, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A crash at start or stop ends in one of the interpreter's three hooks."""
    monkeypatch.setattr(sys, "stderr", stderr)
    try:
        raise ValueError(CANARY)
    except ValueError as exc:
        failure = exc
    sys.excepthook(ValueError, failure, failure.__traceback__)

    def fail() -> None:
        raise ValueError(CANARY)

    thread = threading.Thread(target=fail)
    thread.start()
    thread.join()

    class Unraisable:
        def __del__(self) -> None:
            raise ValueError(CANARY)

    from tg_reader import safe_log

    sys.unraisablehook = safe_log.unraisable_hook  # pytest replaces it inside a test
    Unraisable()

    logged = stderr.getvalue()
    assert "Biopsy" not in logged
    assert logged.count("ValueError") == 3


@pytest.mark.parametrize("command", [["dialogs"], ["status"], ["logout"], ["login"], ["serve"]])
def test_a_crash_of_a_command_shows_no_text(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], command: list[str]
) -> None:
    def fail() -> int:
        raise ExceptionGroup(CANARY, [ValueError(CANARY)])

    monkeypatch.setitem(cli.HANDLERS, command[0], fail)

    assert cli.main(command) == cli.EXIT_FAILED

    captured = capsys.readouterr()
    assert "Biopsy" not in captured.out + captured.err
    assert "ExceptionGroup" in captured.err
    assert "ValueError" in captured.err


def test_a_crash_of_the_calls_command_shows_no_text(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(_words: list[str]) -> int:
        raise ValueError(CANARY)

    monkeypatch.setattr(cli.calls, "run", fail)

    assert cli.main(["calls"]) == cli.EXIT_FAILED

    captured = capsys.readouterr()
    assert "Biopsy" not in captured.out + captured.err
    assert "ValueError" in captured.err


def test_a_crash_makes_no_claim_about_what_happened_in_telegram(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_store.save(CREDS)
    fake = FakeTelegram()

    async def fail() -> None:
        raise RuntimeError(CANARY)

    fake.disconnect = fail  # type: ignore[method-assign]  # after Telegram confirmed the sign-out
    monkeypatch.setitem(cli.HANDLERS, "logout", lambda: logout.run(lambda _creds: fake))

    assert cli.main(["logout"]) == cli.EXIT_FAILED

    captured = capsys.readouterr()
    assert ("log_out", ()) in fake.calls
    assert "Unexpected error." in captured.err
    assert "Nothing was changed" not in captured.out + captured.err


@pytest.mark.parametrize("name", ["tg_reader.badly_written", "another.package"])
def test_a_log_line_that_cannot_be_formatted_shows_no_text(
    stderr: io.StringIO, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    # `handleError` writes to `sys.stderr`, which pytest sets again for the test itself.
    monkeypatch.setattr(sys, "stderr", stderr)
    logger = logging.getLogger(name)
    handler = logging.StreamHandler(stderr)
    logger.addHandler(handler)
    logger.propagate = False
    try:
        try:
            raise ValueError(CANARY)
        except ValueError:
            logger.warning("%d messages", "no number")
    finally:
        logger.removeHandler(handler)
        logger.propagate = True

    assert "Biopsy" not in stderr.getvalue()


def test_a_log_record_made_without_a_place_does_not_fail(stderr: io.StringIO) -> None:
    record = logging.makeLogRecord({"name": "another.package", "msg": "made by hand"})

    assert record.msg == "made by hand"
