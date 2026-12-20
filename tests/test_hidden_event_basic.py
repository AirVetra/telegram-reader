"""Spec 025, technical 2.4, minimal: an excluded person named in an event is never written.

The full set of rows (folders, review gate, owner, list read again) is
`tests/test_hidden_event_names.py`; this file keeps the one rule that must hold from the first
commit that prints event names.
"""

from pathlib import Path

from readable_world import CHAT_ID, SENDER, World, message
from telethon.tl import types

BORIS = types.User(id=8, first_name="Boris", last_name="Test", access_hash=1)


async def test_excluded_person_in_an_event_is_a_hidden_sender(tmp_path: Path) -> None:
    (tmp_path / "excluded-chats.txt").write_text("7 Anna Test\n", encoding="utf-8")
    action = types.MessageActionChatAddUser(users=[7, 8])
    world = World([message(1, action=action, sender=BORIS, people=[SENDER, BORIS])])
    text = await world.run("read_messages", chat=CHAT_ID)
    assert "  [added a hidden sender and Boris Test]" in text.splitlines()
    assert "Anna" not in text
