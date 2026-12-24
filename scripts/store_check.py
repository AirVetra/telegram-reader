"""Check the real secret store with the reader's own functions (spec 036, slices 6 and 11).

For CI only: the Credential Manager on Windows, the Secret Service on Linux. It uses the service
name "Telegram Reader CI check" and invented values, prints yes or no lines only, and removes
what it wrote, also after a failure.

With no argument it writes, reads, replaces and deletes. On Linux, `locked` locks the default
keyring (on a CI runner only; run it last, in a session of its own) and `none` hides the session
bus, and each sees that the reader refuses.
"""

import base64
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

SERVICE = "Telegram Reader CI check"
COPY = f"default@{SERVICE}"
ROUNDS = 20  # writes of each of the two processes that write at once
DEADLINE = 30  # seconds for a process that must not wait for a prompt
BUS = "DBUS_SESSION_BUS_ADDRESS"
API_HASH = "0123456789abcdef" * 2

type Results = list[tuple[str, bool]]


def made_up(mark: str) -> "object":
    """Values with the shape of a real sign-in; `mark` (one letter) tells them apart."""
    from tg_reader.secrets_store import Credentials

    session = "1" + base64.urlsafe_b64encode((mark * 263).encode("ascii")).decode("ascii")
    return Credentials(api_id=12345, api_hash=API_HASH, session=session)


def use_the_check_name() -> None:
    """Point the reader at the check's own item. Nothing may run before this."""
    from tg_reader import secrets_store

    secrets_store.SERVICE = SERVICE
    secrets_store._COPY = COPY


def add(results: Results, name: str, ok: bool) -> None:
    results.append((name, ok))
    print(f"{'ok  ' if ok else 'FAIL'} {name}", flush=True)


# --- the second processes --------------------------------------------------------------------


def refused_everywhere(error_name: str) -> bool:
    """True if every read and change of the store raises this store error."""
    from tg_reader import errors, secrets_store

    expected = getattr(errors, error_name)
    calls = (
        secrets_store.load,
        secrets_store.has_session,
        lambda: secrets_store.save(made_up("A")),  # type: ignore[arg-type]
        secrets_store.clear_session,
        secrets_store.delete,
    )
    for call in calls:
        try:
            call()
        except expected:
            continue
        except Exception:  # noqa: BLE001 - another error is a failed check
            return False
        return False
    return True


def run_command(name: str) -> int:
    """`login` as in a terminal where nothing may be asked; other commands as the CLI runs them."""
    from tg_reader import cli
    from tg_reader.commands import login
    from tg_reader.terminal import Terminal

    if name != "login":
        return cli.main([name])

    def nothing(*_: object) -> str:
        raise AssertionError("nothing may be asked")

    terminal = Terminal(lambda: True, lambda: True, nothing, nothing)
    return login.run(terminal, nothing)  # type: ignore[arg-type]  # no client either


def child(mode: str) -> int:
    """A second process: `read:A` checks the stored value, `write:A` saves it many times,
    `refused:<error>` expects that error from every call, `cli:<command>` runs the command."""
    from tg_reader import secrets_store

    action, mark = mode.split(":")
    if action == "refused":
        return 0 if refused_everywhere(mark) else 1
    if action == "cli":
        return run_command(mark)
    if action == "read":
        return 0 if secrets_store.load() == made_up(mark) else 1
    for _ in range(ROUNDS):
        secrets_store.save(made_up(mark))  # type: ignore[arg-type]
    return 0


def argv(mode: str) -> list[str]:
    return [sys.executable, str(Path(__file__).resolve()), mode]


def two_writers() -> bool:
    writers = [subprocess.Popen(argv(f"write:{mark}")) for mark in "CD"]  # noqa: S603
    codes = [writer.wait(timeout=120) for writer in writers]
    return codes == [0, 0]


# --- Windows ---------------------------------------------------------------------------------


def entry(target: str) -> dict[str, object] | None:
    """The entry of this name in the Credential Manager, or None. Only the check's two names."""
    from win32ctypes.pywin32 import pywintypes, win32cred

    try:
        return dict(win32cred.CredRead(Type=win32cred.CRED_TYPE_GENERIC, TargetName=target))
    except pywintypes.error as exc:
        if exc.winerror == 1168:  # not found
            return None
        raise


def only_the_item() -> bool:
    return entry(SERVICE) is not None and entry(COPY) is None


