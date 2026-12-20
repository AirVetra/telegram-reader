"""Spec 017 privacy for `read_around`: excluded and closed chats are refused before anything
about the message, names of excluded and closed sources are hidden in every message of the
window, and the logs hold no chat or message number. Synthetic chats only; lists in `tmp_path`.
"""

import logging
from pathlib import Path

import pytest
from default_access_world import (
    ANNA,
    CHAT_EXCLUDED,
    CHAT_NOT_OPEN,
    CLIENT_X,
    NEW_Y,
    WHEN,
    call,
    lists,
    read,
    reads_ok,
    serve,
    world,
)

from tg_reader.errors import FloodWait
from tg_reader.telegram.models import HIDDEN_FORWARD, HIDDEN_SENDER, ChatInfo, ChatKind, MessageInfo

REVIEW = "mode: review\n"
HIDDEN_PERSON = ChatInfo(103, ChatKind.PERSON, "Hidden Test", "hidden_test", False)
NEW_PERSON = ChatInfo(104, ChatKind.PERSON, "New Client Y Person", "new_client_y_p", False)


def reader_chats(fake: object) -> list[object]:
    return [
        args[0]
        for name, args in fake.calls  # type: ignore[attr-defined]
        if name in ("messages_up_to", "messages_after")
    ]


def line(n: int, text: str, sender: ChatInfo = ANNA, **extra: object) -> MessageInfo:
    return MessageInfo(
        n,
        WHEN,
        sender.name,
        sender.username,
        text,
        sender_source=sender,
        **extra,  # type: ignore[arg-type]
    )


def window(*, forward_from: ChatInfo, sent_by: ChatInfo) -> list[MessageInfo]:
    """Messages 5 to 1 of Client Project X, newest first: 4 is a forward, 2 is by `sent_by`."""
    return [
        line(5, "after"),
        line(4, "fwd", forward=f"forwarded from {forward_from.name}", forward_source=forward_from),
        line(3, "the message"),
        line(2, "by them", sender=sent_by),
        line(1, "first"),
    ]


async def test_around_refuses_excluded_chat(tmp_path: Path) -> None:
    """Row a: an excluded chat is refused; the reader never sees it."""
    fake = world(ANNA, CLIENT_X)
    server = serve(fake, lists(tmp_path, excluded=f"{CLIENT_X.chat_id} Client Project X\n"))
    answer = await call(server, "read_around", chat=CLIENT_X.chat_id, message=1)
    assert answer == (True, CHAT_EXCLUDED)
    assert reader_chats(fake) == []


async def test_around_refuses_closed_chat(tmp_path: Path) -> None:
    """Row a: a chat that appeared after the review day is refused in review mode."""
    fake = world(ANNA, CLIENT_X)
    server = serve(fake, lists(tmp_path, opened=REVIEW))
    assert reads_ok(await read(server, ANNA), ANNA)  # the first call seeds the record
    fake.add_chat(NEW_Y)
    answer = await call(server, "read_around", chat=NEW_Y.chat_id, message=1)
    assert answer == (True, CHAT_NOT_OPEN)
    assert reader_chats(fake) == []
    ok = await call(server, "read_around", chat=CLIENT_X.chat_id, message=1)
    assert not ok[0] and "hello from Client Project X" in ok[1]


async def test_access_check_before_message_number(tmp_path: Path) -> None:
    """Row s: an excluded or closed chat gets its own text even for message 0."""
    fake = world(ANNA, CLIENT_X)
    path = lists(tmp_path, opened=REVIEW, excluded=f"{CLIENT_X.chat_id}\n")
    server = serve(fake, path)
    assert reads_ok(await read(server, ANNA), ANNA)
    fake.add_chat(NEW_Y)
    for number in (0, 2_147_483_648):
        excluded = await call(server, "read_around", chat=CLIENT_X.chat_id, message=number)
        assert excluded == (True, CHAT_EXCLUDED)
        closed = await call(server, "read_around", chat=NEW_Y.chat_id, message=number)
        assert closed == (True, CHAT_NOT_OPEN)
    assert reader_chats(fake) == []


