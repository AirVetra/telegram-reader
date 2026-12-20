"""Hidden people, closed and excluded chats, chats not joined and one-to-one chats in the people
counts (spec 026, functional 2.2 and 2.6 for counts).

Synthetic names only. Fake Telegram, temporary lists and folders, no network. Through the real
server, so the call log is checked for the hidden person's name, @name and number as well.
"""

from pathlib import Path

from call_log_world import call, read_log
from people_world import (
    ANNA,
    BORIS,
    FRIENDS,
    FRIENDS_NUMBER,
    logged_server,
    post,
    world,
)

from tg_reader.access import FolderRule
from tg_reader.telegram.models import ChatInfo, ChatKind

IVAN = ChatInfo(5, ChatKind.PERSON, "Ivan Client", "ivan_client", False)
OLGA = ChatInfo(6, ChatKind.PERSON, "Olga Partner", None, False)
NEW_Y = ChatInfo(7, ChatKind.PERSON, "New Client Y", None, False)
CLIENT_X = ChatInfo(-1001000000002, ChatKind.GROUP, "Client Project X", None, False)
NEW_GROUP = ChatInfo(-1001000000004, ChatKind.GROUP, "New Client Y", None, False)
PUBLIC = ChatInfo(-1001000000003, ChatKind.SUPERGROUP, "Public Group", "test_public_group", False)
NOT_OPEN = "This chat is not open yet. The owner has not opened it."
EXCLUDED = "This chat is excluded by the owner, so it cannot be read."
NOT_MEMBER = "People counts and poll voters are only for chats the owner is a member of."
SECRETS = ("Ivan Client", "ivan_client", "Olga Partner", "New Client Y")


def lines_of(text: str) -> list[str]:
    return text.splitlines()


def friends(*items):  # type: ignore[no-untyped-def]
    fake = world(*items)
    fake.dialogs += [IVAN, OLGA, NEW_Y, CLIENT_X]
    return fake


def four_by_ivan() -> list:  # type: ignore[type-arg]
    return [post(i, IVAN) for i in range(10, 14)]


async def counts(server, **args):  # type: ignore[no-untyped-def]
    return await call(server, "people_counts", chat=int(FRIENDS_NUMBER), **args)


async def test_excluded_sender_has_no_named_row(tmp_path: Path) -> None:
    fake = friends(post(1), post(2), post(3), post(4, BORIS), post(5, BORIS), *four_by_ivan())
    server, folder = logged_server(fake, tmp_path, excluded="5\n")
    failed, text = await counts(server)
    assert not failed
    rows = lines_of(text)
    assert rows[1].endswith(": 9 messages counted.")
    assert "Anna Test (@anna_test): 3 | 0 | 0 | 0 | 0" in rows
    assert rows[-1] == "hidden senders: 4 | 0 | 0 | 0 | 0"
    for secret in SECRETS:
        assert secret not in text
    log = "\n".join(read_log(folder))
    assert "5" not in log.split(" | ")[2]  # the chat number only
    for secret in SECRETS:
        assert secret not in log


async def test_reply_to_a_hidden_person_is_received_on_the_hidden_row(tmp_path: Path) -> None:
    fake = friends(post(1, IVAN), post(2, BORIS, reply_to=1))
    server, _ = logged_server(fake, tmp_path, excluded="5\n")
    _, text = await counts(server)
    assert "Boris Test: 1 | 1 | 0 | 0 | 0" in text
    assert lines_of(text)[-1] == "hidden senders: 1 | 0 | 1 | 0 | 0"


async def test_hidden_senders_share_one_row(tmp_path: Path) -> None:
    items = [post(1, IVAN), post(2, IVAN), post(3, OLGA), post(4, OLGA), post(5, BORIS)]
    fake = friends(*items)
    fake.folders = [FolderRule("Work", included_ids=frozenset({OLGA.chat_id}))]
    server, folder = logged_server(fake, tmp_path, excluded="folder: Work\n5\n")
    _, text = await counts(server)
    hidden = [row for row in lines_of(text) if row.startswith("hidden senders")]
    assert hidden == ["hidden senders: 4 | 0 | 0 | 0 | 0"]
    assert "Boris Test: 1 | 0 | 0 | 0 | 0" in text
    assert len(lines_of(text)) == 5  # header, first line, columns, Boris, one hidden row
    assert read_log(folder)[0].split(" | ")[3] == "2"  # one named row plus the hidden row


async def test_replies_between_hidden_people_stay_on_the_hidden_row(tmp_path: Path) -> None:
    items = [
        post(1, IVAN),
        post(2, OLGA, reply_to=1),  # hidden to hidden: given and received on the hidden row
        post(3, IVAN, reply_to=1),  # a hidden person's reply to their own message: nowhere
        post(4, BORIS),
    ]
    fake = friends(*items)
    server, _ = logged_server(fake, tmp_path, excluded="5\n6\n")
    _, text = await counts(server)
    assert lines_of(text)[-1] == "hidden senders: 3 | 1 | 1 | 0 | 0"


async def test_closed_by_the_review_gate_is_counted_in_the_hidden_row(tmp_path: Path) -> None:
    fake = friends(post(1, ANNA), post(2, NEW_Y))
    fake.dialogs.remove(NEW_Y)
    server, _ = logged_server(fake, tmp_path, opened="mode: review\n")
    assert not (await counts(server))[0]  # the review day: New Client Y is not in the account yet
    fake.add_chat(NEW_Y)
    _, text = await counts(server)
    assert lines_of(text)[-1] == "hidden senders: 1 | 0 | 0 | 0 | 0"
    assert "New Client Y" not in text


