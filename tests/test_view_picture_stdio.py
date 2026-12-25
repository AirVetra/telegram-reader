"""Spec 050 over real stdio: a client gets valid image content, and macOS `sips` opens its
bytes. Fake Telegram, synthetic pictures.

@spec: 050-view-picture
"""

import base64
import os
import shutil
import subprocess
import sys
from pathlib import Path

import picture_scene as P
from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from picture_files import MARKS

SCRIPT = Path(__file__).with_name("serve_fake.py")


async def test_a_client_gets_image_content_that_opens(tmp_path: Path) -> None:
    env = {**os.environ, "PYTHONPATH": str(SCRIPT.parent), "TG_FAKE_PICTURE_SCENE": "1"}
    # `tg-reader` sets UTF-8 for its output, and this script starts without it. On Windows the
    # "…" of a log line would come in the local encoding, which pytest cannot read as UTF-8.
    env["PYTHONIOENCODING"] = "utf-8"
    server = StdioServerParameters(command=sys.executable, args=[str(SCRIPT)], env=env)
    async with Client(stdio_client(server)) as client:
        numbers = [P.PHOTO, P.PNG_FILE, P.BIG_JPEG]
        result = await client.call_tool("view_picture", {"chat": 4200, "messages": numbers})
    assert not result.is_error, result.content
    images = [b for b in result.content if b.type == "image"]
    assert [i.mime_type for i in images] == ["image/jpeg", "image/png", "image/jpeg"]
    said = []
    for index, image in enumerate(images):
        data = base64.b64decode(image.data, validate=True)
        assert not any(mark in data for mark in MARKS)
        path = tmp_path / f"{index}.{image.mime_type.partition('/')[2]}"
        path.write_bytes(data)
        if shutil.which("sips"):
            done = subprocess.run(  # noqa: S603, ASYNC221 - fixed arguments, a test
                ["sips", "-g", "format", "-g", "pixelWidth", "-g", "pixelHeight", str(path)],  # noqa: S607
                capture_output=True,
                text=True,
                check=True,
            )
            said.append(" ".join(done.stdout.split()[1:]))
            print(said[-1])
    if said:
        assert [s.split("pixelWidth: ")[1] for s in said] == [
            "320 pixelHeight: 240",  # the large file: Telegram's copy
            "40 pixelHeight: 24",
            "1280 pixelHeight: 960",
        ]
