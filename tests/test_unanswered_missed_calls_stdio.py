"""Spec 025 (2.2) over real stdio: missed calls are marked in the unanswered list."""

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


def _pump(stream: object, sink: queue.Queue[str | None]) -> None:
    for line in stream:  # type: ignore[attr-defined]
        sink.put(line)
    sink.put(None)


def _ask_unanswered() -> tuple[str, str]:
    """Return the answers to `unanswered_chats` with no limits and with 48 hours."""
    env = {
        **os.environ,
        "PYTHONPATH": str(SCRIPT.parent),
        "PYTHONUNBUFFERED": "1",
        "TG_FAKE_UNANSWERED_SCENE": "1",
        "TG_FAKE_MISSED_CALLS_ONLY": "1",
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
        for call_id, arguments in (
            (2, {}),
            (3, {"min_waiting_hours": 48}),
        ):
            params = {"name": "unanswered_chats", "arguments": arguments}
            send({"jsonrpc": "2.0", "id": call_id, "method": "tools/call", "params": params})
        deadline = time.monotonic() + DEADLINE
        while len(replies) < 2 and time.monotonic() < deadline:
            try:
                line = out_lines.get(timeout=0.2)
            except queue.Empty:
                continue
            assert line is not None, "server exited early"
            message = json.loads(line)
            if message.get("id") in (2, 3):
                replies[message["id"]] = message["result"]["content"][0]["text"]
        assert len(replies) == 2, f"got {replies!r}"
    finally:
        proc.kill()
        proc.wait(timeout=5)
    return replies[2], replies[3]


def test_missed_calls_are_marked_and_the_answered_call_is_not_listed() -> None:
    everything, after_48_hours = _ask_unanswered()
    lines = everything.splitlines()
    dmitri = next(line for line in lines if "Dmitri Test" in line)
    assert re.fullmatch(
        r"2004  Dmitri Test  last \d{4}-\d\d-\d\d \d\d:\d\d  waiting 7 hours, missed call", dmitri
    ), dmitri
    ivan = next(line for line in lines if "Ivan Client" in line)
    assert ivan.endswith(", missed video call"), ivan
    olga = next(line for line in lines if "Olga Partner" in line)
    assert olga.endswith("missed call, muted, archived"), olga
    assert "Frank Test" not in everything
    assert after_48_hours == "No unanswered chats with these limits."