async def test_a_folder_type_hides_nobody(tmp_path: Path) -> None:
    fake = friends(post(1, ANNA), post(2, BORIS))
    fake.folders = [FolderRule("Work", contacts=True)]
    server, _ = logged_server(fake, tmp_path, excluded="folder: Work\n")
    _, text = await counts(server)
    assert "Boris Test: 1 | 0 | 0 | 0 | 0" in text
    assert "hidden senders" not in text


async def test_25_named_and_one_hidden_senders(tmp_path: Path) -> None:
    named = [ChatInfo(100 + n, ChatKind.PERSON, f"Person {n:02d}", None, False) for n in range(25)]
    items = [post(n + 1, who) for n, who in enumerate(named)]
    # The first 20 get a second message so that the last 5 have the fewest.
    items += [post(100 + n, who) for n, who in enumerate(named[:20])]
    items += [post(200, IVAN)]
    fake = friends(*items)
    fake.dialogs += named
    server, folder = logged_server(fake, tmp_path, excluded="5\n")
    _, text = await counts(server, rows=20)
    rows = lines_of(text)
    assert rows[-2:] == ["5 more senders: 5 messages.", "hidden senders: 1 | 0 | 0 | 0 | 0"]
    assert len(rows) == 3 + 20 + 2
    assert read_log(folder)[0].split(" | ")[3] == "21"


async def test_no_hidden_row_when_nobody_is_hidden(tmp_path: Path) -> None:
    server, _ = logged_server(friends(post(1), post(2, BORIS)), tmp_path, excluded="5\n")
    _, text = await counts(server)
    assert "hidden senders" not in text


async def test_list_is_read_on_every_request(tmp_path: Path) -> None:
    fake = friends(post(1), post(2, BORIS))
    server, _ = logged_server(fake, tmp_path, excluded="")
    _, first = await counts(server)
    assert "Boris Test: 1 | 0 | 0 | 0 | 0" in first
    (tmp_path / "excluded-chats.txt").write_text(f"{BORIS.chat_id}\n", encoding="utf-8")
    _, second = await counts(server)
    assert "Boris Test" not in second
    assert lines_of(second)[-1] == "hidden senders: 1 | 0 | 0 | 0 | 0"


async def test_chat_own_sender_is_never_hidden(tmp_path: Path) -> None:
    """The chat's own sender (an anonymous admin of a group, a channel post) keeps its row, and
    so does the partner of a one-to-one chat."""
    fake = friends(post(1), post(2, FRIENDS), post(3, FRIENDS))
    fake.activity[ANNA.chat_id] = [post(5, ANNA), post(4, ANNA)]
    server, _ = logged_server(fake, tmp_path, excluded="5\n")
    _, group = await counts(server)
    assert "Friends: 2 | 0 | 0 | 0 | 0" in group
    assert "hidden senders" not in group
    _, one_to_one = await call(server, "people_counts", chat=ANNA.chat_id)
    assert "Anna Test (@anna_test): 2 | 0 | 0 | 0 | 0" in one_to_one
    assert "hidden senders" not in one_to_one


async def test_excluded_chat_is_refused(tmp_path: Path) -> None:
    fake = friends(post(1))
    fake.activity[CLIENT_X.chat_id] = [post(1)]
    server, folder = logged_server(fake, tmp_path, excluded=f"{CLIENT_X.chat_id}\n")
    assert await call(server, "people_counts", chat=CLIENT_X.chat_id) == (True, EXCLUDED)
    assert read_log(folder)[0].endswith(f"| people_counts | {CLIENT_X.chat_id} | 0 | refused")


async def test_closed_chat_is_refused(tmp_path: Path) -> None:
    fake = friends(post(1))
    server, _ = logged_server(fake, tmp_path, opened="mode: review\n")
    assert not (await counts(server))[0]
    fake.add_chat(NEW_GROUP)
    fake.activity[NEW_GROUP.chat_id] = [post(1)]
    assert await call(server, "people_counts", chat=NEW_GROUP.chat_id) == (True, NOT_OPEN)


async def test_chat_not_joined_is_refused(tmp_path: Path) -> None:
    fake = friends(post(1))
    fake.public["test_public_group"] = ChatInfo(
        PUBLIC.chat_id, PUBLIC.kind, PUBLIC.name, PUBLIC.username, False, joined=False
    )
    fake.activity[PUBLIC.chat_id] = [post(1)]
    server, folder = logged_server(fake, tmp_path)
    assert await call(server, "people_counts", chat="@test_public_group") == (True, NOT_MEMBER)
    assert read_log(folder)[0].endswith(f"| people_counts | {PUBLIC.chat_id} | 0 | refused")


async def test_one_to_one_chat_has_at_most_two_rows(tmp_path: Path) -> None:
    fake = friends()
    fake.activity[ANNA.chat_id] = [post(3, ANNA), post(2), post(1, ANNA)]
    server, _ = logged_server(fake, tmp_path)
    _, text = await call(server, "people_counts", chat=ANNA.chat_id)
    named = [row for row in lines_of(text)[3:] if "|" in row]
    assert len(named) <= 2
    assert FRIENDS.name not in text
