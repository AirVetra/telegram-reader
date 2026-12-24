"""No test, and no script that uses a test helper, can reach a real macOS Keychain item.

These tests prove the guards of `secrets_store`:

- in a test process every read and write of the real Keychain raises `UnsafeKeyringBackend`;
- the real Keychain refuses values that cannot be a real sign-in (`NotARealSignIn`);
- a script outside pytest that imports a test helper is a test process too.

The "real" backend here is always a subclass of the macOS backend whose methods only record the
call, so even a broken guard could not touch the real Keychain.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import keyring
import keyring.backend
import keyring.backends.kwallet
import keyring.backends.libsecret
import keyring.backends.macOS
import keyring.backends.SecretService
import keyring.backends.Windows
import pytest
from conftest import SESSION_BACKEND, MemoryKeyring
from telethon.crypto import AuthKey
from telethon.sessions import StringSession

from tg_reader import secrets_store
from tg_reader.secrets_store import Credentials, NotARealSignIn, UnsafeKeyringBackend
from tg_reader.telegram.reader import session_readable

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"
FIXTURE = Credentials(api_id=1, api_hash="h" * 32, session="s")


def valid_session() -> str:
    """A string session with the real layout (a made-up auth key; never used to connect)."""
    session = StringSession()
    session.set_dc(2, "149.154.167.51", 443)
    session.auth_key = AuthKey(bytes(range(256)))
    return str(session.save())


REAL_SHAPED = Credentials(api_id=12345, api_hash="0123456789abcdef" * 2, session=valid_session())


class RecordingMacKeyring(keyring.backends.macOS.Keyring):
    """Passes as the macOS backend but only records calls; it never touches the Keychain."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[str] = []

    def get_password(self, service: str, username: str) -> str | None:
        self.calls.append("get")
        return None

    def set_password(self, service: str, username: str, password: str) -> None:
        self.calls.append("set")

    def delete_password(self, service: str, username: str) -> None:
        self.calls.append("delete")


def test_pytest_runs_in_test_mode_with_a_memory_backend_outside_tests(
    memory_keyring: MemoryKeyring,
) -> None:
    assert secrets_store.in_test_process()
    assert os.environ[secrets_store.TEST_MODE_ENV] == "1"  # child processes inherit it
    # Outside a test function (collection, late threads) the default backend is in memory.
    assert isinstance(SESSION_BACKEND, MemoryKeyring)
    assert keyring.get_keyring() is memory_keyring


@pytest.mark.parametrize(
    "operation",
    [
        lambda: secrets_store.load(),
        lambda: secrets_store.save(REAL_SHAPED),
        lambda: secrets_store.save(FIXTURE),
        lambda: secrets_store.clear_session(),
        lambda: secrets_store.delete(),
    ],
    ids=["load", "save_real_shaped", "save_fixture", "clear_session", "delete"],
)
def test_the_real_backend_is_refused_in_a_test_for_every_operation(operation: object) -> None:
    real = RecordingMacKeyring()
    keyring.set_keyring(real)  # the autouse fixture puts the memory backend back afterwards
    assert callable(operation)
    with pytest.raises(UnsafeKeyringBackend):
        operation()
    assert real.calls == []


# Spec 036 H1: the same guard for the real stores of every system.
@pytest.mark.parametrize(
    "store",
    [
        keyring.backends.macOS.Keyring,
        keyring.backends.Windows.WinVaultKeyring,
        keyring.backends.SecretService.Keyring,
        keyring.backends.libsecret.Keyring,
        keyring.backends.kwallet.DBusKeyring,
    ],
)
def test_every_real_store_is_refused_in_a_test_even_when_accepted(
    monkeypatch: pytest.MonkeyPatch, store: type[keyring.backend.KeyringBackend]
) -> None:
    calls: list[str] = []

    class Recording(store):  # type: ignore[valid-type, misc]
        def get_password(self, service: str, username: str) -> str | None:
            calls.append("get")
            return None

    monkeypatch.setattr(secrets_store, "ALLOWED_BACKENDS", (Recording,))
    keyring.set_keyring(Recording())
    with pytest.raises(secrets_store.UnsafeKeyringBackend):
        secrets_store.load()
    assert calls == []


def test_every_test_helper_that_stores_a_sign_in_forbids_the_real_keychain() -> None:
    """A script that imports a helper outside pytest must be a test process too."""
    helpers = [
        path
        for path in sorted(TESTS.glob("*.py"))
        if not path.name.startswith("test_")
        and path.name != "conftest.py"
        and "secrets_store" in path.read_text(encoding="utf-8")
    ]
    assert {p.name for p in helpers} >= {"default_access_world.py", "readable_world.py"}
    missing = [
        p.name
        for p in helpers
        if "secrets_store.forbid_real_keychain()" not in p.read_text(encoding="utf-8")
    ]
    assert missing == []


