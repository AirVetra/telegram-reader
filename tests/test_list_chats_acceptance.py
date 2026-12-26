"""Spec 060 over real stdio: `list_chats` in two parts, then the drafts, on the scene
`TG_FAKE_LIST_SCENE` of `tests/serve_fake.py` with a temporary exclusion list (-702)."""

import os
import re
import sys
from pathlib import Path

from mcp import StdioServerParameters
from mcp.client import Client
from mcp.client.stdio import stdio_client

SCRIPT = Path(__file__).with_name("serve_fake.py")


async def test_two_parts_then_drafts(tmp_path: Path) -> None:
    lists = tmp_path / "lists"
    lists.mkdir()
    (lists / "excluded-chats.txt").write_text("-702\n", encoding="utf-8")
    (lists / "opened-chats.txt").touch()
    log_dir = tmp_path / "log"
    env = {
        **os.environ,
        "PYTHONPATH": str(SCRIPT.parent),
        "PYTHONUNBUFFERED": "1",
        # `tg-reader` sets UTF-8 for its output, and this script starts without it. On Windows
        # the "…" of a log line would come in the local encoding, which pytest cannot read.
        "PYTHONIOENCODING": "utf-8",
        "TG_FAKE_LIST_SCENE": "1",
        "TG_FAKE_EXCLUDED_LIST": str(lists / "excluded-chats.txt"),
        "TG_FAKE_READER_LOG_DIR": str(log_dir),
    }
    server = StdioServerParameters(command=sys.executable, args=[str(SCRIPT)], env=env)
    answers: list[str] = []
    async with Client(stdio_client(server)) as client:

        async def ask(**args: object) -> str:
            result = await client.call_tool("list_chats", args)
            answers.append(result.content[0].text)  # type: ignore[union-attr]
            return answers[-1]

        first = await ask(limit=2)
        value = re.findall(r'next_part "([^"]+)"', first)
        await ask(limit=2, next_part=value[0])
        await ask(only_drafts=True, draft_text=True)

    assert "Anna Test" in answers[0] and "City News Test" in answers[0]
    assert "Family Group Test" in answers[1]
    assert "Went on from next_part" in answers[1]
    assert "Hi Anna, about Friday" in answers[2]
    assert not any("Hidden Test" in a or "zqsecret" in a for a in answers)
    logged = "".join(p.read_text(encoding="utf-8") for p in log_dir.iterdir())  # noqa: ASYNC240
    assert logged.count("list_chats | - |") == 3
    assert "Friday" not in logged