@pytest.mark.parametrize("scene", ["excluded", "closed"])
async def test_window_hides_excluded_and_closed_names(tmp_path: Path, scene: str) -> None:
    """Row g (window): a forward from and a message by an excluded or closed source read as
    the hidden-name texts, in the older and the newer messages alike."""
    if scene == "excluded":
        fake = world(ANNA, CLIENT_X, HIDDEN_PERSON)
        source, person = HIDDEN_PERSON, HIDDEN_PERSON
        server = serve(fake, lists(tmp_path, excluded=f"{HIDDEN_PERSON.chat_id}\n"))
    else:
        fake = world(ANNA, CLIENT_X)
        server = serve(fake, lists(tmp_path, opened=REVIEW))
        assert reads_ok(await read(server, ANNA), ANNA)
        fake.add_chat(NEW_Y)
        fake.add_chat(NEW_PERSON)
        source, person = NEW_Y, NEW_PERSON
    fake.messages[CLIENT_X.chat_id] = window(forward_from=source, sent_by=person)
    for target in (3, 4, 2):  # the forward and the sender as newer, target and older
        is_error, text = await call(server, "read_around", chat=CLIENT_X.chat_id, message=target)
        assert not is_error, text
        assert "New Client Y" not in text and "Hidden Test" not in text
        assert "hidden_test" not in text and "new_client_y" not in text
        assert HIDDEN_FORWARD in text.split("\n")
        number_two = next(ln for ln in text.split("\n") if ln.startswith("#2  "))
        assert number_two.removesuffix(" (this message)").endswith(f"  {HIDDEN_SENDER}")
        assert "  by them" in text


