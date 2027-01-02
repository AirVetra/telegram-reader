"""The start of `serve` stays light: heavy modules load only when something first needs them.

A slow computer spends seconds on these imports, and the client gives up on a server that does
not answer `initialize` in time. Both tests run in a child process, because this process has
long loaded everything.
"""

import asyncio
import contextlib
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp.types import CallToolResult

import tg_reader
from tg_reader import connection_lock, errors, late_modules, service
from tg_reader.server import build_server

# Must not be loaded after `initialize` and `tools/list`.
NOT_AT_START = (
    "telethon",
    "PIL",
    "qrcode",
    "pypdf",
    "pypdfium2",
    "av",
    "numpy",
    "sherpa_onnx",
    "tg_reader.telegram.reader",
    "tg_reader.commands.dialogs",
    "tg_reader.commands.login",
    "tg_reader.commands.logout",
    "tg_reader.commands.status",
    "tg_reader.commands.uninstall",
)

_SERVE = """
import atexit, json, sys
atexit.register(lambda: sys.stderr.write("LOADED " + json.dumps(sorted(sys.modules)) + "\\n"))
from tg_reader.cli import main
raise SystemExit(main(["serve"]))
"""

# What is left out at the start must still load later, each in the way it is used.
_LATER = """
import importlib, inspect, sys
from tg_reader import cli, server
from tg_reader.secrets_store import Credentials

assert "telethon" not in sys.modules
factory = inspect.signature(server.build_server).parameters["client_factory"].default
client = factory(Credentials(api_id=1, api_hash="h" * 32, session=""))
assert type(client).__name__ == "TelethonReader", type(client)
assert "PIL" not in sys.modules  # Telethon does not bring `pillow` in

from tg_reader import marks, service
for data in (marks.MarkData("tag", 3, 4, 0, 5, 7), marks.MarkData("tag", 3, 4, 0)):
    cursor = service._cursor_from_mark(data)  # a next-part mark of the public post search
    assert service._mark_from_resume("tag", service.PostsResume(cursor, 0)) == data

for name in ("dialogs", "login", "logout", "status", "uninstall"):
    importlib.import_module(f"tg_reader.commands.{name}")
for name in ("pypdf", "qrcode", "tg_reader.video_stills", "tg_reader.attachment_draw"):
    importlib.import_module(name)
print("ok")
"""


def _env(folder: Path) -> dict[str, str]:
    for name in ("excluded-chats.txt", "opened-chats.txt"):
        (folder / name).write_text("# synthetic\n", encoding="utf-8")
    return {
        **os.environ,
        "HOME": str(folder),
        "USERPROFILE": str(folder),
        "LOCALAPPDATA": str(folder),
        "TG_READER_LISTS_FOLDER": str(folder),
        "TG_READER_TEST_MODE": "1",
        "TG_READER_TEST_LOCK_FOLDER": str(folder),
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
    }


_INIT = {
    "protocolVersion": "2025-06-18",
    "capabilities": {},
    "clientInfo": {"name": "test", "version": "0"},
}
INITIALIZE = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": _INIT}
INITIALIZED = {"jsonrpc": "2.0", "method": "notifications/initialized"}
TOOLS_LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}


def _serve(
    folder: Path, script: str, messages: tuple[dict[str, object], ...]
) -> tuple[list[dict], set[str], str]:
    """Send `messages` to a real `serve`, read one answer per request, then close stdin. Returns
    the answers, the modules loaded when the process ended and its standard error. The process
    waits at its end for a load that has started, so no test here waits for a time."""
    proc = subprocess.Popen(  # noqa: S603 - our own script, fixed arguments
        [sys.executable, "-c", script],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=_env(folder),
    )
    assert proc.stdin is not None and proc.stdout is not None
    try:
        for message in messages:
            proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()
        lines = [proc.stdout.readline() for message in messages if "id" in message]
        rest, errors_text = proc.communicate(timeout=60)  # closes stdin, so the server ends
    finally:
        proc.kill()
        proc.wait()
    assert all(lines), errors_text
    assert rest == ""
    assert proc.returncode == 0, errors_text
    report = next(line for line in errors_text.splitlines() if line.startswith("LOADED "))
    loaded = set(json.loads(report.removeprefix("LOADED ")))
    return [json.loads(line) for line in lines], loaded, errors_text


def test_initialize_is_answered_without_the_heavy_modules(tmp_path: Path) -> None:
    (first,), loaded, _ = _serve(tmp_path, _SERVE, (INITIALIZE,))
    assert "result" in first
    assert [name for name in NOT_AT_START if name in loaded] == []


# Not loaded by `serve` itself: commands, and what only a child process loads.
NEVER_IN_SERVE = {
    "tg_reader.__main__",
    "tg_reader.attachment_draw",
    "tg_reader.attachment_office",
    "tg_reader.commands.dialogs",
    "tg_reader.commands.login",
    "tg_reader.commands.logout",
    "tg_reader.commands.status",
    "tg_reader.commands.stored_keys",
    "tg_reader.commands.uninstall",
    "tg_reader.masking",
    "tg_reader.qr_display",
    "tg_reader.video_stills",
}


