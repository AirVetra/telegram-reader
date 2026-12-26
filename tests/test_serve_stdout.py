"""`serve` over real stdio: stdout carries only MCP JSON; the flood-wait notice goes to stderr."""

import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from tg_reader import formatting

MUTED_LEFT_OUT_2 = "2 muted chats with unread messages were left out; ask to include muted chats."

SCRIPT = Path(__file__).with_name("serve_fake.py")
DEADLINE = 25.0  # seconds, for the whole exchange


def _send(proc: subprocess.Popen[str], message: dict[str, object]) -> None:
    assert proc.stdin is not None
    proc.stdin.write(json.dumps(message) + "\n")
    proc.stdin.flush()


def _pump(stream: object, sink: queue.Queue[str | None]) -> None:
    for line in stream:  # type: ignore[attr-defined]
        sink.put(line)
    sink.put(None)


def test_stdout_is_only_json_rpc_and_the_wait_notice_is_on_stderr() -> None:
    # Unbuffered, so a stray print() reaches the pipe at once instead of staying in a buffer.
    env = {**os.environ, "PYTHONPATH": str(SCRIPT.parent), "PYTHONUNBUFFERED": "1"}
    proc = subprocess.Popen(  # noqa: S603 - our own script, fixed arguments
        [sys.executable, str(SCRIPT)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    out_lines: queue.Queue[str | None] = queue.Queue()
    err_lines: queue.Queue[str | None] = queue.Queue()
    stdout, stderr = [], []
    try:
        for stream, sink in ((proc.stdout, out_lines), (proc.stderr, err_lines)):
            threading.Thread(target=_pump, args=(stream, sink), daemon=True).start()
        init = {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        }
        _send(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": init})
        _send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        _send(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        call = {"name": "find_chats", "arguments": {"text": "test"}}
        _send(proc, {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": call})
        all_call = {"name": "search_all_chats", "arguments": {"words": "test"}}
        _send(proc, {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": all_call})

        unread = {"name": "unread_chats", "arguments": {}}
        _send(proc, {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": unread})
        with_muted = {"name": "unread_chats", "arguments": {"include_muted": True}}
        _send(proc, {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": with_muted})
        by_words = {"name": "search_public_posts", "arguments": {"words": "tram line"}}
        _send(proc, {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": by_words})

        deadline = time.monotonic() + DEADLINE
        while len(stdout) < 7 and time.monotonic() < deadline:  # stdin stays open
            try:
                line = out_lines.get(timeout=0.2)
            except queue.Empty:
                continue
            assert line is not None, f"server exited early; stderr: {stderr}"
            stdout.append(line)
        assert len(stdout) == 7, f"got {stdout!r}"
    finally:
        proc.kill()
        proc.wait(timeout=5)
    while not err_lines.empty():
        line = err_lines.get_nowait()
        if line is not None:
            stderr.append(line)

    messages = [json.loads(line) for line in stdout]  # a stray print fails here
    assert all(m["jsonrpc"] == "2.0" for m in messages)
    by_id = {m["id"]: m for m in messages}

    words_result = by_id[7]["result"]  # spec 065
    assert not words_result.get("isError")
    words_text = words_result["content"][0]["text"]
    assert "a post found by words" in words_text
    assert words_text.endswith("Free word searches left today before this search: 3 of 10.")

    tools = by_id[2]["result"]["tools"]
    # changed on purpose by spec 017: the exact tool set is pinned by tests/test_server.py;
    # was an exact six-name set
    assert {t["name"] for t in tools} >= {
        "find_chats",
        "read_messages",
        "search_chat",
        "search_all_chats",
        "search_public_posts",
        "unread_chats",
    }
    # Changed on purpose by spec 046: the download of the speech model is not read only.
    assert [t["name"] for t in tools if t["annotations"]["readOnlyHint"] is not True] == [
        "voice_model_download"
    ]

    result = by_id[3]["result"]
    assert not result.get("isError")
    text = result["content"][0]["text"]
    assert text.startswith(formatting.HEADER)
    assert "Test Group 1" in text

    all_result = by_id[4]["result"]
    assert not all_result.get("isError")
    all_text = all_result["content"][0]["text"]
    assert all_text.startswith(formatting.HEADER)
    assert "In: Test Group 1 (chat -1)" in all_text
    assert "a test message" in all_text
    assert "hidden chat" not in all_text  # the hit from a chat outside the dialog list is dropped

    unread_result = by_id[5]["result"]
    assert not unread_result.get("isError")
    unread_text = unread_result["content"][0]["text"]
    assert unread_text.startswith(formatting.HEADER)
    assert "Quiet Supergroup" in unread_text
    assert "marked unread" in unread_text
    # Spec 007: muted chats (own setting or the silent default for channels) are left out.
    assert "Muted Archive Channel" not in unread_text
    assert "Default Silent Channel" not in unread_text
    assert "Unmuted Loud Channel" in unread_text
    assert not any(line.endswith("  muted") for line in unread_text.splitlines())
    assert unread_text.splitlines()[-1] == MUTED_LEFT_OUT_2

    included = by_id[6]["result"]["content"][0]["text"]
    assert "Muted Archive Channel" in included
    assert "Default Silent Channel" in included
    assert "left out" not in included

    notice = "Telegram asked to wait 1 second. Waiting"
    assert any(notice in line for line in stderr)
    assert not any(notice in line for line in stdout)


def test_search_all_chats_continues_with_before_over_stdio(tmp_path: Path) -> None:
    excluded = tmp_path / "excluded-chats.txt"
    excluded.write_text("-5 synthetic secret group\n", encoding="utf-8")
    env = {
        **os.environ,
        "PYTHONPATH": str(SCRIPT.parent),
        "PYTHONUNBUFFERED": "1",
        "TG_FAKE_EXCLUDED_LIST": str(excluded),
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
    stdout: list[str] = []

    def read_until(count: int) -> None:
        deadline = time.monotonic() + DEADLINE
        while len(stdout) < count and time.monotonic() < deadline:
            try:
                line = out_lines.get(timeout=0.2)
            except queue.Empty:
                continue
            assert line is not None, "server exited early"
            stdout.append(line)
        assert len(stdout) == count, f"got {stdout!r}"

    def search(call_id: int, arguments: dict[str, object]) -> None:
        call = {"name": "search_all_chats", "arguments": arguments}
        _send(proc, {"jsonrpc": "2.0", "id": call_id, "method": "tools/call", "params": call})

    try:
        threading.Thread(target=_pump, args=(proc.stdout, out_lines), daemon=True).start()
        init = {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        }
        _send(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": init})
        _send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        search(2, {"words": "report", "limit": 2})
        read_until(2)
        first = json.loads(stdout[1])["result"]["content"][0]["text"]
        closing = re.search(r"ask for results before (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\.$", first)
        assert closing is not None, first
        search(3, {"words": "report", "limit": 2, "before": closing.group(1)})
        read_until(3)
        unread = {"name": "unread_chats", "arguments": {}}
        _send(proc, {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": unread})
        read_until(4)
    finally:
        proc.kill()
        proc.wait(timeout=5)

    messages = [json.loads(line) for line in stdout]
    assert all(m["jsonrpc"] == "2.0" for m in messages)
    by_id = {m["id"]: m for m in messages}
    second = by_id[3]["result"]["content"][0]["text"]
    assert not by_id[2]["result"].get("isError")
    assert not by_id[3]["result"].get("isError")

    assert "Secret Group 5" not in first
    assert "chat -5" not in first
    assert "In: Test Group 1 (chat -1)" in first
    assert first.count("report 1") == 2  # two results of the limit of 2
    assert "report 17" in first
    assert "report 16" in first
    assert "report 15" not in first

    assert "Secret Group 5" not in second
    assert "report 15" in second
    assert "report 14" in second
    assert not set(re.findall(r"report \d+", first)) & set(re.findall(r"report \d+", second))

    unread_result = by_id[4]["result"]
    assert not unread_result.get("isError")
    unread_text = unread_result["content"][0]["text"]
    assert "Quiet Supergroup" in unread_text  # another unread chat is listed
    assert "Secret Group 5" not in unread_text  # the excluded chat is not
    assert not any(line.startswith("-5  ") for line in unread_text.splitlines())
    assert unread_text.splitlines()[-1] == MUTED_LEFT_OUT_2


def test_search_all_chats_type_and_period_over_stdio() -> None:
    env = {**os.environ, "PYTHONPATH": str(SCRIPT.parent), "PYTHONUNBUFFERED": "1"}
    proc = subprocess.Popen(  # noqa: S603 - our own script, fixed arguments
        [sys.executable, str(SCRIPT)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        env=env,
    )
    out_lines: queue.Queue[str | None] = queue.Queue()
    stdout: list[str] = []
    try:
        threading.Thread(target=_pump, args=(proc.stdout, out_lines), daemon=True).start()
        init = {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        }
        _send(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": init})
        _send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        for call_id, arguments in (
            (2, {"words": "dinner", "chat_type": "people", "since_hours": 24}),
            (3, {"words": "dinner", "chat_type": "People"}),
        ):
            call = {"name": "search_all_chats", "arguments": arguments}
            _send(proc, {"jsonrpc": "2.0", "id": call_id, "method": "tools/call", "params": call})
        deadline = time.monotonic() + DEADLINE
        while len(stdout) < 3 and time.monotonic() < deadline:
            try:
                line = out_lines.get(timeout=0.2)
            except queue.Empty:
                continue
            assert line is not None, "server exited early"
            stdout.append(line)
        assert len(stdout) == 3, f"got {stdout!r}"
    finally:
        proc.kill()
        proc.wait(timeout=5)

    messages = [json.loads(line) for line in stdout]
    assert all(m["jsonrpc"] == "2.0" for m in messages)
    by_id = {m["id"]: m for m in messages}

    people = by_id[2]["result"]
    assert not people.get("isError")
    text = people["content"][0]["text"]
    for shown in ("Dana Person", "Menu Bot", "Saved Messages"):
        assert shown in text
    assert text.count("In: Dana Person") == 1  # the old hit of the same person is left out
    assert "Cooks Group" not in text
    assert "Food Channel" not in text

    refused = by_id[3]["result"]
    assert refused["isError"] is True
    assert refused["content"][0]["text"] == "The type of chat must be people, groups or channels."
