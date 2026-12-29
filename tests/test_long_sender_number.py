"""A sender number of thousands of digits is refused like any number that is no
chat, in every tool that takes a sender.

@spec: 071-person-card
"""

from pathlib import Path

import pytest
from pinned_world import BOOKS, call, scene, serve
from readable_world import CREDS
from voice_search_world import server_of, world

from tg_reader import secrets_store

# 20 digits is the first length that is no chat number; 5,000 is more than `int` reads.
NUMBERS = ["9" * 20, "-" + "9" * 5000]


@pytest.mark.parametrize("number", NUMBERS, ids=["20 digits", "5,000 digits"])
@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("search_chat", {"chat": BOOKS.chat_id}),
        ("search_all_chats", {}),
        ("search_in_files", {"chat": BOOKS.chat_id, "words": "report"}),
    ],
)
async def test_a_very_long_sender_number_is_not_found(
    tmp_path: Path, tool: str, args: dict[str, object], number: str
) -> None:
    secrets_store.save(CREDS)
    fake = scene()

    answer = await call(serve(fake, tmp_path), tool, sender=number, **args)

    assert answer.startswith(f"Sender not found: {number}"[:200]), answer[:200]
    assert not [name for name, _ in fake.calls if name == "resolve_sender"]


@pytest.mark.parametrize("number", NUMBERS, ids=["20 digits", "5,000 digits"])
async def test_search_in_voice_does_not_find_it_either(tmp_path: Path, number: str) -> None:
    fake, engine = world()
    server = server_of(fake, engine, tmp_path / "list.txt")
    (tmp_path / "list.txt").write_text("", encoding="utf-8")

    answer = await call(
        server, "search_in_voice", chat=fake.dialogs[0].chat_id, words="report", sender=number
    )

    assert answer.startswith(f"Sender not found: {number}"[:200]), answer[:200]
