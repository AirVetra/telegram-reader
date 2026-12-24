"""Spec 036: the differences between systems (`platforms.py`), checked on any system by
replacing `platforms.system`."""

from pathlib import Path

import pytest

from tg_reader import platforms
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.reader import connect_client


def use(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setattr(platforms, "system", lambda: name)


@pytest.mark.parametrize(
    ("sys_platform", "name"),
    [("darwin", "macos"), ("win32", "windows"), ("linux", "linux"), ("freebsd14", "linux")],
)
def test_system_name(monkeypatch: pytest.MonkeyPatch, sys_platform: str, name: str) -> None:
    monkeypatch.setattr(platforms.sys, "platform", sys_platform)
    assert platforms.system() == name


def test_log_folder_per_system(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "elsewhere"))  # ignored on purpose
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    use(monkeypatch, "macos")
    assert platforms.log_folder() == tmp_path / "Library" / "Logs" / "tg-reader"
    use(monkeypatch, "windows")
    assert platforms.log_folder() == tmp_path / "local" / "tg-reader" / "Logs"
    monkeypatch.setenv("LOCALAPPDATA", "")
    assert platforms.log_folder() == tmp_path / "AppData" / "Local" / "tg-reader" / "Logs"
    use(monkeypatch, "linux")
    assert platforms.log_folder() == tmp_path / ".local" / "state" / "tg-reader"


def test_device_name_and_version_per_system(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platforms.platform, "mac_ver", lambda: ("26.1", ("", "", ""), ""))
    monkeypatch.setattr(platforms.platform, "release", lambda: "11")
    use(monkeypatch, "macos")
    assert (platforms.device_model(), platforms.system_version()) == ("Mac", "26.1")
    use(monkeypatch, "windows")
    assert (platforms.device_model(), platforms.system_version()) == ("Windows PC", "11")
    use(monkeypatch, "linux")
    assert (platforms.device_model(), platforms.system_version()) == ("Linux PC", "11")


@pytest.mark.parametrize(
    ("name", "store", "computer"),
    [
        ("macos", "Keychain", "this Mac"),
        ("windows", "Credential Manager", "this computer"),
        ("linux", "keyring", "this computer"),
    ],
)
def test_words_per_system(
    monkeypatch: pytest.MonkeyPatch, name: str, store: str, computer: str
) -> None:
    use(monkeypatch, name)
    assert (platforms.store_name(), platforms.this_computer()) == (store, computer)


def test_a_lock_held_by_one_file_handle_is_busy_for_another(tmp_path: Path) -> None:
    path = tmp_path / "a.lock"
    first = platforms.open_file(path, platforms.os.O_RDWR | platforms.os.O_CREAT, 0o600)
    second = platforms.open_file(path, platforms.os.O_RDWR, 0o600)
    try:
        assert platforms.try_lock(first) is True
        assert platforms.try_lock(second) is False
        platforms.unlock(first)
        assert platforms.try_lock(second) is True
    finally:
        platforms.os.close(first)
        platforms.os.close(second)


@pytest.mark.parametrize(
    ("name", "model"), [("macos", "Mac"), ("windows", "Windows PC"), ("linux", "Linux PC")]
)
def test_telegram_is_told_the_kind_of_computer(
    monkeypatch: pytest.MonkeyPatch, name: str, model: str
) -> None:
    use(monkeypatch, name)
    reader = connect_client(Credentials(api_id=1, api_hash="h" * 32, session=""))
    client = reader._client  # type: ignore[attr-defined]
    assert client._init_request.device_model == model  # built locally; nothing is sent
