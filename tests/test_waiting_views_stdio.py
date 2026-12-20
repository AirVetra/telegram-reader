"""Spec 028 over real stdio: `waiting_chats` on the scene
`TG_FAKE_WAITING_SCENE` of `tests/serve_fake.py`, with a temporary exclusion list and call-log
folder. The child process uses an in-memory keyring and the fake Telegram only.

@spec: 028-waiting-views
@regression
"""

import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

SCRIPT = Path(__file__).with_name("serve_fake.py")
DEADLINE = 25.0  # seconds, for the whole exchange
CALLS = (
    ("waiting_chats", {}),
    ("waiting_chats", {"limit": 1}),
    ("waiting_chats", {"limit": 0}),
)


def _pump(stream: object, sink: queue.Queue[str | None]) -> None:
    for line in stream:  # type: ignore[attr-defined]
        sink.put(line)
    sink.put(None)


def _run(tmp_path: Path) -> tuple[list[str], list[str], str]:
    """The answers in the order of CALLS, the call-log lines and the fake's request record."""
    lists = tmp_path / "lists"
    lists.mkdir()
    (lists / "excluded-chats.txt").write_text("4106\n-4203\n", encoding="utf-8")
    (lists / "opened-chats.txt").touch()
    log_dir = tmp_path / "log"
    record = tmp_path / "calls.txt"
    env = {
        **os.environ,
        "PYTHONPATH": str(SCRIPT.parent),
        "PYTHONUNBUFFERED": "1",
        "TG_FAKE_WAITING_SCENE": "1",
        "TG_FAKE_EXCLUDED_LIST": str(lists / "excluded-chats.txt"),
        "TG_FAKE_READER_LOG_DIR": str(log_dir),
        "TG_FAKE_CALL_LOG": str(record),
    }
    proc = subprocess.Popen(  # noqa: S603 - our own script, fixed arguments
        [sys.executable, str(SCRIPT)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        env=env,
    )
    out_lines: queue.Queue[str | None] = queue.Queue()
    replies: dict[int, str] = {}
    try:
        threading.Thread(target=_pump, args=(proc.stdout, out_lines), daemon=True).start()
        assert proc.stdin is not None

        def send(message: dict[str, object]) -> None:
            assert proc.stdin is not None
            proc.stdin.write(json.dumps(message) + "\n")
            proc.stdin.flush()

        init = {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        }
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": init})
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        for call_id, (name, arguments) in enumerate(CALLS, start=2):
            params = {"name": name, "arguments": arguments}
            send({"jsonrpc": "2.0", "id": call_id, "method": "tools/call", "params": params})
        deadline = time.monotonic() + DEADLINE
        while len(replies) < len(CALLS) and time.monotonic() < deadline:
            try:
                line = out_lines.get(timeout=0.2)
            except queue.Empty:
                continue
            assert line is not None, "server exited early"
            message = json.loads(line)
            if isinstance(message.get("id"), int) and message["id"] >= 2:
                replies[message["id"]] = message["result"]["content"][0]["text"]
        assert len(replies) == len(CALLS), f"got {replies!r}"
        proc.stdin.close()  # the server ends and writes the request record
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
    logged = "".join(p.read_text(encoding="utf-8") for p in sorted(log_dir.iterdir()))
    seen = record.read_text(encoding="utf-8")  # repr of the fake's calls (it holds datetimes)
    answers = [replies[i] for i in range(2, 2 + len(CALLS))]
    return answers, logged.splitlines(), seen


def test_waiting_overview_over_stdio(tmp_path: Path) -> None:
    (full, one, refused), log, seen = _run(tmp_path)
    time_ = r"\d{4}-\d\d-\d\d \d\d:\d\d"

    you, them = full.split("\nWaiting for them:\n")
    you_lines = you.splitlines()[2:]
    assert [ln.split("  ")[1] for ln in you_lines] == ["Clara Test", "Anna Test"]
    assert re.fullmatch(
        rf"4102  Clara Test  last {time_}  waiting 3 hours, missed call", you_lines[0]
    )
    assert re.fullmatch(rf"4101  Anna Test  last {time_}  waiting 6 hours", you_lines[1])
    assert len(them.splitlines()) == 2
    assert re.fullmatch(
        rf"4103  Boris Test  sent {time_}  waiting 17 hours  not read yet", them.splitlines()[0]
    )
    assert re.fullmatch(
        rf"4104  Eva Test  sent {time_}  waiting 30 hours  read, muted, archived",
        them.splitlines()[1],
    )
    assert one.splitlines()[-1] == "1 more chat."
    assert "Clara Test" in one and "Anna Test" not in one
    assert refused == "Ask for between 1 and 50 chats."

    everything = "\n".join((full, one))
    for hidden in (
        "Excluded Person",
        "Excluded Group",
        "Done Group",
        "Family Group",
        "Bot Test",
    ):
        assert hidden not in everything

    assert [ln.split(" | ")[1:] for ln in log] == [
        ["waiting_chats", "-", "4", "ok"],
        ["waiting_chats", "-", "2", "ok"],
        ["waiting_chats", "-", "0", "refused"],
    ]
    assert "'outbox_read_date'" not in seen
    assert seen.endswith("'write_requests': []}")
