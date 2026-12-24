"""Feature-level check of spec 034: `folder_digest` as a whole, through the real server
over a fake Telegram — one call from a folder name to a summary-ready answer, a cut
answer completed by one follow-up call, and a long wait split into two calls.

@spec: 034-folder-digest
@regression

The slice tests pin one rule each; these join the rules into the journeys the owner
actually runs. Synthetic names only; every list lives in the test's temporary folder.
"""

import re
from pathlib import Path

from default_access_world import lists
from fakes import FakeTelegram
from test_folder_digest_acceptance import (
    BORIS,
    FAMILY,
    FAMILY_GROUP,
    ask,
    chat,
    in_lines,
    msg,
    serve_digest,
    world,
)

from tg_reader import secrets_store
from tg_reader.access import FolderRule
from tg_reader.errors import FloodWait
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import ChatKind

ALLOWED = {
    "connect",
    "get_me",
    "list_dialogs",
    "list_folders",
    "notify_defaults",
    "read_messages",
    "topic_titles",
    "disconnect",
}


async def test_one_call_gives_claude_a_summary_ready_answer(tmp_path: Path) -> None:
    """The whole feature in one call: every member chat of the folder in chat-number
    order, the silent chat costing no request, an excluded member leaving no trace, and
    no write request of any kind."""
    hidden = chat(77, ChatKind.PERSON, "Excluded Member Test", contact=False)
    fake = world(FAMILY, FolderRule("Work", frozenset({BORIS.chat_id, hidden.chat_id})))
    fake.folders[0] = FolderRule(
        "Family", FAMILY.included_ids | {hidden.chat_id}
    )  # the excluded chat sits inside the folder
    fake.dialogs.append(hidden)
    fake.messages[hidden.chat_id] = [msg(77, 1, 1, "excluded planted text")]
    path = lists(tmp_path, excluded=f"{hidden.chat_id}\n")

    is_error, text = await ask(serve_digest(fake, path))

    assert not is_error
    assert in_lines(text) == [
        "In: Work Forum (chat -1005)",
        "In: Trip Group Test (chat -1004), archived",
        "In: Family Group (chat -1003), muted",
        "In: Anna Test (chat 42)",
    ]
    assert "No messages in the period." in text
    assert "booked the cabin" in text and "see you at seven" in text
    assert "Excluded Member Test" not in text
    assert "excluded planted text" not in text
    assert "Not covered" not in text and "Ask again" not in text
    reads = [args[0] for name, args in fake.calls if name == "read_messages"]
    assert hidden.chat_id not in reads
    assert FAMILY_GROUP.chat_id not in reads  # silent: no request
    assert fake.write_requests == []
    assert {name for name, _ in fake.calls} <= ALLOWED


async def test_a_cut_answer_is_completed_by_one_follow_up_call(tmp_path: Path) -> None:
    """35 chats, a relative period and a message arriving between the calls: the first
    call covers 30 and names the next part; the second call with `after_chat` and the
    echoed `since` covers the rest exactly once — the period did not move and the chat
    that got a new message was not lost."""
    chats = [
        chat(100 + i, ChatKind.PERSON, f"Person {i:02d} Test", hours=18 - i * 0.5)
        for i in range(35)
    ]
    fake = FakeTelegram()
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32, session="s"))
    fake.dialogs = list(chats)
    fake.folders = [FolderRule("Family", frozenset(c.chat_id for c in chats))]
    fake.messages.update(
        {c.chat_id: [msg(c.chat_id, 1, 1, f"hi {i}")] for i, c in enumerate(chats)}
    )
    server = serve_digest(fake, lists(tmp_path))

    is_error, first = await ask(server, since_hours=24)
    assert not is_error
    assert "Not covered: 5 chats." in first
    match = re.search(
        r"Ask again with after_chat (-?\d+) and since (\S+) for the next part\.", first
    )
    assert match, first[-300:]
    after, since = int(match.group(1)), match.group(2)

    # Between the calls the last chat gets a new message: in the activity order it
    # would move above `after_chat`, and a continuation in that order would lose it.
    last = chats[-1]
    fake.messages[last.chat_id] = [
        msg(last.chat_id, 2, 0.1, "breaking news"),
        *fake.messages[last.chat_id],
    ]
    is_error, second = await ask(server, after_chat=after, since=since)

    assert not is_error
    shown = re.findall(r"\(chat (-?\d+)\)", first + second)
    assert sorted(shown, key=int) == sorted((str(c.chat_id) for c in chats), key=int)
    assert "Not covered" not in second and "Ask again" not in second
    assert "breaking news" in second  # the moved chat still shows its new message


async def test_a_long_wait_splits_the_answer_into_two_calls(tmp_path: Path) -> None:
    """A 2-minute wait on the second read: the first call answers the chats it could
    read and names the wait and the next part; after the wait the follow-up call
    covers exactly the rest — no chat twice, none lost."""
    fake = world()
    fake.sequences["read_messages"] = [None, FloodWait(120)]
    server = serve_digest(fake, lists(tmp_path))

    is_error, first = await ask(server)
    assert not is_error
    assert "In: Work Forum (chat -1005)" in first
    assert "Telegram asked the reader to wait 2 minutes, so the answer stops here." in first
    match = re.search(r"Ask again after the wait with after_chat (-?\d+) and since (\S+)\.", first)
    assert match, first[-300:]
    after, since = int(match.group(1)), match.group(2)

    is_error, second = await ask(server, after_chat=after, since=since)

    assert not is_error
    first_shown = set(re.findall(r"\(chat (-?\d+)\)", first))
    second_shown = set(re.findall(r"\(chat (-?\d+)\)", second))
    assert first_shown == {"-1005"}
    assert second_shown == {"-1004", "-1003", "42"}
    assert not (first_shown & second_shown)
    assert "booked the cabin" in second and "see you at seven" in second
