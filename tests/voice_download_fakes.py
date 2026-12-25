"""Spec 046: small model files and a fetch that the tests steer. Also a child process that
downloads them, so that the tests can use a second process and stop it:

    python voice_download_fakes.py <model folder> <hold|exit|serve>

`hold` blocks in the middle of the first file until a line arrives on stdin, then finishes.
`exit` leaves `main` while the download is blocked, as a stopped server does.
`serve` is the real MCP server on stdio with this fetch, never released.
"""

import dataclasses
import hashlib
import io
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from tg_reader import voice_model

# The first file is large enough to show in the MB that the state reports.
CONTENT = {name: f"content of {name}".encode() for name in voice_model.NAMES}
CONTENT[voice_model.NAMES[0]] = b"x" * 4_000_000


def small_files() -> tuple[voice_model.ModelFile, ...]:
    return tuple(
        dataclasses.replace(
            item,
            size=len(CONTENT[item.name]),
            sha256=hashlib.sha256(CONTENT[item.name]).hexdigest(),
        )
        for item in voice_model.FILES
        if item.name in CONTENT
    )


class Gate:
    """A fetch that stops after `half` bytes of the file `at` until `release` is set."""

    def __init__(self, at: str = voice_model.NAMES[0], half: int = 3_000_000) -> None:
        self.at, self.half = at, half
        self.urls: list[str] = []
        self.blocked = threading.Event()
        self.release = threading.Event()

    @contextmanager
    def __call__(self, url: str) -> Iterator[io.BytesIO]:
        self.urls.append(url)
        name = url.rsplit("/", 1)[1]
        data = CONTENT[name]
        if name != self.at:
            yield io.BytesIO(data)
            return
        gate, stream, half = self, io.BytesIO(data), min(self.half, len(data) // 2)

        class Stream(io.BytesIO):
            def read(self, size: int | None = -1) -> bytes:
                if stream.tell() < half:
                    return stream.read(half)
                gate.blocked.set()
                assert gate.release.wait(30), "the test did not release the download"
                return stream.read(size)

        yield Stream()


def main() -> None:
    folder, mode = Path(sys.argv[1]), sys.argv[2]
    voice_model.FILES = small_files()
    voice_model.extra_installed = lambda: True
    gate = Gate()
    downloader = voice_model.Downloader(folder, gate)
    if mode == "serve":
        from tg_reader.server import build_server

        build_server(downloader=downloader).run("stdio")
        return
    print(downloader.start().kind, flush=True)
    assert gate.blocked.wait(10)
    print("blocked", flush=True)
    if mode == "hold":
        sys.stdin.readline()
        gate.release.set()
        downloader.join(30)
        print(downloader.state().kind, flush=True)


if __name__ == "__main__":
    main()
