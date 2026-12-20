"""Spec 025, functional 2.4: a person named in an event follows the hidden-name rules.

@spec: 025-readable-non-text

One test per acceptance criterion, then the broken list, the six actions, and the check that
neither the name, the @name nor the number of a hidden person is in the answer. Lists and
folders are temporary; Telegram is the offline `readable_world`.
"""

from pathlib import Path
from typing import Any

import pytest
from mcp.types import CallToolResult
from readable_world import CHANNEL_ID, CHAT_ID, CREDS, NOW, World, folder, message
from telethon.tl import types

from tg_reader import access, secrets_store, service
from tg_reader.access import Access
from tg_reader.server import build_server
from tg_reader.telegram.models import (
    HIDDEN_SENDER,
    ChatInfo,
    ChatKind,
    EventInfo,
    EventKind,
    MessageInfo,
    Person,
)
from tg_reader.telegram.reader import TelethonReader

IVAN = types.User(
    id=5, first_name="Ivan", last_name="Client", username="ivan_client", access_hash=1
)
OLGA = types.User(id=8, first_name="Olga", last_name="Partner", username="olga_p", access_hash=1)
BORIS = types.User(id=9, first_name="Boris", last_name="Test", username="boris_t", access_hash=1)
NEW_Y = types.User(id=11, first_name="New", last_name="Client Y", username="new_y", access_hash=1)
ACTIONS = (
    "read_messages",
    "read_around",
    "read_replies",
    "search_chat",
    "search_all_chats",
    "search_public_posts",
)


def lists(tmp_path: Path, excluded: str = "", opened: str = "") -> None:
    (tmp_path / "excluded-chats.txt").write_text(excluded, encoding="utf-8")
    (tmp_path / "opened-chats.txt").write_text(opened, encoding="utf-8")


def added(*people: types.User, reply_to: int | None = None, peer: object = None) -> Any:
    action = types.MessageActionChatAddUser(users=[p.id for p in people])
    return message(
        2 if reply_to else 1, action=action, reply_to=reply_to, peer=peer, people=[*people]
    )


async def label(world: World) -> list[str]:
    return await world.lines()


async def test_excluded_person_is_a_hidden_sender_in_added(tmp_path: Path) -> None:
    lists(tmp_path, "5 Ivan Client\n")
    world = World([added(IVAN)], users=[IVAN])
    text = "\n".join(await label(world))
    assert "  [added a hidden sender]" in text.splitlines()
    assert "Ivan" not in text and "ivan_client" not in text


async def test_excluded_person_who_joined_is_the_hidden_first_line(tmp_path: Path) -> None:
    lists(tmp_path, "5 Ivan Client\n")
    action = types.MessageActionChatAddUser(users=[5])
    world = World([message(1, action=action, sender=IVAN, people=[IVAN])], users=[IVAN])
    lines = await label(world)
    first = next(line for line in lines if line.startswith("#"))
    assert first.endswith("a hidden sender")
    assert "  [joined]" in lines


async def test_excluded_person_removed_is_hidden(tmp_path: Path) -> None:
    lists(tmp_path, "5 Ivan Client\n")
    action = types.MessageActionChatDeleteUser(user_id=5)
    world = World([message(1, action=action, people=[IVAN])], users=[IVAN])
    text = "\n".join(await label(world))
    assert "  [removed a hidden sender]" in text.splitlines()
    assert "Ivan" not in text


async def test_invite_link_of_an_excluded_person_is_hidden(tmp_path: Path) -> None:
    lists(tmp_path, "5 Ivan Client\n")
    action = types.MessageActionChatJoinedByLink(inviter_id=5)
    world = World([message(1, action=action, people=[IVAN])], users=[IVAN])
    text = "\n".join(await label(world))
    assert "  [joined by the invite link of a hidden sender]" in text.splitlines()
    assert "Ivan" not in text


async def test_person_listed_by_an_excluded_folder_is_hidden(tmp_path: Path) -> None:
    lists(tmp_path, "folder: Work\n")
    world = World([added(OLGA)], users=[OLGA], folders=[folder("Work", OLGA)])
    text = "\n".join(await label(world))
    assert "Olga" not in text and "olga_p" not in text


async def test_hidden_and_shown_person_in_one_label(tmp_path: Path) -> None:
    lists(tmp_path, "folder: Work\n")
    world = World(
        [added(OLGA, BORIS)],
        users=[OLGA, BORIS],
        folders=[folder("Work", OLGA)],
    )
    assert "  [added a hidden sender and Boris Test]" in await label(world)


async def test_folder_type_does_not_hide_a_person(tmp_path: Path) -> None:
    lists(tmp_path, "folder: Work\n")
    friend = types.User(
        id=9, first_name="Boris", last_name="Test", access_hash=1, contact=True
    )  # a contact: the folder's type "Contacts" takes in his chat, but that must not hide him
    world = World(
        [added(friend)],
        users=[friend],
        folders=[folder("Work", contacts=True)],
    )
    assert "  [added Boris Test]" in await label(world)