def _all_own_modules() -> set[str]:
    root = Path(tg_reader.__file__).parent
    names = (p.relative_to(root.parent).with_suffix("") for p in root.rglob("*.py"))
    return {".".join(n.parts).removesuffix(".__init__") for n in names}


@pytest.mark.parametrize("after", [INITIALIZED, TOOLS_LIST], ids=["initialized", "tools-list"])
def test_everything_of_ours_loads_right_after_the_start_without_a_tool_call(
    tmp_path: Path, after: dict[str, object]
) -> None:
    """A code upgrade during the run must not mix new modules with the old ones in memory."""
    messages = (INITIALIZE, after)
    answers, loaded, _ = _serve(tmp_path, _SERVE, messages)
    assert all("result" in answer for answer in answers)
    assert "telethon" in loaded
    assert sorted(_all_own_modules() - loaded - NEVER_IN_SERVE) == []
    assert [name for name in ("PIL", "qrcode", "pypdf", "av", "numpy") if name in loaded] == []


_BROKEN = (
    """
import sys
sys.modules["telethon"] = None  # as a missing or broken Telethon
"""
    + _SERVE
)


def test_a_failed_load_gives_a_clear_text_and_nothing_of_the_error(tmp_path: Path) -> None:
    call = {"name": "find_chats", "arguments": {"text": "x"}}
    status = {"name": "status", "arguments": {}}
    messages = (
        INITIALIZE,
        INITIALIZED,
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": call},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": status},
    )
    answers, _, errors_text = _serve(tmp_path, _BROKEN, messages)
    by_id = {answer["id"]: answer["result"] for answer in answers}
    assert by_id[3]["isError"] is True
    assert by_id[3]["content"][0]["text"] == errors.LOAD_FAILED
    assert not by_id[4].get("isError")  # `status` needs no Telegram code and still answers
    assert "ModuleNotFoundError" in errors_text  # the class, for whoever looks
    assert "import of telethon halted" not in errors_text


async def test_a_tool_waits_for_the_load_before_it_takes_a_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = threading.Event(), threading.Event()

    def slow_load() -> None:
        entered.set()
        release.wait()

    taken: list[bool] = []
    real_held = connection_lock.held

    def held() -> object:
        taken.append(release.is_set())
        return real_held()

    monkeypatch.setattr(connection_lock, "held", held)
    monkeypatch.setattr(service, "_checks_before_connecting", lambda path: (None, None, None, None))
    server = build_server(late=late_modules.LateModules(slow_load))
    try:
        call = asyncio.create_task(server.call_tool("find_chats", {"text": "x"}))
        await asyncio.to_thread(entered.wait)
        assert taken == []
    finally:
        release.set()
    with contextlib.suppress(Exception):  # what the call does then is not this test's matter
        await call
    assert taken == [True]


def test_what_the_start_leaves_out_loads_when_it_is_needed(tmp_path: Path) -> None:
    done = subprocess.run(  # noqa: S603 - our own script, fixed arguments
        [sys.executable, "-c", _LATER],
        capture_output=True,
        text=True,
        env=_env(tmp_path),
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout == "ok\n"


@pytest.mark.parametrize("turns", range(6))
async def test_calls_keep_their_order_across_the_end_of_the_load(
    turns: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A call that comes as the load ends must not run before one that waited for it. `turns` is
    how far the event loop is when the second call comes."""
    release = threading.Event()
    order: list[str] = []

    async def find_chats(text: str, *args: object) -> None:
        order.append(text)
        raise errors.Offline("synthetic")

    monkeypatch.setattr(service, "find_chats", find_chats)
    late = late_modules.LateModules(lambda: release.wait() and None)
    server = build_server(late=late)
    first = asyncio.create_task(server.call_tool("find_chats", {"text": "first"}))
    entered = asyncio.get_running_loop().create_future()
    asyncio.get_running_loop().call_soon(entered.set_result, None)
    await entered  # the first call now waits
    release.set()
    late.start().result()  # blocks this thread until the load is done
    for _ in range(turns):
        passed = asyncio.get_running_loop().create_future()
        asyncio.get_running_loop().call_soon(passed.set_result, None)
        await passed
    second = asyncio.create_task(server.call_tool("find_chats", {"text": "second"}))
    await asyncio.gather(first, second, return_exceptions=True)
    assert order == ["first", "second"]


async def test_a_load_thread_that_cannot_start_gives_the_clear_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class NoThread:
        def __init__(self, **kwargs: object) -> None:
            pass

        def start(self) -> None:
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr(late_modules, "threading", SimpleNamespace(Thread=NoThread))
    late = late_modules.LateModules()
    server = build_server(late=late)
    done = late.start()
    assert done.done() and done.result() is False  # else every tool call would wait for ever
    answer = await server.call_tool("find_chats", {"text": "x"})
    assert isinstance(answer, CallToolResult)
    assert answer.is_error
    assert [block.text for block in answer.content] == [errors.LOAD_FAILED]
