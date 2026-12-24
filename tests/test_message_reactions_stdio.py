"""Spec 038 over real stdio: `message_reactions` on the scene `TG_FAKE_REACTIONS_SCENE` of
`tests/serve_fake.py`, with a temporary list and call-log folder. The child process uses an
in-memory keyring and the fake Telegram only.

@spec: 038-who-reacted
@regression
"""

import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).with_name("serve_fake.py")
FRIENDS = -1001000000001
CALLS = (12, 13, 99, 14)


def _run(tmp_path: Path) -> list[str]:
    """The answers to `message_reactions` for each message number of CALLS."""
    lists = tmp_path / "lists"
    lists.mkdir()
    (lists / "excluded-chats.txt").touch()
    (lists / "opened-chats.txt").touch()
    env = {
        **os.environ,
        "PYTHONPATH": str(SCRIPT.parent),
        "PYTHONUNBUFFERED": "1",
        "TG_FAKE_REACTIONS_SCENE": "1",
        "TG_FAKE_EXCLUDED_LIST": str(lists / "excluded-chats.txt"),
        "TG_FAKE_READER_LOG_DIR": str(tmp_path / "log"),
    }
    init = {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    }
    messages: list[dict[str, object]] = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": init},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
    ]
    for call_id, number in enumerate(CALLS, start=2):
        arguments = {"chat": FRIENDS, "message": number}
        params = {"name": "message_reactions", "arguments": arguments}
        messages.append({"jsonrpc": "2.0", "id": call_id, "method": "tools/call", "params": params})
    proc = subprocess.Popen(  # noqa: S603 - our own script, fixed arguments
        [sys.executable, str(SCRIPT)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        env=env,
    )
    replies: dict[int, str] = {}
    try:
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write("".join(json.dumps(m) + "\n" for m in messages))
        proc.stdin.flush()
        for line in proc.stdout:
            reply = json.loads(line)
            if reply.get("id", 0) >= 2:
                replies[reply["id"]] = reply["result"]["content"][0]["text"]
            if len(replies) == len(CALLS):
                break
    finally:
        proc.kill()
        proc.wait(timeout=5)
    return [replies[i] for i in range(2, 2 + len(CALLS))]


def test_message_reactions_over_stdio(tmp_path: Path) -> None:
    counted, none, missing, listed = _run(tmp_path)
    assert counted.splitlines()[1:] == [
        'Reactions to message #12 in "Friends":',
        "\U0001f44d: 2 reactions, including yours",
        "Telegram does not show who reacted to this message. These are only the numbers; "
        "it does not mean that nobody reacted.",
    ]
    assert none == "This message has no reactions."
    assert missing == "No message with this number in this chat."
    assert listed.splitlines()[1:] == [
        'Reactions to message #14 in "Friends":',
        "\U0001f44d: 1 reaction",
        "  Anna Test (@anna_test) 2026-12-24 10:15",
    ]
