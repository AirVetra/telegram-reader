"""One Telegram Reader process for `test_connection_lock.py` (spec 063): the real server or
command, a fake Telegram, an in-memory keyring.

Arguments: the events file, the seconds the connection stays open (-1: until the file `release`
exists next to the events file), and optionally the wait limit for the lock. The events file
gets a line "ready <name>" before the call, "<open|close> <name>" per connection and one "busy
<name>" when a try finds the lock held. The name comes from `TG_TEST_CHILD`, because on Windows
`python.exe` may be a launcher, and the test sees the process number of the launcher only.
With `TG_TEST_BATCH` set, three calls are always queued until the `release` file exists. The lists
folder comes from `TG_READER_LISTS_FOLDER`, the call log folder and the lock folder from the
test's environment. It never touches the real Keychain or the network.
"""

import asyncio
import os
import sys
from pathlib import Path

import keyring
import keyring.backend
from fakes import FakeTelegram


class _MemoryKeyring(keyring.backend.KeyringBackend):
    priority = 1  # type: ignore[assignment]

    def __init__(self) -> None:
        super().__init__()
        self.items: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.items.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.items[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.items.pop((service, username), None)


def main() -> None:
    events, hold = Path(sys.argv[1]), float(sys.argv[2])
    keyring.set_keyring(_MemoryKeyring())
    from tg_reader import platforms, secrets_store
    from tg_reader.call_log import CallLog
    from tg_reader.server import build_server

    secrets_store.forbid_real_keychain()  # this child process never reaches the real Keychain
    secrets_store.ALLOWED_BACKENDS = (_MemoryKeyring,)
    secrets_store.save(secrets_store.Credentials(api_id=1, api_hash="h" * 32, session="s"))
    if len(sys.argv) > 3:
        from tg_reader import connection_lock

        connection_lock.WAIT_SECONDS = float(sys.argv[3])

    def record(word: str) -> None:
        with events.open("a", encoding="utf-8") as handle:
            handle.write(f"{word} {os.environ['TG_TEST_CHILD']}\n")

    class Recording(FakeTelegram):
        async def connect(self) -> None:
            await super().connect()
            record("open")
            if hold < 0:
                while not events.with_name("release").exists():  # noqa: ASYNC110 - a test
                    await asyncio.sleep(0.02)
            else:
                await asyncio.sleep(hold)

        async def disconnect(self) -> None:
            record("close")
            await super().disconnect()

    log = CallLog(Path(os.environ["TG_TEST_CALL_LOG"]), actions=["find_chats"])
    server = build_server(lambda _creds: Recording(), call_log=log)
    real_try_lock = platforms.try_lock
    found_busy = []

    def try_lock(fd: int) -> bool:
        got = real_try_lock(fd)
        if not got and not found_busy:
            found_busy.append(True)
            record("busy")
        return got

    platforms.try_lock = try_lock

    async def call() -> str:
        result = await server.call_tool("find_chats", {"text": "Test"})
        content = result.content if hasattr(result, "content") else result[0]
        return str(content[0].text)

    async def batch() -> str:
        async def queued() -> None:
            for _ in range(200):  # a bound, should the test never release
                if events.with_name("release").exists():
                    return
                await call()

        await asyncio.gather(queued(), queued(), queued())
        return "batch done"

    record("ready")
    print(asyncio.run(batch() if os.environ.get("TG_TEST_BATCH") else call()))


if __name__ == "__main__":
    main()
