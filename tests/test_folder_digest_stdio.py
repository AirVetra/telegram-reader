"""Spec 034 over real stdio: `folder_digest` on the scene `TG_FAKE_DIGEST_SCENE` of
`tests/serve_fake.py`, with a temporary exclusion list (an excluded folder "Work" and an
excluded topic of "Work Forum") and call-log folder. The child process uses an in-memory
keyring and the fake Telegram only.

@spec: 034-folder-digest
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
    ("folder_digest", {"folder": "Channels"}),
    ("folder_digest", {"folder": "Channels", "per_chat": 3}),
    (
        "folder_digest",
        {
            "folder": "Channels",
            "after_chat": -1302,
            "since": "2026-12-23T00:00:00+00:00",
        },
    ),
    ("folder_digest", {"folder": "Channels", "per_chat": 0}),
    ("folder_digest", {"folder": "Work"}),
    ("folder_digest", {"folder": "Nothing"}),
)


def _pump(stream: object, sink: queue.Queue[str | None]) -> None:
    for line in stream:  # type: ignore[attr-defined]
        sink.put(line)
    sink.put(None)


def _run(tmp_path: Path) -> tuple[list[str], list[str], str]:
    """The answers in the order of CALLS, the call-log lines and the fake's request record."""
    lists = tmp_path / "lists"
    lists.mkdir()
    (lists / "excluded-chats.txt").write_text(
        "topic: -1304 2 Secret\nfolder: Work\n", encoding="utf-8"
    )
    (lists / "opened-chats.txt").touch()
    log_dir = tmp_path / "log"
    record = tmp_path / "calls.txt"
    env = {
        **os.environ,
        "PYTHONPATH": str(SCRIPT.parent),
        "PYTHONUNBUFFERED": "1",
        "TG_FAKE_DIGEST_SCENE": "1",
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


def test_folder_digest_over_stdio(tmp_path: Path) -> None:
    (full, three, after, bad, work, nothing), log, seen = _run(tmp_path)

    lines = [ln for ln in full.splitlines() if ln.startswith("In: ")]
    assert lines == [
        "In: Work Forum (chat -1304)",
        "In: Muted Archived Test (chat -1303), muted, archived",
        "In: Family Group (chat -1302)",
        "In: Trip Group Test (chat -1301)",
    ]
    assert "secret topic words" not in full  # the excluded topic of the forum
    assert "agenda for monday" in full
    assert "archived hello" in full
    assert "the cabin is booked" in full and "oldest plan" in full
    assert "No messages in the period." in full  # Family Group is silent
    assert "In: Anna Test" not in full  # she is in no folder Claude may see

    assert "oldest plan" not in three  # per_chat 3 keeps the three newest messages
    assert "older plan" in three and "the cabin is booked" in three

    after_lines = [ln for ln in after.splitlines() if ln.startswith("In: ")]
    assert after_lines == ["In: Trip Group Test (chat -1301)"]
    assert "the cabin is booked" in after

    assert bad == "Ask for between 1 and 10 messages per chat."
    assert work == "Folder not found: Work."
    assert nothing == "Folder not found: Nothing."

    assert [ln.split(" | ")[1:] for ln in log] == [
        ["folder_digest", "-", "6", "ok"],
        ["folder_digest", "-", "5", "ok"],
        ["folder_digest", "-", "4", "ok"],
        ["folder_digest", "-", "0", "refused"],
        ["folder_digest", "-", "0", "refused"],
        ["folder_digest", "-", "0", "refused"],
    ]
    # Three chats are read per successful call (the silent Family Group costs no request):
    # 3 + 3 + 1 = 7 history reads, none for chat -1302.
    assert seen.count("'read_messages'") == 7
    assert not re.search(r"\('read_messages', \(-1302", seen)
    assert "'write_requests': []" in seen
    for forbidden in ("send_message", "mark", "delete", "edit"):
        assert forbidden not in seen
