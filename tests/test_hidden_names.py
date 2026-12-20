"""Spec 005: names of excluded chats in forward lines (helper and the four message actions)."""

import datetime
from dataclasses import replace
from pathlib import Path

import pytest
from fakes import FakeTelegram

from tg_reader import access, formatting, secrets_store, service
from tg_reader.access import Access, FolderRule
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import (
    HIDDEN_FORWARD,
    HIDDEN_SENDER,
    ChatInfo,
    ChatKind,
    GlobalPage,
    Hit,
    MessageInfo,
    PostHit,
    PostsCursor,
    PostsPage,
    SearchCursor,
)
from tg_reader.waits import FloodWaiter

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")
WHEN = datetime.datetime(2026, 11, 20, 14, 5, tzinfo=datetime.UTC)
HOME = ChatInfo(-1, ChatKind.GROUP, "Test Home", None, False)
NEWS = ChatInfo(-1001000000020, ChatKind.CHANNEL, "Test News", "test_news", False)
SECRET_GROUP = ChatInfo(-777, ChatKind.GROUP, "Test Secret Group", None, False)
BARE_SECRET = ChatInfo(-777, ChatKind.GROUP, "", None, False)
PERSON = ChatInfo(77, ChatKind.PERSON, "", None, False)
OWNED = "Test Secret Group"


@pytest.fixture(autouse=True)
def signed_in() -> None:
    secrets_store.save(CREDS)


async def no_sleep(_: float) -> None:
    return None


def waiter() -> FloodWaiter:
    return FloodWaiter(no_sleep)


