"""Spec 023, technical spec 2.8: the call-log line of `attachment_text`, through the real server
over a fake Telegram with a call log in a temporary folder.

@spec: 023-attachments

Synthetic names only. The 020 walk test (every `TgError` subclass in exactly one set) lives in
`tests/test_call_log.py` and is not edited; this spec adds no error class.
"""

from pathlib import Path

from attachment_scene import ANNA_SCENE, add_office_scene, add_scene
from call_log_world import call as logged_call
from call_log_world import line, read_log, scene
from call_log_world import logged_server as plain_server
from fakes import FakeTelegram
from mcp.server.mcpserver import MCPServer

from tg_reader.errors import FloodWait

ANNA_NUMBER = str(ANNA_SCENE.chat_id)


def world() -> FakeTelegram:
    fake = scene()
    add_scene(fake)
    return fake


def logged_server(
    fake: FakeTelegram, tmp_path: Path, *, excluded: str | None = None
) -> tuple[MCPServer, Path]:
    """The logged server with the review gate on, so "Anna Test" is open to Claude."""
    return plain_server(fake, tmp_path, excluded=excluded, opened="mode: review\n")


def whole(folder: Path) -> str:
    return "\n".join(read_log(folder))


async def test_one_line_with_the_number_of_the_chat_and_count_one(tmp_path: Path) -> None:
    server, folder = logged_server(world(), tmp_path)
    is_error, text = await logged_call(
        server, "attachment_text", chat=ANNA_SCENE.chat_id, messages=[70, 76]
    )
    assert not is_error and "Payment is due" in text  # Claude does get the text
    assert read_log(folder) == [line("attachment_text", ANNA_NUMBER, 1, "ok")]


async def test_the_log_holds_no_file_text(tmp_path: Path) -> None:
    server, folder = logged_server(world(), tmp_path)
    await logged_call(server, "attachment_text", chat=ANNA_SCENE.chat_id, messages=[70, 76])
    assert "Payment" not in whole(folder)
    assert "contract" not in whole(folder)


async def test_refused_chat_logged_with_number(tmp_path: Path) -> None:
    server, folder = logged_server(world(), tmp_path, excluded=f"{ANNA_NUMBER}\n")
    is_error, _ = await logged_call(
        server, "attachment_text", chat=ANNA_SCENE.chat_id, messages=[70]
    )
    assert is_error
    assert read_log(folder) == [line("attachment_text", ANNA_NUMBER, 0, "refused")]


async def test_numbers_refused_before_the_chat_is_known_give_a_dash(tmp_path: Path) -> None:
    server, folder = logged_server(world(), tmp_path)
    for numbers in ([], [0], [1, 2, 3, 4]):
        is_error, _ = await logged_call(
            server, "attachment_text", chat=ANNA_SCENE.chat_id, messages=numbers
        )
        assert is_error
    assert read_log(folder) == [line("attachment_text", "-", 0, "refused")] * 3


async def test_a_long_wait_gives_error_and_zero(tmp_path: Path) -> None:
    fake = world()
    fake.sequences["fetch_file"] = [FloodWait(90)]
    server, folder = logged_server(fake, tmp_path)
    is_error, _ = await logged_call(
        server, "attachment_text", chat=ANNA_SCENE.chat_id, messages=[70]
    )
    assert is_error
    assert read_log(folder) == [line("attachment_text", ANNA_NUMBER, 0, "error")]


async def test_035_line(tmp_path: Path) -> None:
    """Spec 035, AC7.4: one line with count 1; the log holds neither the file name nor its type.

    @spec: 035-spreadsheets-and-presentations
    """
    fake = world()
    add_office_scene(fake)
    server, folder = logged_server(fake, tmp_path)
    is_error, text = await logged_call(
        server, "attachment_text", chat=ANNA_SCENE.chat_id, messages=[101, 104]
    )
    assert not is_error and "A=Rent" in text
    assert read_log(folder) == [line("attachment_text", ANNA_NUMBER, 1, "ok")]
    assert "budget" not in whole(folder) and "xlsx" not in whole(folder)
