"""Spec 037 functional A4: a pinned request never goes out for a chat Claude may not read.

@spec: 037-pins-and-topic-unread
@regression
"""

from pathlib import Path

import pytest
from pinned_world import BOOKS, MARIA, call, message, pin, pinned_calls, scene, serve
from test_read_messages import utc_zone  # noqa: F401 - autouse fixture

from tg_reader import secrets_store
from tg_reader.secrets_store import Credentials

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")
CANARY = "zqcanary"


@pytest.fixture(autouse=True)
def signed_in() -> None:
    secrets_store.save(CREDS)


@pytest.mark.parametrize(
    ("chat", "exclusions"),
    [(BOOKS.chat_id, f"{BOOKS.chat_id}\n"), (MARIA.chat_id, f"{MARIA.chat_id}\n")],
)
async def test_ac_a16_an_excluded_chat(tmp_path: Path, chat: int, exclusions: str) -> None:
    fake = scene()
    pin(fake, BOOKS, message(3, CANARY))
    pin(fake, MARIA, message(4, CANARY))
    server = serve(fake, tmp_path, exclusions)
    text = await call(server, "read_messages", chat=chat, pinned_only=True)
    assert text == "This chat is excluded by the owner, so it cannot be read."
    assert await call(server, "read_messages", chat=chat) == text
    assert pinned_calls(fake) == []


async def test_ac_a16_a_closed_chat(tmp_path: Path) -> None:
    fake = scene()
    fake.dialogs = [MARIA]
    (tmp_path / "opened-chats.txt").write_text("mode: review\n", encoding="utf-8")
    server = serve(fake, tmp_path)
    await call(server, "find_chats", text="Maria")  # writes the record of known chats
    fake.add_chat(BOOKS)
    pin(fake, BOOKS, message(3, CANARY))
    server = serve(fake, tmp_path)
    text = await call(server, "read_messages", chat=BOOKS.chat_id, pinned_only=True)
    assert text == "This chat is not open yet. The owner has not opened it."
    assert pinned_calls(fake) == []


@pytest.mark.parametrize("exclusions", [None, "not a chat number\n"], ids=["missing", "broken"])
async def test_ac_a17_a_missing_or_broken_list(tmp_path: Path, exclusions: str | None) -> None:
    fake = scene()
    pin(fake, BOOKS, message(3, CANARY))
    text = await call(
        serve(fake, tmp_path, exclusions), "read_messages", chat=BOOKS.chat_id, pinned_only=True
    )
    assert "exclusion list" in text.casefold()
    assert CANARY not in text
    assert pinned_calls(fake) == []
