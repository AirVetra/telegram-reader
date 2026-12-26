"""When `unread_chats` shows a muted chat: the three cases that its text names."""

from pathlib import Path

import pytest
from catchup_world import CREDS, history, person, world
from default_access_world import call, lists

from tg_reader import errors, secrets_store
from tg_reader.server import build_server


@pytest.mark.parametrize(
    ("args", "shown"),
    [
        ({}, False),
        ({"include_muted": True}, True),
        ({"per_chat": 5}, True),
        ({"chat": "Ping Test"}, True),
    ],
)
async def test_a_muted_chat_with_a_mention(
    tmp_path: Path, args: dict[str, object], shown: bool
) -> None:
    secrets_store.save(CREDS)
    fake = world(
        person(1, "Maria Test", count=1, mark=4),
        person(2, "Ping Test", count=1, mark=4, mentions=1, mute=True),
        texts={1: history(5), 2: history(5)},
    )
    server = build_server(lambda _: fake, exclusion_path=lists(tmp_path, excluded=""))

    is_error, text = await call(server, "unread_chats", **args)

    assert not is_error
    assert ("Ping Test" in text) is shown
    # The closing line about muted chats is there only when a muted chat was left out.
    assert text.endswith(errors.muted_left_out(1)) is not shown


async def test_the_text_states_when_a_muted_chat_is_shown(tmp_path: Path) -> None:
    server = build_server(lambda _: world(), exclusion_path=lists(tmp_path, excluded=""))
    text = {t.name: t.description or "" for t in await server.list_tools()}["unread_chats"]
    assert "Muted chats are left out and the last line says how many" in text
    assert "with `per_chat` a muted chat with a mention is shown too" in text
