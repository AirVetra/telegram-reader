"""Our modules that `serve` leaves out at the start, loaded in a thread right after it.

The answer to `initialize` does not wait for Telethon. The load still comes at once, not at the
first tool call: an upgrade of the package during the run would otherwise put new code beside
the old modules in memory. A tool call waits for the load before it takes a lock, so no other
process waits for the connection lock because of an import.
"""

import asyncio
import importlib
import logging
import threading
from collections.abc import Callable
from concurrent.futures import Future

from tg_reader import safe_log

# Every module of ours that the server process would otherwise import during a tool call
# (tests/test_start_imports.py finds one that is missing here).
NAMES = ("tg_reader.telegram.reader", "tg_reader.message_extras")

_log = logging.getLogger("tg_reader")


def _load_all() -> None:
    for name in NAMES:
        importlib.import_module(name)


class LateModules:
    """One load per server. A failed load stays failed: a second try after a part of the code
    changed on disk would be the mix that the early load prevents."""

    def __init__(self, load: Callable[[], None] = _load_all) -> None:
        self._load = load
        self._done: Future[bool] | None = None
        self._order = asyncio.Lock()  # calls go on in the order they came

    def start(self) -> Future[bool]:
        """Begin the load, once. Called on the event loop thread only."""
        if self._done is None:
            self._done = Future()
            # Not a daemon: the process ends after the import, not in the middle of it.
            thread = threading.Thread(target=self._run, args=(self._done,), name="tg-reader-load")
            try:
                thread.start()
            except RuntimeError as error:  # "can't start new thread": nobody else would answer
                self._report(error)
                self._done.set_result(False)
        return self._done

    def _run(self, done: Future[bool]) -> None:
        loaded = False
        try:
            self._load()
            loaded = True
        except Exception as error:  # noqa: BLE001 - the tool calls report it
            self._report(error)
        finally:
            done.set_result(loaded)

    def _report(self, error: Exception) -> None:
        # The class and the place only: the text of an error can hold a path.
        _log.error("Telegram Reader could not load its code: %s", safe_log.describe(error))

    async def loaded(self) -> bool:
        """Wait for the load, starting it if nothing did. A cancelled call does not stop it.
        Calls go on in the order they came: without the lock one that comes as the load ends
        would run before one that waited (the call log, and what the person asked first)."""
        done = self.start()
        async with self._order:
            if not done.done():
                await asyncio.shield(asyncio.wrap_future(done))
            return done.result()