async def test_window_logs_no_numbers(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Row k (window path): a window with a Telegram wait on each request logs no chat number,
    message number, name or text."""
    caplog.set_level(logging.DEBUG)
    chat = ChatInfo(-98765, ChatKind.GROUP, "Client Project X", None, False)
    fake = world(ANNA, chat)
    fake.messages[chat.chat_id] = [line(n, f"secret {n}") for n in range(4720, 4700, -1)]
    fake.sequences["messages_up_to"] = [FloodWait(3), None]
    fake.sequences["messages_after"] = [FloodWait(3), None]
    server = serve(fake, lists(tmp_path))
    is_error, text = await call(server, "read_around", chat=chat.chat_id, message=4711)
    assert not is_error and "(this message)" in text
    missing = await call(server, "read_around", chat=chat.chat_id, message=4699)
    assert missing[0]
    logged = "\n".join(f"{r.name} {r.getMessage()} {r.exc_text or ''}" for r in caplog.records)
    assert "wait" in logged.casefold()  # the waits were logged, so the path ran
    for secret in ("4711", "4699", "471", "98765", "secret", "Client Project X", "Anna Test"):
        assert secret not in logged


# Spec 017, `read_replies` (rows b, g, k of tech spec 4.2).


def thread(*, forward_from: ChatInfo, sent_by: ChatInfo) -> list[MessageInfo]:
    """Messages 6 to 1 of Client Project X, newest first: 4, 5 and 6 reply to 3 (4 is a forward,
    5 is by `sent_by`); 2 is by `sent_by` and 1 replies to nothing."""
    return [
        line(6, "plain reply", reply_to=3),
        line(5, "by them", sender=sent_by, reply_to=3),
        line(
            4,
            "fwd",
            forward=f"forwarded from {forward_from.name}",
            forward_source=forward_from,
            reply_to=3,
        ),
        line(3, "the question"),
        line(2, "header by them", sender=sent_by),
        line(1, "first"),
    ]


async def test_replies_refuse_excluded_chat(tmp_path: Path) -> None:
    """Row b: an excluded chat is refused, also with message 0 and a bad paging number."""
    fake = world(ANNA, CLIENT_X)
    server = serve(fake, lists(tmp_path, excluded=f"{CLIENT_X.chat_id} Client Project X\n"))
    for args in ({"message": 1}, {"message": 0}, {"message": 3, "before_message": 1}):
        answer = await call(server, "read_replies", chat=CLIENT_X.chat_id, **args)
        assert answer == (True, CHAT_EXCLUDED)
    assert reader_chats(fake) == []


async def test_replies_refuse_closed_chat(tmp_path: Path) -> None:
    """Row b: a chat that appeared after the review day is refused in review mode."""
    fake = world(ANNA, CLIENT_X)
    server = serve(fake, lists(tmp_path, opened=REVIEW))
    assert reads_ok(await read(server, ANNA), ANNA)
    fake.add_chat(NEW_Y)
    for args in ({"message": 1}, {"message": 0}, {"message": 3, "before_message": 1}):
        answer = await call(server, "read_replies", chat=NEW_Y.chat_id, **args)
        assert answer == (True, CHAT_NOT_OPEN)
    assert reader_chats(fake) == []
    ok = await call(server, "read_replies", chat=CLIENT_X.chat_id, message=1)
    assert ok == (False, "No replies to this message.")


async def hidden_scene(tmp_path: Path, scene: str) -> tuple[object, object]:
    if scene == "excluded":
        fake = world(ANNA, CLIENT_X, HIDDEN_PERSON)
        source, person = HIDDEN_PERSON, HIDDEN_PERSON
        server = serve(fake, lists(tmp_path, excluded=f"{HIDDEN_PERSON.chat_id}\n"))
    else:
        fake = world(ANNA, CLIENT_X)
        server = serve(fake, lists(tmp_path, opened=REVIEW))
        assert reads_ok(await read(server, ANNA), ANNA)
        fake.add_chat(NEW_Y)
        fake.add_chat(NEW_PERSON)
        source, person = NEW_Y, NEW_PERSON
    fake.messages[CLIENT_X.chat_id] = thread(forward_from=source, sent_by=person)
    return fake, server


def no_names(text: str) -> None:
    assert "New Client Y" not in text and "Hidden Test" not in text
    assert "hidden_test" not in text and "new_client_y" not in text


@pytest.mark.parametrize("scene", ["excluded", "closed"])
async def test_replies_hide_excluded_and_closed_names(tmp_path: Path, scene: str) -> None:
    """Row g (replies): a forward from and a reply by an excluded or closed source read as the
    hidden-name texts."""
    _, server = await hidden_scene(tmp_path, scene)
    is_error, text = await call(server, "read_replies", chat=CLIENT_X.chat_id, message=3)
    assert not is_error, text
    no_names(text)
    assert HIDDEN_FORWARD in text.split("\n")
    number_five = next(ln for ln in text.split("\n") if ln.startswith("#5  "))
    assert number_five.endswith(f"  {HIDDEN_SENDER}")
    assert "  by them" in text


@pytest.mark.parametrize("scene", ["excluded", "closed"])
async def test_replies_header_hides_names(tmp_path: Path, scene: str) -> None:
    """Row g (header): the answered message by an excluded or closed person reads as
    "a hidden sender" in the header block."""
    fake, server = await hidden_scene(tmp_path, scene)
    person = HIDDEN_PERSON if scene == "excluded" else NEW_PERSON
    fake.messages[CLIENT_X.chat_id].insert(  # type: ignore[attr-defined]
        0, line(7, "answer to the header", reply_to=2)
    )
    is_error, text = await call(server, "read_replies", chat=CLIENT_X.chat_id, message=2)
    assert not is_error, text
    assert person.name not in text and str(person.username) not in text
    no_names(text)
    lines = text.split("\n")
    assert lines[2] == "Replies to message 2"
    assert lines[3].startswith("#2  ") and lines[3].endswith(f"  {HIDDEN_SENDER}")
    assert "  header by them" in text


async def test_replies_log_no_numbers(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Row k (replies path): replies with a Telegram wait on each request kind, a paging
    refusal and a missing message log no chat number, message number, name or text."""
    caplog.set_level(logging.DEBUG)
    chat = ChatInfo(-98765, ChatKind.GROUP, "Client Project X", None, False)
    fake = world(ANNA, chat)
    fake.messages[chat.chat_id] = [
        line(n, f"secret {n}", reply_to=4711 if n > 4711 else None) for n in range(4720, 4700, -1)
    ]
    fake.sequences["messages_up_to"] = [FloodWait(3), None]
    fake.sequences["messages_after"] = [FloodWait(3), None]
    server = serve(fake, lists(tmp_path))
    is_error, text = await call(server, "read_replies", chat=chat.chat_id, message=4711, limit=2)
    assert not is_error and "Replies to message 4711" in text
    paged = await call(server, "read_replies", chat=chat.chat_id, message=4711, before_message=4712)
    assert paged[0] is False
    not_reply = await call(
        server, "read_replies", chat=chat.chat_id, message=4711, before_message=4705
    )
    assert not_reply[0]
    missing = await call(server, "read_replies", chat=chat.chat_id, message=4699)
    assert missing[0]
    logged = "\n".join(f"{r.name} {r.getMessage()} {r.exc_text or ''}" for r in caplog.records)
    assert "wait" in logged.casefold()
    for secret in ("4711", "4699", "471", "98765", "secret", "Client Project X", "Anna Test"):
        assert secret not in logged
