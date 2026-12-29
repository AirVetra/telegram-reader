"""Start `tg-reader serve` as a client does and list its tools. No sign-in, no Telegram.

Empty list files, and every user folder, are temporary ones, so the run touches nothing of
the owner's.
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

EXPECTED_TOOLS = 39
DEADLINE = 60.0  # seconds for the whole run


def tool_names(lists: Path, home: Path) -> list[str]:
    for name in ("excluded-chats.txt", "opened-chats.txt"):
        (lists / name).touch()
    env = {
        **os.environ,
        "TG_READER_LISTS_FOLDER": str(lists),
        "TG_READER_TEST_MODE": "1",
        "TG_READER_TEST_LOCK_FOLDER": str(home),
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        "HOME": str(home),
        "USERPROFILE": str(home),
        "LOCALAPPDATA": str(home),
    }
    proc = subprocess.Popen(  # noqa: S603 - our own package, fixed arguments
        [sys.executable, "-m", "tg_reader", "serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        encoding="utf-8",
        env=env,
    )
    timer = threading.Timer(DEADLINE, proc.kill)
    timer.start()
    try:
        assert proc.stdin is not None and proc.stdout is not None  # noqa: S101 - PIPE was asked
        client = {"name": "smoke", "version": "0"}
        init = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": client}
        for message in (
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": init},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        ):
            proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()
        for line in proc.stdout:
            answer = json.loads(line)
            if answer.get("id") == 2:
                return [tool["name"] for tool in answer["result"]["tools"]]
        raise RuntimeError("the server ended without the tool list")
    finally:
        timer.cancel()
        proc.kill()
        proc.wait(timeout=10)


def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        lists, home = Path(tmp, "lists"), Path(tmp, "home")
        lists.mkdir()
        home.mkdir()
        names = tool_names(lists, home)
    print(f"tools: {len(names)}")
    return 0 if len(names) == EXPECTED_TOOLS else 1


if __name__ == "__main__":
    raise SystemExit(main())
