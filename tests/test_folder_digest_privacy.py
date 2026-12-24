"""Privacy of `folder_digest` (spec 034, functional 2.5 and 2.6, tech spec 4.1): an
excluded chat gets no entry, no request and no count; a forward or a sender from an
excluded chat shows only "a hidden sender"; nothing is marked as read; the wait rules
of functional 2.3–2.4 hold over the real server.

@spec: 034-folder-digest
@regression
"""

from default_access_world import lists
from test_folder_digest_acceptance import (
    FAMILY,
    TRIP,
    WORK,
    ask,
    at,
    chat,
    in_lines,
    msg,
    serve_digest,
    world,
)

from tg_reader.access import FolderRule
from tg_reader.errors import FloodWait
from tg_reader.telegram.models import ChatKind, MessageInfo

HIDDEN_PERSON = 50
HIDDEN_SOURCE = -60
HIDDEN_SENDER = 61


async def test_an_excluded_chat_gets_no_entry_no_request_and_no_count(tmp_path) -> None:
    hidden = chat(HIDDEN_PERSON, ChatKind.PERSON, "Hidden Person Test", contact=False)
    fake = world(FAMILY, WORK)
    fake.dialogs.append(hidden)
    fake.folders[0] = FolderRule("Family", FAMILY.included_ids | {HIDDEN_PERSON})
    fake.messages[HIDDEN_PERSON] = [msg(HIDDEN_PERSON, 1, 1, "hidden planted text")]
    path = lists(tmp_path, excluded=f"{HIDDEN_PERSON}\n")
    is_error, text = await ask(serve_digest(fake, path))
    assert not is_error
    assert "Hidden Person Test" not in text
    assert "hidden planted text" not in text
    assert "Not covered" not in text  # an excluded chat is unknown, never counted
    reads = [args for name, args in fake.calls if name == "read_messages"]
    assert HIDDEN_PERSON not in [args[0] for args in reads]


async def test_a_forward_from_an_excluded_chat_shows_a_hidden_sender(tmp_path) -> None:
    source = chat(HIDDEN_SOURCE, ChatKind.GROUP, "Secret Source Test")
    fake = world()
    fake.dialogs.append(source)
    forwarded = MessageInfo(
        9,
        at(1),
        "Anna Test",
        None,
        "look at this",
        forward="forwarded from Secret Source Test",
        forward_source=source,
    )
    fake.messages[TRIP.chat_id] = [forwarded, *fake.messages[TRIP.chat_id]]
    is_error, text = await ask(serve_digest(fake, lists(tmp_path, excluded=f"{HIDDEN_SOURCE}\n")))
    assert not is_error
    assert "Secret Source Test" not in text
    assert "forwarded from a hidden sender" in text


async def test_a_sender_from_an_excluded_chat_shows_a_hidden_sender(tmp_path) -> None:
    person = chat(HIDDEN_SENDER, ChatKind.PERSON, "Secret Sender Test", contact=False)
    fake = world()
    fake.dialogs.append(person)
    spoken = MessageInfo(
        8, at(1), "Secret Sender Test", None, "can you call?", sender_source=person
    )
    fake.messages[TRIP.chat_id] = [spoken, *fake.messages[TRIP.chat_id]]
    is_error, text = await ask(serve_digest(fake, lists(tmp_path, excluded=f"{HIDDEN_SENDER}\n")))
    assert not is_error
    assert "Secret Sender Test" not in text
    assert "a hidden sender" in text


async def test_nothing_is_marked_as_read(tmp_path) -> None:
    fake = world()
    before = [(c.chat_id, c.unread.count if c.unread is not None else None) for c in fake.dialogs]
    is_error, _ = await ask(serve_digest(fake, lists(tmp_path)))
    assert not is_error
    after = [(c.chat_id, c.unread.count if c.unread is not None else None) for c in fake.dialogs]
    assert before == after
    assert fake.write_requests == []


async def test_a_scripted_thirty_second_wait_still_completes(tmp_path) -> None:
    fake = world()
    fake.sequences["read_messages"] = [FloodWait(30)]
    is_error, text = await ask(serve_digest(fake, lists(tmp_path)))
    assert not is_error
    assert len(in_lines(text)) == 4


async def test_a_long_wait_on_the_folder_list_is_the_usual_error(tmp_path) -> None:
    fake = world()
    fake.errors["list_folders"] = FloodWait(120)  # longer than 60 s: a long wait
    is_error, text = await ask(serve_digest(fake, lists(tmp_path)))
    assert is_error
    assert "In: " not in text