def test_the_session_shape_check_agrees_with_telethon() -> None:
    good = valid_session()
    assert secrets_store.session_shaped(good) and session_readable(good)
    for bad in ["s", "1", "1abc", "2" + good[1:], good[:-4], "1" + "!" * 40]:
        assert not secrets_store.session_shaped(bad), bad
        assert not session_readable(bad), bad
    assert session_readable("")  # an empty session is readable, but is never stored
    assert not secrets_store.session_shaped("")


@pytest.mark.parametrize(
    ("creds", "real"),
    [
        (FIXTURE, False),
        (Credentials(api_id=1, api_hash="h" * 32), False),
        (Credentials(api_id=1, api_hash="a" * 32, session=None), False),  # one repeated char
        (Credentials(api_id=12345, api_hash="0123456789abcdef", session=None), False),  # 16
        (Credentials(api_id=12345, api_hash=REAL_SHAPED.api_hash, session="s"), False),
        (Credentials(api_id=0, api_hash=REAL_SHAPED.api_hash, session=None), False),
        (REAL_SHAPED, True),
        (REAL_SHAPED.without_session(), True),
    ],
)
def test_looks_real(creds: Credentials, real: bool) -> None:
    assert secrets_store.looks_real(creds) is real


# --- Outside pytest: a child process without pytest and without the test-mode variable ------

CHILD = """
import json, sys
import keyring, keyring.backends.macOS

class Recording(keyring.backends.macOS.Keyring):
    calls = []
    def get_password(self, service, username):
        Recording.calls.append("get")
        return None
    def set_password(self, service, username, password):
        Recording.calls.append("set")
    def delete_password(self, service, username):
        Recording.calls.append("delete")

keyring.set_keyring(Recording())
case, api_id, api_hash, session = json.loads(sys.argv[1])
from tg_reader import secrets_store
secrets_store.ALLOWED_BACKENDS = (Recording,)  # also where the Keychain is not accepted
before = {"pytest": "pytest" in sys.modules, "test_mode": secrets_store.in_test_process()}
if case == "helper":
    sys.path.insert(0, sys.argv[2])
    import default_access_world  # noqa: F401  (a dry-run script would do this)
creds = secrets_store.Credentials(api_id=api_id, api_hash=api_hash, session=session)
try:
    secrets_store.save(creds)
    outcome = "saved"
except Exception as exc:
    outcome = type(exc).__name__
print(json.dumps({"before": before, "outcome": outcome, "calls": Recording.calls}))
"""


def run_child(case: str, creds: Credentials, *, test_mode_env: bool = False) -> dict[str, object]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in {secrets_store.TEST_MODE_ENV, "PYTEST_CURRENT_TEST", "PYTHONPATH"}
    }
    env["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"  # never the real default
    if test_mode_env:
        env[secrets_store.TEST_MODE_ENV] = "1"
    args = json.dumps([case, creds.api_id, creds.api_hash, creds.session])
    done = subprocess.run(  # noqa: S603 - our own code, fixed arguments
        [sys.executable, "-c", CHILD, args, str(TESTS)],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=ROOT,
        env=env,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    result: dict[str, object] = json.loads(done.stdout.strip().splitlines()[-1])
    return result


def test_outside_pytest_the_real_keychain_refuses_the_test_values() -> None:
    result = run_child("plain", FIXTURE)
    assert result["before"] == {"pytest": False, "test_mode": False}
    assert result == {**result, "outcome": NotARealSignIn.__name__, "calls": []}


def test_outside_pytest_a_real_shaped_sign_in_is_still_saved() -> None:
    """The guard does not block the owner's own sign-in."""
    for creds in (REAL_SHAPED, REAL_SHAPED.without_session()):
        result = run_child("plain", creds)
        assert result["before"] == {"pytest": False, "test_mode": False}
        assert result["outcome"] == "saved"
        assert result["calls"] == ["set"]


def test_a_script_that_imports_a_test_helper_cannot_reach_the_real_keychain() -> None:
    result = run_child("helper", REAL_SHAPED)
    assert result["before"] == {"pytest": False, "test_mode": False}
    assert result["outcome"] == UnsafeKeyringBackend.__name__
    assert result["calls"] == []


def test_the_test_mode_variable_alone_refuses_the_real_keychain() -> None:
    result = run_child("plain", REAL_SHAPED, test_mode_env=True)
    assert result["before"] == {"pytest": False, "test_mode": True}
    assert result["outcome"] == UnsafeKeyringBackend.__name__
    assert result["calls"] == []