def checks() -> Results:
    from tg_reader import secrets_store

    results: Results = []
    secrets_store.save(made_up("A"))  # type: ignore[arg-type]
    add(results, "write", only_the_item())
    read = subprocess.run(argv("read:A"))  # noqa: S603
    add(results, "a second process reads it", read.returncode == 0)
    secrets_store.save(made_up("B"))  # type: ignore[arg-type]
    add(results, "a second write leaves no copy", only_the_item())
    stored = entry(SERVICE)
    add(results, "persist is local machine", stored is not None and stored["Persist"] == 2)
    secrets_store.clear_session()
    creds = secrets_store.load()
    add(results, "sign-out keeps the keys only", creds is not None and creds.session is None)
    add(results, "sign-out leaves no copy", only_the_item())
    add(results, "two processes write at once", two_writers())
    stored_now = secrets_store.load()
    add(results, "one of their values is stored", stored_now in (made_up("C"), made_up("D")))
    add(results, "two writers leave no copy", only_the_item())
    secrets_store.delete()
    add(results, "delete removes both names", entry(SERVICE) is None and entry(COPY) is None)
    return results


def clean_up() -> bool:
    """Remove both names with the library itself, whatever state the checks left."""
    import keyring

    backend = keyring.get_keyring()
    for name in (COPY, SERVICE):  # the copy first: a failing one must not stop the other
        with contextlib.suppress(Exception):  # the read below says whether anything is left
            backend.delete_password(name, "default")
    return entry(SERVICE) is None and entry(COPY) is None


# --- Linux -----------------------------------------------------------------------------------


def found() -> list[str]:
    """The stored text of every item of the check's service in the default collection,
    whoever wrote it and under whichever user name."""
    import secretstorage

    with contextlib.closing(secretstorage.dbus_init()) as bus:
        items = secretstorage.Collection(bus).search_items({"service": SERVICE})
        return [item.get_secret().decode("utf-8") for item in items]


def holds(mark: str) -> bool:
    """True if the collection holds exactly one item of the check, with these values."""
    from tg_reader import secrets_store

    values = found()
    return len(values) == 1 and secrets_store._parse(values[0]) == made_up(mark)


def linux_checks() -> Results:
    from tg_reader import secrets_store

    results: Results = []
    secrets_store.save(made_up("A"))  # type: ignore[arg-type]
    add(results, "write", holds("A"))
    read = subprocess.run(argv("read:A"))  # noqa: S603
    add(results, "a second process reads it", read.returncode == 0)
    secrets_store.save(made_up("B"))  # type: ignore[arg-type]
    add(results, "a second write replaces the item", holds("B"))
    secrets_store.clear_session()
    values = found()
    add(
        results,
        "after sign-out no item holds a session",
        len(values) == 1 and json.loads(values[0])["session"] is None,
    )
    add(results, "two processes write at once", two_writers())
    add(results, "one item holds one of their values", holds("C") or holds("D"))
    secrets_store.delete()
    add(results, "after delete a search finds no item", found() == [])
    return results


def linux_clean_up() -> bool:
    import secretstorage

    with contextlib.closing(secretstorage.dbus_init()) as bus:
        for item in list(secretstorage.Collection(bus).search_items({"service": SERVICE})):
            with contextlib.suppress(Exception):  # the search below says whether any is left
                item.delete()
    return found() == []


def quietly(mode: str, env: dict[str, str]) -> subprocess.CompletedProcess[str] | None:
    """A second process that must end by itself in time; None if it was still waiting."""
    try:
        return subprocess.run(  # noqa: S603
            argv(mode), capture_output=True, text=True, timeout=DEADLINE, env=env
        )
    except subprocess.TimeoutExpired:
        return None


def served(env: dict[str, str]) -> list[str]:
    """Start `serve` as a client does and call `status` and one reading tool."""
    client = {"name": "store-check", "version": "0"}
    init = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": client}
    messages: list[dict[str, object]] = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": init},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
    ]
    for number, tool in ((2, "status"), (3, "chat_folders")):
        params = {"name": tool, "arguments": {}}
        messages.append({"jsonrpc": "2.0", "id": number, "method": "tools/call", "params": params})
    proc = subprocess.Popen(  # noqa: S603
        argv("cli:serve"), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env
    )
    timer = threading.Timer(DEADLINE, proc.kill)  # a server that waits for a prompt is stopped
    timer.start()
    texts: dict[int, str] = {}
    try:
        assert proc.stdin is not None and proc.stdout is not None  # noqa: S101 - PIPE was asked
        for message in messages:
            proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()
        for line in proc.stdout:
            answer = json.loads(line)
            if answer.get("id") in (2, 3):
                texts[answer["id"]] = answer["result"]["content"][0]["text"]
            if len(texts) == 2:
                break
    finally:
        timer.cancel()
        proc.kill()
        proc.wait(timeout=10)
    return [texts.get(2, ""), texts.get(3, "")]


