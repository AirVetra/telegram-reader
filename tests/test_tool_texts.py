"""What each tool and each of its inputs says to Claude does not change unnoticed.

The texts are kept in `tool_texts.json`. After a change on purpose, write the file again and
read its diff:

    PYTHON_KEYRING_BACKEND=keyring.backends.null.Keyring uv run python tests/test_tool_texts.py
"""

import asyncio
import json
from pathlib import Path

from tg_reader.server import build_server

KEPT = Path(__file__).with_name("tool_texts.json")
HOW = "write the file again as the top of tests/test_tool_texts.py says, and read its diff"


async def _texts() -> dict[str, dict[str, object]]:
    def no_client(_: object) -> None:
        raise AssertionError("listing the tools must not reach Telegram")

    tools = await build_server(no_client).list_tools()  # type: ignore[arg-type]
    return {
        tool.name: {
            "description": tool.description,
            "inputs": {
                name: schema.get("description")
                for name, schema in sorted(tool.input_schema.get("properties", {}).items())
            },
        }
        for tool in sorted(tools, key=lambda tool: tool.name)
    }


async def test_the_texts_of_the_tools_are_the_kept_ones() -> None:
    now, kept = await _texts(), json.loads(KEPT.read_text(encoding="utf-8"))

    assert sorted(now) == sorted(kept), f"the tools changed: {HOW}"
    changed = [name for name in now if now[name] != kept[name]]
    assert not changed, f"changed texts of {', '.join(changed)}: {HOW}"


if __name__ == "__main__":
    KEPT.write_text(
        json.dumps(asyncio.run(_texts()), indent=1, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