async def test_closed_person_under_the_review_gate_is_hidden(tmp_path: Path) -> None:
    lists(tmp_path, "", f"mode: review\n{CHAT_ID}\n7\n")
    world = World([added(NEW_Y)])
    await world.run("read_messages", chat=CHAT_ID)  # the first look records the chats then known
    world.users.append(NEW_Y)  # a chat that appeared after it: the owner has not opened it
    text = "\n".join(await label(world))
    assert "  [added a hidden sender]" in text.splitlines()
    assert "New Client Y" not in text


async def test_owner_is_never_hidden_in_an_event(tmp_path: Path) -> None:
    me = types.User(id=100, first_name="Owner", last_name="Test", access_hash=1, is_self=True)
    lists(tmp_path, "folder: Work\n")
    world = World(
        [added(me)],
        users=[me],  # his own chat (Saved Messages) is in the dialog pass
        folders=[folder("Work", contacts=True)],
    )
    assert "  [added Owner Test]" in await label(world)


async def test_hidden_people_count_in_and_more(tmp_path: Path) -> None:
    crowd = [
        types.User(id=20 + n, first_name=name, last_name="Test", access_hash=1)
        for n, name in enumerate(["Clara", "Dmitri", "Erin", "Frank", "Gina", "Hugo", "Iris"])
    ]
    lists(tmp_path, "20 Clara Test\n22 Erin Test\n")
    action = types.MessageActionChatAddUser(users=[u.id for u in crowd])
    world = World([message(1, action=action, people=crowd)], users=crowd)
    text = "\n".join(await label(world))
    assert (
        "  [added a hidden sender, Dmitri Test, a hidden sender, Frank Test, Gina Test and 2 more]"
        in text.splitlines()
    )
    assert "Clara" not in text and "Erin" not in text


async def test_list_is_read_on_every_request(tmp_path: Path) -> None:
    lists(tmp_path, "folder: Work\n")
    world = World(
        [added(BORIS)],
        users=[BORIS],
        folders=[folder("Work")],
    )
    assert "  [added Boris Test]" in await label(world)
    world.folders = [folder("Work", BORIS)]
    second = "\n".join(await label(world))
    assert "  [added a hidden sender]" in second.splitlines()
    assert "Boris" not in second


def test_broken_list_hides_every_event_person() -> None:
    """As for a sender (spec 005): with a broken list everything is hidden."""
    person = ChatInfo(9, ChatKind.PERSON, "", None, False)
    event = EventInfo(EventKind.ADD, (Person("Boris Test", person), Person(None, None)))
    msg = MessageInfo(1, NOW, "Anna Test", None, "", event=event)
    broken = Access(access.parse("not a valid line\n"), [])
    (out,) = service.hide_excluded_names(broken, {}, -3, [msg])
    assert out.event is not None
    assert out.event.people == (Person(HIDDEN_SENDER, None), Person(None, None))


async def test_broken_list_answers_an_error_without_names(tmp_path: Path) -> None:
    lists(tmp_path, "not a valid line\n")
    world = World([added(BORIS)], users=[BORIS])
    server = build_server(lambda _creds: TelethonReader(world.client), _no_sleep)
    secrets_store.save(CREDS)
    result = await server.call_tool("read_messages", {"chat": CHAT_ID})
    assert isinstance(result, CallToolResult) and result.is_error
    assert "Boris" not in str(result)


async def _no_sleep(_: float) -> None:
    return None


@pytest.mark.parametrize("tool", ACTIONS)
async def test_event_people_hidden_in_every_action(tool: str, tmp_path: Path) -> None:
    lists(tmp_path, "5 Ivan Client\n")
    msg = added(IVAN, reply_to=1 if tool == "read_replies" else None)
    kwargs: dict[str, object] = {
        "read_messages": {"chat": CHAT_ID},
        "read_around": {"chat": CHAT_ID, "message": 1},
        "read_replies": {"chat": CHAT_ID, "message": 1},
        "search_chat": {"chat": CHAT_ID, "words": "x"},
        "search_all_chats": {"words": "x"},
        "search_public_posts": {"hashtag": "x"},
    }[tool]  # type: ignore[assignment]
    root = [message(1, "root")] if tool == "read_replies" else []
    world = World([msg, *root], users=[IVAN])
    if tool == "search_public_posts":
        world.posts = [added(IVAN, peer=types.PeerChannel(-CHANNEL_ID - 10**12))]
    text = await world.run(tool, **kwargs)  # type: ignore[arg-type]
    assert "a hidden sender" in text
    for secret in ("Ivan", "Client", "ivan_client", "@ivan", "chat 5", "user 5", "id 5"):
        assert secret not in text
