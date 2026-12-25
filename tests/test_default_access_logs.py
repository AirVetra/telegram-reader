"""Spec 015: the review gate logs no chat number, no file content and no message text.

A seed (the first call in review mode), a failed seed (the folder cannot be written) and a
read of a closed chat are run with every log level captured. Synthetic chats only.
"""

import logging
import os
import re
from pathlib import Path

import pytest
from conftest import unix_only
from default_access_world import CHAT_NOT_OPEN, call
from test_default_access_matrix import (
    ANNA,
    ANNA_FORWARD,
    ANNA_OWN,
    CANARY,
    OLD_CHATS,
    REVIEW,
    Y_CHATS,
    Y_PERSON,
    Y_PERSON_MSG,
    build_world,
    make_server,
)


def logged(caplog: pytest.LogCaptureFixture) -> str:
    text = "\n".join(f"{r.name} {r.getMessage()} {r.exc_text or ''}" for r in caplog.records)
    # spec 054: another package's record holds only its place in the code, and a line number
    # there can be the digits of a chat number by chance.
    return re.sub(r"\(logged at [^)]*\)", "", text)


def assert_clean(text: str, files: list[str]) -> None:
    for chat in (*OLD_CHATS, *Y_CHATS):
        assert str(abs(chat.chat_id)) not in text
        assert chat.name not in text
    for message in (ANNA_FORWARD, ANNA_OWN, Y_PERSON_MSG):
        assert message.text not in text
    assert CANARY not in text
    for content in files:
        for line in content.splitlines():
            if line.strip():
                assert line.strip() not in text


async def test_seed_and_closed_read_log_nothing_private(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    clock = [0.0]
    fake = build_world(True, "review", clock)
    folder = tmp_path / "w"
    server = make_server(fake, folder, clock)
    (folder / "opened-chats.txt").write_text(f"{REVIEW}{ANNA.chat_id} Anna Test\n", "utf-8")
    assert not (await call(server, "read_messages", chat=ANNA.chat_id))[0]  # seeds
    for chat in Y_CHATS:
        fake.add_chat(chat)
    clock[0] += 1000
    assert await call(server, "read_messages", chat=Y_PERSON.chat_id) == (True, CHAT_NOT_OPEN)
    files = [
        (folder / "opened-chats.txt").read_text("utf-8"),
        (folder / "known-chats.json").read_text("utf-8"),
    ]
    assert_clean(logged(caplog), files)


@unix_only
async def test_failed_seed_logs_nothing_private(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    clock = [0.0]
    fake = build_world(True, "review", clock)
    folder = tmp_path / "w"
    server = make_server(fake, folder, clock)
    (folder / "opened-chats.txt").write_text(REVIEW, "utf-8")
    os.chmod(folder, 0o500)
    try:
        is_error, _ = await call(server, "read_messages", chat=ANNA.chat_id)
    finally:
        os.chmod(folder, 0o700)
    assert is_error
    assert caplog.records  # the failed save is logged, without details
    assert_clean(logged(caplog), [REVIEW, str(folder)])