def refusals(error_name: str, text: str, env: dict[str, str]) -> Results:
    """The reader's calls, `status` and `serve` all answer with the text of this error."""
    results: Results = []
    calls = quietly(f"refused:{error_name}", env)
    add(
        results,
        "every read and change is refused in time",
        calls is not None and not calls.returncode,
    )
    status = quietly("cli:status", env)
    add(
        results,
        "status prints the text",
        status is not None and (status.returncode, status.stdout) == (1, text + "\n"),
    )
    status_tool, tool = served(env)
    add(results, "serve: the status tool names the problem", text in status_tool.splitlines())
    add(results, "serve: a tool answers with the text", tool == text)
    return results


def child_env(folder: Path) -> dict[str, str]:
    """Empty list files in a temporary folder, so that `serve` starts."""
    for name in ("excluded-chats.txt", "opened-chats.txt"):
        (folder / name).touch()
    return {**os.environ, "TG_READER_LISTS_FOLDER": str(folder)}


def is_locked(*, lock: bool = False) -> bool:
    """Whether the default collection is locked; with `lock`, lock it first."""
    import secretstorage

    with contextlib.closing(secretstorage.dbus_init()) as bus:
        collection = secretstorage.get_collection_by_alias(bus, "default")
        if lock:
            collection.lock()
        return bool(collection.is_locked())


def locked_checks() -> Results:
    from tg_reader import errors

    results: Results = []
    add(results, "the keyring is locked", is_locked(lock=True))
    with tempfile.TemporaryDirectory() as tmp:
        results += refusals("StoreLocked", errors.STORE_LOCKED, child_env(Path(tmp)))
    add(results, "nothing unlocked it", is_locked())
    return results


def no_store_checks() -> Results:
    """A system without a store: no session bus, and a home of its own to look into."""
    from tg_reader import errors

    results: Results = []
    with tempfile.TemporaryDirectory() as tmp:
        home, lists = Path(tmp, "home"), Path(tmp, "lists")
        home.mkdir()
        lists.mkdir()
        env = {k: v for k, v in child_env(lists).items() if k not in (BUS, "XDG_DATA_HOME")}
        env["HOME"] = str(home)
        login = quietly("cli:login", env)
        add(
            results,
            "login is refused before any question",
            login is not None
            and (login.returncode, login.stdout) == (1, errors.NO_SAFE_STORE + "\n"),
        )
        results += refusals("NoSafeStore", errors.NO_SAFE_STORE, env)
        secrets = (API_HASH.encode(), made_up("A").session.encode())  # type: ignore[attr-defined]
        written = [
            path
            for path in home.rglob("*")
            if path.is_file() and any(secret in path.read_bytes() for secret in secrets)
        ]
        add(results, "no file holds any part of a sign-in", written == [])
    return results


# ---------------------------------------------------------------------------------------------


def report(run: object, after: object = None) -> int:
    """Run the checks, then the clean-up if there is one; 0 if all of it passed."""
    ok = False
    try:
        ok = all(passed for _, passed in run())  # type: ignore[operator]
    except Exception as exc:  # noqa: BLE001 - the class name only, never a value
        print(f"FAIL the check stopped: {type(exc).__name__}")
    finally:
        removed = True
        if after is not None:
            removed = after()  # type: ignore[operator]
            print(f"{'ok  ' if removed else 'FAIL'} nothing of the check is left")
    print(json.dumps({"passed": ok and removed}))
    return 0 if ok and removed else 1


def main() -> int:
    if os.environ.get("CI") != "true" or sys.platform not in ("win32", "linux"):
        print("The store check runs in CI on Windows and Linux only.")
        return 1
    use_the_check_name()
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if ":" in mode:
        return child(mode)
    if sys.platform == "win32":
        return report(checks, clean_up)
    if mode == "locked":
        if os.environ.get("GITHUB_ACTIONS") != "true":  # it locks the keyring of the computer
            print("The locked check runs on a CI runner only.")
            return 1
        return report(locked_checks)  # it writes nothing
    if mode == "none":
        return report(no_store_checks)  # nothing can be written
    return report(linux_checks, linux_clean_up)


if __name__ == "__main__":
    raise SystemExit(main())