def list_file(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "list.txt"
    path.write_text(text, encoding="utf-8")
    return path


def forwarded(msg_id: int, source: ChatInfo | None, line: str | None) -> MessageInfo:
    return MessageInfo(
        msg_id, WHEN, "Test Sender", None, f"golden {msg_id}", forward=line, forward_source=source
    )


def acc(text: str = "-777 Test\n", rules: list[FolderRule] | None = None) -> Access:
    return Access(access.parse(text), rules or [])


# --- helper --------------------------------------------------------------------


def test_number_only_source_with_unknown_line_is_hidden() -> None:
    msg = forwarded(1, BARE_SECRET, "forwarded from (unknown)")
    (out,) = service.hide_excluded_names(acc(), {}, HOME.chat_id, [msg])
    assert out.forward == HIDDEN_FORWARD


def test_allowed_source_keeps_the_same_object() -> None:
    allowed = forwarded(
        1, ChatInfo(-8, ChatKind.GROUP, "", None, False), "forwarded from Test Open"
    )
    plain = forwarded(2, None, None)
    out = service.hide_excluded_names(acc(), {}, HOME.chat_id, [allowed, plain])
    assert out[0] is allowed
    assert out[1] is plain


def test_dialog_pass_chat_is_used_when_the_number_is_known() -> None:
    # The bare source says PERSON; the dialog pass knows the chat is a group in a "Groups" folder.
    known = ChatInfo(55, ChatKind.GROUP, "Test Known", None, False)
    bare = ChatInfo(55, ChatKind.PERSON, "", None, False)
    access_ = acc("folder: G\n", [FolderRule("G", groups=True)])
    msg = forwarded(1, bare, "forwarded from Test Known")
    (out,) = service.hide_excluded_names(access_, {55: known}, HOME.chat_id, [msg])
    assert out.forward == HIDDEN_FORWARD


@pytest.mark.parametrize(
    ("rule", "hidden"),
    [(FolderRule("F", groups=True), True), (FolderRule("F", broadcasts=True), True)],
)
def test_number_only_channel_hides_if_channel_or_supergroup_reading_hides(
    rule: FolderRule, hidden: bool
) -> None:
    source = ChatInfo(-1001000000099, ChatKind.CHANNEL, "", None, False, kind_known=False)
    msg = forwarded(1, source, "forwarded from (unknown)")
    (out,) = service.hide_excluded_names(acc("folder: F\n", [rule]), {}, HOME.chat_id, [msg])
    assert (out.forward == HIDDEN_FORWARD) is hidden


def test_number_only_channel_in_no_listed_folder_stays_named() -> None:
    source = ChatInfo(-1001000000099, ChatKind.CHANNEL, "", None, False)
    msg = forwarded(1, source, "forwarded from Test Chan")
    (out,) = service.hide_excluded_names(acc("", []), {}, HOME.chat_id, [msg])
    assert out is msg


def test_person_under_contacts_folder_keeps_the_name() -> None:
    msg = forwarded(1, PERSON, "forwarded from Test Person")
    access_ = acc("folder: C\n", [FolderRule("C", contacts=True)])
    (out,) = service.hide_excluded_names(access_, {}, HOME.chat_id, [msg])
    assert out is msg


# --- actions -------------------------------------------------------------------


def assert_gone(text: str) -> None:
    assert OWNED not in text
    assert "777" not in text


async def test_read_messages_hides_a_forward_from_an_excluded_group(tmp_path: Path) -> None:
    fake = FakeTelegram()
    fake.dialogs = [HOME, SECRET_GROUP]
    fake.messages[HOME.chat_id] = [forwarded(1, BARE_SECRET, f"forwarded from {OWNED}")]
    result = await service.read_messages(
        HOME.chat_id, 20, None, None, None, lambda _c: fake, waiter(),
        list_file(tmp_path, "-777 Test\n"),
    )  # fmt: skip
    (msg,) = result.page.messages
    assert msg.forward == HIDDEN_FORWARD
    assert_gone(formatting.read_messages_text(result))


async def test_search_chat_hides_a_forward_from_an_excluded_group(tmp_path: Path) -> None:
    fake = FakeTelegram()
    fake.dialogs = [HOME, SECRET_GROUP]
    fake.messages[HOME.chat_id] = [forwarded(1, BARE_SECRET, f"forwarded from {OWNED}")]
    result = await service.search_chat(
        HOME.chat_id, "golden", 20, lambda _c: fake, waiter(), list_file(tmp_path, "-777 Test\n")
    )
    (msg,) = result.page.messages
    assert msg.forward == HIDDEN_FORWARD
    assert_gone(formatting.search_chat_text(result))


async def test_search_all_chats_hides_a_forward_from_an_excluded_group(tmp_path: Path) -> None:
    fake = FakeTelegram()
    fake.dialogs = [HOME, SECRET_GROUP]
    msg = forwarded(1, BARE_SECRET, f"forwarded from {OWNED}")
    fake.global_pages[None] = GlobalPage(
        (Hit(HOME.chat_id, WHEN, msg),), SearchCursor(1, None, 1), True
    )
    result = await service.search_all_chats(
        "golden", 20, lambda _c: fake, waiter(), list_file(tmp_path, "-777 Test\n")
    )
    (shown,) = result.shown
    assert shown.message.forward == HIDDEN_FORWARD
    assert_gone(formatting.search_all_text(result))


async def posts(tmp_path: Path, source: ChatInfo, line: str, text: str, rules: list[FolderRule]):  # type: ignore[no-untyped-def]
    fake = FakeTelegram()
    fake.dialogs = [HOME, SECRET_GROUP]
    fake.folders = rules
    msg = forwarded(1, source, line)
    fake.posts_pages[None] = PostsPage((PostHit(NEWS, WHEN, msg),), PostsCursor(1, None, 1), True)
    result = await service.search_public_posts(
        "#golden", 20, lambda _c: fake, waiter(), list_file(tmp_path, text)
    )
    return result


async def test_search_public_posts_hides_a_forward_from_an_excluded_group(tmp_path: Path) -> None:
    result = await posts(tmp_path, BARE_SECRET, f"forwarded from {OWNED}", "-777 Test\n", [])
    (shown,) = result.shown
    assert shown.message.forward == HIDDEN_FORWARD
    assert_gone(formatting.search_public_posts_text(result))


async def test_public_post_forwarded_from_a_person_under_contacts_keeps_the_name(
    tmp_path: Path,
) -> None:
    result = await posts(
        tmp_path,
        PERSON,
        "forwarded from Test Person",
        "folder: Contacts\n",
        [FolderRule("Contacts", contacts=True)],
    )
    (shown,) = result.shown
    assert shown.message.forward == "forwarded from Test Person"


# --- sender part -----------------------------------------------------------------


def sent(
    sender: ChatInfo | None, name: str = "Test Poster", username: str | None = "test_poster"
) -> MessageInfo:
    return MessageInfo(1, WHEN, name, username, "golden 1", sender_source=sender)


def hide_sender(message: MessageInfo, access_: Access | None = None, chat_id: int = 5):  # type: ignore[no-untyped-def]
    (out,) = service.hide_excluded_names(access_ or acc(), {}, chat_id, [message])
    return out


def test_excluded_person_by_number_is_hidden() -> None:
    out = hide_sender(sent(ChatInfo(77, ChatKind.PERSON, "", None, False)), acc("77 Test\n"))
    assert (out.sender_name, out.sender_username) == (HIDDEN_SENDER, None)


def test_excluded_person_by_folder_listing_is_hidden() -> None:
    rule = FolderRule("F", included_ids=frozenset({77}))
    out = hide_sender(sent(PERSON), acc("folder: F\n", [rule]))
    assert (out.sender_name, out.sender_username) == (HIDDEN_SENDER, None)


def test_person_under_contacts_folder_stays_named() -> None:
    message = sent(PERSON)
    out = hide_sender(message, acc("folder: C\n", [FolderRule("C", contacts=True)]))
    assert out is message


def test_excluded_channel_with_signature_becomes_a_hidden_sender() -> None:
    channel = ChatInfo(-777, ChatKind.CHANNEL, "", None, False)
    out = hide_sender(sent(channel, name="Test Signature", username=None))
    assert out.sender_name == HIDDEN_SENDER
    assert "Signature" not in out.sender_name


def test_auto_forward_from_excluded_linked_channel_hides_both_lines() -> None:
    channel = ChatInfo(-777, ChatKind.CHANNEL, "", None, False)
    message = replace(
        sent(channel, name="Test Secret Group"),
        forward="forwarded from Test Secret Group",
        forward_source=channel,
    )
    out = hide_sender(message)
    assert out.forward == HIDDEN_FORWARD
    assert out.sender_name == HIDDEN_SENDER


def test_senders_own_chat_is_never_hidden() -> None:
    # A channel's own post, an anonymous admin (sender is the group) and a public post's channel.
    message = sent(SECRET_GROUP, name="Test Secret Group")
    assert hide_sender(message, chat_id=SECRET_GROUP.chat_id) is message


def test_the_owner_is_never_hidden() -> None:
    message = sent(ChatInfo(9, ChatKind.SAVED_MESSAGES, "", None, False))
    assert hide_sender(message, acc("9 Test\n")) is message


def test_allowed_sender_is_unchanged() -> None:
    message = sent(ChatInfo(-1001000000050, ChatKind.CHANNEL, "", None, False), name="Test Sig")
    assert hide_sender(message) is message


def test_broken_list_hides_the_sender() -> None:
    broken = Access(access.parse("not a valid line\n"), [])
    out = hide_sender(sent(PERSON), broken)
    assert out.sender_name == HIDDEN_SENDER


async def test_read_messages_hides_an_excluded_sender(tmp_path: Path) -> None:
    fake = FakeTelegram()
    fake.dialogs = [HOME, SECRET_GROUP]
    fake.messages[HOME.chat_id] = [sent(BARE_SECRET, name=OWNED)]
    result = await service.read_messages(
        HOME.chat_id, 20, None, None, None, lambda _c: fake, waiter(),
        list_file(tmp_path, "-777 Test\n"),
    )  # fmt: skip
    (msg,) = result.page.messages
    assert msg.sender_name == HIDDEN_SENDER
    assert_gone(formatting.read_messages_text(result))


async def test_search_all_chats_keeps_a_channels_own_post(tmp_path: Path) -> None:
    fake = FakeTelegram()
    fake.dialogs = [HOME, NEWS]
    msg = sent(NEWS, name="Test News")
    fake.global_pages[None] = GlobalPage(
        (Hit(NEWS.chat_id, WHEN, msg),), SearchCursor(1, None, 1), True
    )
    result = await service.search_all_chats(
        "golden", 20, lambda _c: fake, waiter(), list_file(tmp_path, "-777 Test\n")
    )
    (shown,) = result.shown
    assert shown.message.sender_name == "Test News"


# --- review fixes ----------------------------------------------------------------


def test_sender_literally_named_a_hidden_sender_loses_the_username() -> None:
    message = sent(PERSON, name=HIDDEN_SENDER, username="ivan_client")
    out = hide_sender(message, acc("77 Test\n"))
    assert (out.sender_name, out.sender_username) == (HIDDEN_SENDER, None)
    assert "ivan_client" not in formatting.message_block(out).splitlines()[0]


GROUPS_ONLY = [FolderRule("F", groups=True)]
CHANNELS_ONLY = [FolderRule("F", broadcasts=True)]


def test_loaded_broadcast_channel_not_in_the_dialog_pass_keeps_its_name() -> None:
    # Known to be a broadcast channel (kind_known default True): "Groups" must not hide it.
    channel = ChatInfo(-1001000000099, ChatKind.CHANNEL, "", None, False)
    message = replace(
        sent(channel, name="Test Chan"), forward="forwarded from Test Chan", forward_source=channel
    )
    out = hide_sender(message, acc("folder: F\n", GROUPS_ONLY))
    assert out is message


def test_number_only_channel_under_a_groups_folder_still_hides() -> None:
    channel = ChatInfo(-1001000000099, ChatKind.CHANNEL, "", None, False, kind_known=False)
    message = replace(
        sent(channel, name="Test Chan"), forward="forwarded from Test Chan", forward_source=channel
    )
    out = hide_sender(message, acc("folder: F\n", GROUPS_ONLY))
    assert (out.forward, out.sender_name) == (HIDDEN_FORWARD, HIDDEN_SENDER)


async def test_public_post_keeps_its_own_channel_signature_under_a_groups_folder(
    tmp_path: Path,
) -> None:
    # The post's channel is not in the dialog pass and its kind is only a guess (number only).
    own = ChatInfo(NEWS.chat_id, ChatKind.CHANNEL, "", None, False, kind_known=False)
    fake = FakeTelegram()
    fake.dialogs = [HOME]
    fake.folders = GROUPS_ONLY
    msg = sent(own, name="Test News", username=None)
    fake.posts_pages[None] = PostsPage((PostHit(NEWS, WHEN, msg),), PostsCursor(1, None, 1), True)
    result = await service.search_public_posts(
        "#golden", 20, lambda _c: fake, waiter(), list_file(tmp_path, "folder: F\n")
    )
    (shown,) = result.shown
    assert shown.message.sender_name == "Test News"


async def test_read_messages_by_name_keeps_the_own_post_of_an_unjoined_channel(
    tmp_path: Path,
) -> None:
    unjoined = replace(NEWS, joined=False)
    own = ChatInfo(NEWS.chat_id, ChatKind.CHANNEL, "", None, False, kind_known=False)
    fake = FakeTelegram()
    fake.dialogs = [HOME]
    fake.folders = GROUPS_ONLY
    fake.public["test_news"] = unjoined
    fake.messages[NEWS.chat_id] = [sent(own, name="Test News", username=None)]
    result = await service.read_messages(
        "@test_news", 20, None, None, None, lambda _c: fake, waiter(),
        list_file(tmp_path, "folder: F\n"),
    )  # fmt: skip
    (msg,) = result.page.messages
    assert msg.sender_name == "Test News"


async def test_read_messages_uses_the_dialog_pass_kind_for_a_joined_supergroup(
    tmp_path: Path,
) -> None:
    # The forward knows only the number (kind CHANNEL); the dialog pass knows a supergroup,
    # which a "Channels" folder does not list.
    joined = ChatInfo(-1001000000040, ChatKind.SUPERGROUP, "Test Super", None, False)
    bare = ChatInfo(joined.chat_id, ChatKind.CHANNEL, "", None, False, kind_known=False)
    fake = FakeTelegram()
    fake.dialogs = [HOME, joined]
    fake.folders = CHANNELS_ONLY
    fake.messages[HOME.chat_id] = [forwarded(1, bare, "forwarded from Test Super")]
    result = await service.read_messages(
        HOME.chat_id, 20, None, None, None, lambda _c: fake, waiter(),
        list_file(tmp_path, "folder: F\n"),
    )  # fmt: skip
    (msg,) = result.page.messages
    assert msg.forward == "forwarded from Test Super"
