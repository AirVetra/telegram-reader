import json
import traceback

import keyring
import keyring.backend
import keyring.errors
import pytest

from tg_reader import secrets_store
from tg_reader.errors import KeychainSaveFailed
from tg_reader.secrets_store import Credentials, UnsafeKeyringBackend

FAKE_HASH = "fake-hash-0123456789abcdef"
FAKE_SESSION = "fake-session-string-xyz"
KEY = (secrets_store.SERVICE, secrets_store.ACCOUNT)


def make() -> Credentials:
    return Credentials(api_id=12345, api_hash=FAKE_HASH, session=FAKE_SESSION)


def test_save_and_load_round_trip() -> None:
    secrets_store.save(make())
    assert secrets_store.load() == make()


def test_load_when_empty_is_none() -> None:
    assert secrets_store.load() is None


def test_delete_removes_item() -> None:
    secrets_store.save(make())
    secrets_store.delete()
    assert keyring.get_password(*KEY) is None
    assert secrets_store.load() is None


def test_delete_when_empty_is_quiet() -> None:
    secrets_store.delete()


def test_damaged_json_is_nothing_and_item_removed() -> None:
    keyring.set_password(*KEY, "{not json")
    assert secrets_store.load() is None
    assert keyring.get_password(*KEY) is None


def test_missing_key_is_nothing_and_item_removed() -> None:
    keyring.set_password(*KEY, json.dumps({"api_id": 1, "session": "s"}))
    assert secrets_store.load() is None
    assert keyring.get_password(*KEY) is None


def test_wrong_type_is_nothing() -> None:
    keyring.set_password(*KEY, json.dumps({"api_id": "1", "api_hash": "h", "session": "s"}))
    assert secrets_store.load() is None


def test_keys_only_round_trip() -> None:
    keys = make().without_session()
    secrets_store.save(keys)
    loaded = secrets_store.load()
    assert loaded == keys
    assert loaded is not None
    assert loaded.session is None
    assert loaded.with_session("s2").session == "s2"


def test_clear_session_keeps_keys_with_one_write() -> None:
    secrets_store.save(make())
    kept = secrets_store.clear_session()
    assert kept == make().without_session()
    assert secrets_store.load() == kept
    assert json.loads(keyring.get_password(*KEY) or "")["session"] is None


def test_clear_session_without_item_is_none_and_writes_nothing() -> None:
    assert secrets_store.clear_session() is None
    assert keyring.get_password(*KEY) is None


def test_clear_session_write_failure_is_keychain_save_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secrets_store.save(make())

    def boom(service: str, username: str, password: str) -> None:
        raise keyring.errors.PasswordSetError("refused")

    monkeypatch.setattr(keyring.get_keyring(), "set_password", boom)
    with pytest.raises(KeychainSaveFailed):
        secrets_store.clear_session()


def test_wrong_session_type_is_nothing_and_item_removed() -> None:
    keyring.set_password(*KEY, json.dumps({"api_id": 1, "api_hash": "h", "session": 5}))
    assert secrets_store.load() is None
    assert keyring.get_password(*KEY) is None


def test_empty_session_string_reads_as_none() -> None:
    keyring.set_password(*KEY, json.dumps({"api_id": 1, "api_hash": "h", "session": ""}))
    loaded = secrets_store.load()
    assert loaded is not None
    assert loaded.session is None


def test_missing_session_key_is_keys_only() -> None:
    keyring.set_password(*KEY, json.dumps({"api_id": 1, "api_hash": "h"}))
    loaded = secrets_store.load()
    assert loaded == Credentials(api_id=1, api_hash="h", session=None)


def test_old_three_field_json_still_loads() -> None:
    keyring.set_password(*KEY, json.dumps({"api_id": 7, "api_hash": "h", "session": "old"}))
    assert secrets_store.load() == Credentials(api_id=7, api_hash="h", session="old")


def test_repr_and_str_hide_values() -> None:
    creds = make()
    for text in (repr(creds), str(creds), f"{creds}"):
        assert FAKE_HASH not in text
        assert FAKE_SESSION not in text
        assert "12345" not in text


def test_save_failure_becomes_keychain_save_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(service: str, username: str, password: str) -> None:
        raise keyring.errors.PasswordSetError("refused")

    monkeypatch.setattr(keyring.get_keyring(), "set_password", boom)
    with pytest.raises(KeychainSaveFailed):
        secrets_store.save(make())


def test_a_store_error_text_is_not_reachable_from_the_raised_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A backend error may name paths or values; none of its text reaches the user."""
    marker = "backend-detail-that-must-not-leak"  # noqa: S105 - a canary, not a password

    def boom(*args: object) -> None:
        raise OSError(marker)

    monkeypatch.setattr(keyring.get_keyring(), "set_password", boom)
    monkeypatch.setattr(keyring.get_keyring(), "delete_password", boom)
    for call in (lambda: secrets_store.save(make()), secrets_store.delete):
        with pytest.raises(KeychainSaveFailed) as caught:
            call()
        assert marker not in "".join(traceback.format_exception(caught.value))
        exc: BaseException | None = caught.value
        while exc is not None:
            assert marker not in str(exc)
            exc = exc.__cause__ or exc.__context__


def test_backend_check_rejects_unknown_backend() -> None:
    class Other(keyring.backend.KeyringBackend):
        priority = 1  # type: ignore[assignment]

        def get_password(self, service: str, username: str) -> str | None:
            return None

        def set_password(self, service: str, username: str, password: str) -> None:
            return None

        def delete_password(self, service: str, username: str) -> None:
            return None

    keyring.set_keyring(Other())
    for call in (secrets_store.load, secrets_store.delete, lambda: secrets_store.save(make())):
        with pytest.raises(UnsafeKeyringBackend):
            call()
