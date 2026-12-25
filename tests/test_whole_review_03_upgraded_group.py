"""Spec 054, finding 3: a group on the exclusion list stays closed after Telegram upgraded it.

Telegram gives an upgraded group a new chat number. The dialog pass still holds what is left
of the old group, and it names the new number.
"""

import pytest
from telethon.tl import types
from telethon.tl.custom import Message as CustomMessage
from whole_review_world import (
    Telegram,
    exclude,
    group,
    marked,
    readme_words,
    supergroup,
    text_message,
    upgraded_group,
)

from tg_reader import access, errors
from tg_reader.commands import status

OLD, NEW = 10, 20
NEW_NUMBER = marked(NEW)
LINE = "-10 Family doctor group\n"


def _upgraded(*, extra: tuple[object, ...] = ()) -> Telegram:
    new = supergroup(NEW)
    history = [text_message(2, new, "private text"), text_message(1, new, "first")]
    return Telegram([upgraded_group(OLD, NEW), new, *extra], {NEW_NUMBER: history})


async def test_the_new_number_is_closed() -> None:
    exclude(LINE)
    telegram = _upgraded()

    found = await telegram.call("find_chats", text="Family")
    read = await telegram.call("read_messages", chat=NEW_NUMBER)

    assert "Family Test" not in found
    assert "private text" not in read
    assert "excluded by the owner" in read
    # The dialog pass tells it: nothing else is asked.
    assert telegram.requests == []


async def test_a_folder_that_lists_the_old_group_closes_the_new_one() -> None:
    folder = types.DialogFilter(
        id=1,
        title=types.TextWithEntities("Medical", []),
        pinned_peers=[],
        include_peers=[types.InputPeerChat(OLD)],
        exclude_peers=[],
    )
    exclude("folder: Medical\n")
    telegram = _upgraded()
    telegram.answer = lambda request: (
        types.messages.DialogFilters(filters=[folder], tags_enabled=False)
        if type(request).__name__ == "GetDialogFiltersRequest"
        else None
    )

    assert "Family Test" not in await telegram.call("find_chats", text="Family")


async def test_the_cached_chat_list_keeps_the_new_number_closed() -> None:
    from mcp.types import TextContent
    from readable_world import CREDS, _no_sleep

    from tg_reader import secrets_store
    from tg_reader.server import build_server
    from tg_reader.telegram.reader import TelethonReader

    exclude(LINE)
    telegram = _upgraded()
    secrets_store.save(CREDS)
    server = build_server(lambda _c: TelethonReader(telegram.client), _no_sleep)

    for _ in range(2):
        result = await server.call_tool("read_messages", {"chat": NEW_NUMBER})
        block = result.content[0]
        assert isinstance(block, TextContent)
        assert "private text" not in block.text

    assert telegram.client.iter_dialogs.call_count == 2  # one pass: the main list and archive


async def test_a_new_group_that_only_says_where_it_came_from_is_closed() -> None:
    """The old group has left the chat list, and nothing was written since the upgrade: the
    last message of the supergroup still names the old number."""
    exclude(LINE)
    new = supergroup(NEW)
    first = CustomMessage(
        id=1,
        peer_id=types.PeerChannel(NEW),
        date=text_message(1, new).date,
        message="",
        action=types.MessageActionChannelMigrateFrom("Family Test", OLD),
    )
    telegram = Telegram([new], {NEW_NUMBER: [first]})
    telegram.last_messages[NEW_NUMBER] = first

    assert "Family Test" not in await telegram.call("find_chats", text="Family")


async def test_the_new_number_stays_closed_in_review_mode_without_a_line_for_it() -> None:
    """The opened list: an upgrade opens nothing. The new number is closed until the owner
    opens it, also when the old number is on the list."""
    path = access.opened_path(access.default_path())
    assert path is not None
    path.write_text("mode: review\n-10\n", encoding="utf-8")
    old = Telegram([group(OLD)])
    await old.call("find_chats", text="Family")  # the record of the review day

    read = await _upgraded().call("read_messages", chat=NEW_NUMBER)

    assert "private text" not in read
    assert "not open" in read


def test_the_readme_states_what_is_followed_and_what_is_not() -> None:
    text = readme_words()

    assert "**Upgraded groups.**" in text
    assert "add its new number" in text
    assert "`messages.getChats`, a read-only request" in text
    assert errors.UPGRADE_CHECK_FAILED in text
    assert "The opened list does not follow an upgrade" in text
    assert "closes the content of the whole new group" in text


@pytest.mark.parametrize(
    ("chats", "warned"),
    [
        ([supergroup(NEW)], True),  # the old group is gone: its new number cannot be known
        ([upgraded_group(OLD, NEW), supergroup(NEW)], False),
        ([group(OLD)], False),
    ],
)
def test_status_tells_about_a_group_number_it_cannot_follow(
    capsys: pytest.CaptureFixture[str], chats: list[object], warned: bool
) -> None:
    from readable_world import CREDS

    from tg_reader import secrets_store
    from tg_reader.telegram.reader import TelethonReader

    exclude(LINE)
    telegram = Telegram(chats)
    telegram.client.side_effect = lambda _request: _no_authorizations(telegram, _request)
    secrets_store.save(CREDS)

    assert status.run(lambda _c: TelethonReader(telegram.client)) == 0

    out = capsys.readouterr().out
    assert ("Telegram gave no new number for 1 excluded group" in out) is warned
    assert "-10" not in out


async def _no_authorizations(telegram: Telegram, request: object) -> object:
    if type(request).__name__ == "GetAuthorizationsRequest":
        return types.account.Authorizations(authorization_ttl_days=1, authorizations=[])
    return await telegram._request(request)
