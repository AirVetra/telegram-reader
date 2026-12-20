"""Flood-wait policy (tech spec 2.8, functional spec 2.9).

Telethon is set to raise `FloodWait` at once (`flood_sleep_threshold=0`). `FloodWaiter`
wraps a Telegram call: a wait of up to 60 s is shown, slept and retried; anything longer
(or a third wait in the same command run) raises `LongWait`, which `message_for` turns
into the long-wait text. One `FloodWaiter` lives for one command run, so the cap of 2
waits is shared by every call in that run.
"""

import asyncio
import functools
import math
from collections.abc import Awaitable, Callable

from tg_reader import errors
from tg_reader.errors import FloodWait, LongWait

MAX_SHORT_WAIT = 60  # seconds; up to and including this is waited out
MAX_WAITS = 2  # per command run; a third wait counts as long

type Sleep = Callable[[float], Awaitable[None]]
type Notify = Callable[[str], None]

# The command line shows the notice on stdout. `serve` passes a stderr logger instead
# (stdout carries the MCP protocol), so the serve path never calls this default.
_PRINT: Notify = functools.partial(print, flush=True)


def _plural(count: int, unit: str) -> str:
    return f"{count} {unit}" if count == 1 else f"{count} {unit}s"


def format_wait(seconds: int) -> str:
    """Round up to whole units: "45 seconds", "3 minutes", "2 hours 5 minutes".

    Under 60 s: seconds. Otherwise whole minutes rounded up; 60 minutes or more is
    shown as hours plus minutes, and a zero minutes part is left out ("2 hours").
    """
    if seconds < 60:
        seconds = max(seconds, 1)
        return _plural(seconds, "second")
    minutes = math.ceil(seconds / 60)
    hours, minutes = divmod(minutes, 60)
    if hours == 0:
        return _plural(minutes, "minute")
    if minutes == 0:
        return _plural(hours, "hour")
    return f"{_plural(hours, 'hour')} {_plural(minutes, 'minute')}"


class FloodWaiter:
    """Runs Telegram calls and handles `FloodWait`. Create one per command run."""

    def __init__(self, sleep: Sleep = asyncio.sleep, notify: Notify = _PRINT) -> None:
        self._sleep = sleep
        self._notify = notify
        self.waits = 0
        self.waited = 0.0  # seconds slept so far; counted before each sleep

    async def call[T](self, fn: Callable[[], Awaitable[T]]) -> T:
        """Await `fn()`; on a short `FloodWait` notify, sleep and call it again."""
        while True:
            try:
                return await fn()
            except FloodWait as exc:
                if exc.seconds > MAX_SHORT_WAIT or self.waits >= MAX_WAITS:
                    raise LongWait(exc.seconds, format_wait(exc.seconds)) from exc
                self.waits += 1
                self.waited += exc.seconds
                self._notify(errors.waiting(format_wait(exc.seconds)))
                await self._sleep(exc.seconds)
