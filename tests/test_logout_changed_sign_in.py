"""Spec 069, section 7: `logout --all` removes nothing when the stored sign-in changed
while it waited for another call."""

import pytest
from fakes import FakeTelegram
from test_connection_lock import changed_during_the_wait, no_sleep, signed_in

from tg_reader import errors, secrets_store
from tg_reader.commands import logout, uninstall
from tg_reader.secrets_store import Credentials

CHANGED = (
    "The sign-in changed while this command waited for another Telegram Reader call. "
    "Nothing was removed. Run the command again."
)


def _no_client(_: Credentials) -> FakeTelegram:
    raise AssertionError("nothing is sent to Telegram")


def test_logout_all_removes_nothing_when_the_sign_in_changed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    signed_in("OLD")
    changed_during_the_wait(monkeypatch, lambda: signed_in("NEW"))

    code = logout.run(_no_client, no_sleep, remove_keys=True)

    assert (code, capsys.readouterr().out) == (1, CHANGED + "\n")
    stored = secrets_store.load()
    assert stored is not None and stored.session == "NEW"


def test_the_sign_out_of_uninstall_does_the_same(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    signed_in("OLD")
    changed_during_the_wait(monkeypatch, lambda: signed_in("NEW"))

    assert not uninstall._sign_out(_no_client, no_sleep)

    assert capsys.readouterr().out == CHANGED + "\n"
    stored = secrets_store.load()
    assert stored is not None and stored.session == "NEW"


def test_logout_all_after_a_wait_without_a_change_removes_all(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    signed_in("OLD")
    changed_during_the_wait(monkeypatch, lambda: None)

    assert logout.run(lambda _: FakeTelegram(), no_sleep, remove_keys=True) == 0

    assert capsys.readouterr().out == errors.SIGNED_OUT_ALL + "\n"
    assert secrets_store.load() is None
