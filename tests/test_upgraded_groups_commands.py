"""Spec 055: `tg-reader status` and `tg-reader dialogs` with upgraded groups."""

from typing import Any

import pytest
from readable_world import CREDS
from telethon import errors as telethon_errors
from telethon.tl import types
from whole_review_world import Telegram, exclude, group, supergroup, upgraded_group

from tg_reader import errors, secrets_store
from tg_reader.commands import dialogs, status
from tg_reader.telegram.reader import TelethonReader

OLD, NEW = 10, 20


def signed_in(telegram: Telegram) -> None:
    async def request(sent: Any) -> Any:
        if type(sent).__name__ == "GetAuthorizationsRequest":
            return types.account.Authorizations(authorization_ttl_days=1, authorizations=[])
        return await telegram._request(sent)

    telegram.client.side_effect = request
    secrets_store.save(CREDS)


def run_status(telegram: Telegram, capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    signed_in(telegram)
    code = status.run(lambda _c: TelethonReader(telegram.client))
    return code, capsys.readouterr().out


@pytest.mark.parametrize(
    ("answer", "warned"),
    [
        (upgraded_group(OLD, NEW), False),
        (group(OLD), False),  # live: only not in the chat list
        (types.ChatForbidden(id=OLD, title="Family Test"), True),
        (types.ChatEmpty(id=OLD), True),
        (group(OLD, left=True), True),
        (telethon_errors.ChatIdInvalidError(None), True),
    ],
    ids=["upgraded", "live", "removed", "unknown", "left", "invalid"],
)
def test_status_warns_only_for_an_unexplained_number(
    capsys: pytest.CaptureFixture[str], answer: Any, warned: bool
) -> None:
    """AC-10."""
    exclude("-10 Family doctor group\n")
    telegram = Telegram([supergroup(NEW)])
    telegram.groups[OLD] = answer

    code, out = run_status(telegram, capsys)

    assert code == 0
    assert ("Telegram gave no new number for it" in out) is warned
    assert "-10" not in out and "Family" not in out


def test_the_warning_counts_more_than_one() -> None:
    assert errors.lost_excluded_groups(2) == (
        "Warning: 2 group numbers on the exclusion list are not in your chat list, and Telegram "
        "gave no new number for them. If such a group lives on under a new number, it is not "
        "excluded: find it with the dialogs command and add its new number."
    )


def test_status_shows_the_failed_check_instead_of_the_count(
    capsys: pytest.CaptureFixture[str],
) -> None:
    exclude("-10\n")
    telegram = Telegram([supergroup(NEW)])
    telegram.groups[OLD] = telethon_errors.ChatForbiddenError(None)

    code, out = run_status(telegram, capsys)

    assert code == 0
    assert errors.UPGRADE_CHECK_FAILED in out
    assert "Excluded chats:" not in out


@pytest.mark.parametrize("owner", [True, False], ids=["owner", "program"])
def test_dialogs_with_a_failed_check(capsys: pytest.CaptureFixture[str], owner: bool) -> None:
    exclude("-10\n-1000000000020\n")
    telegram = Telegram([supergroup(NEW, "Garden Test")])
    telegram.groups[OLD] = telethon_errors.ChatForbiddenError(None)
    signed_in(telegram)

    code = dialogs.run(lambda _c: TelethonReader(telegram.client), owner_mode=lambda: owner)

    out = capsys.readouterr().out
    assert out.startswith(errors.UPGRADE_CHECK_FAILED)
    assert code == (0 if owner else 1)
    assert ("Garden Test" in out) is owner  # a program sees no chat
    assert "  excluded" not in out  # no marks


@pytest.mark.parametrize("owner", [True, False], ids=["owner", "program"])
def test_dialogs_marks_the_upgraded_group(capsys: pytest.CaptureFixture[str], owner: bool) -> None:
    exclude("-10\n")
    telegram = Telegram([supergroup(NEW, "Garden Test")])
    telegram.groups[OLD] = upgraded_group(OLD, NEW)
    signed_in(telegram)

    assert dialogs.run(lambda _c: TelethonReader(telegram.client), owner_mode=lambda: owner) == 0

    out = capsys.readouterr().out
    assert ("Garden Test" in out) is owner
    assert ("excluded" in out) is owner


def test_status_counts_the_upgraded_group_as_excluded(capsys: pytest.CaptureFixture[str]) -> None:
    exclude("-10\n")
    telegram = Telegram([supergroup(NEW)])
    telegram.groups[OLD] = upgraded_group(OLD, NEW)

    _, out = run_status(telegram, capsys)

    assert "Excluded chats: 1 (by number: 1, by folder: 0)" in out
    assert "Warning" not in out


def removed_group_in_the_list() -> Telegram:
    """Telegram still lists the old group, as one the owner has no access to."""
    telegram = Telegram([types.ChatForbidden(id=OLD, title="Family Test"), supergroup(NEW)])
    telegram.groups[OLD] = types.ChatForbidden(id=OLD, title="Family Test")
    return telegram


def test_status_warns_for_a_removed_group_that_is_still_listed(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """AC-10."""
    exclude("-10\n")
    telegram = removed_group_in_the_list()

    _, out = run_status(telegram, capsys)

    assert telegram.asked("GetChatsRequest") == 1
    assert "Telegram gave no new number for it" in out
    assert "Excluded chats: 1 (by number: 1, by folder: 0)" in out  # counted as before


@pytest.mark.parametrize("line", ["", "-10\n"], ids=["open", "excluded"])
async def test_a_listed_removed_group_is_shown_and_hidden_as_before(line: str) -> None:
    exclude(line)
    telegram = removed_group_in_the_list()

    found = await telegram.call("find_chats", text="Family")

    assert ("-10  " in found) is (not line)
    assert telegram.asked("GetChatsRequest") == (1 if line else 0)
