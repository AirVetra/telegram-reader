"""The voice text that the running server keeps in memory (spec 057, decision 2).

A leaf module: no Telegram client, no third-party package and no input or output. A second
search over the same messages then downloads and listens to nothing. The text is in memory
only, for one account, at most `MAX_CHARS` characters, and each entry for at most
`TTL_SECONDS` after its last use; time that the computer sleeps counts. It is read only for a
message that the current call has already listed and checked, so it can never add a message to
an answer.
"""

import asyncio
import sys
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable
from dataclasses import dataclass

MAX_CHARS = 2_000_000
TTL_SECONDS = 3600.0
ENTRY_COST = 100  # counted for each entry beside its text, so that empty ones also end
SWEEP_SECONDS = 60.0  # the longest the timer waits: the loop's clock stops during a sleep


def sleep_clock() -> float:
    """Seconds from an arbitrary point, counting the time the computer sleeps and not moved
    by a change of the system time. `time.monotonic` stops during sleep on macOS and Linux."""
    if sys.platform == "darwin":
        return time.clock_gettime(time.CLOCK_MONOTONIC_RAW)
    if sys.platform == "linux":
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    return time.monotonic()


@dataclass(frozen=True)
class Transcript:
    """What the engine made of a whole message: (end second, text) of each piece, the length in
    seconds, and whether only the first 10 minutes were heard or a part was damaged."""

    pieces: tuple[tuple[float, str], ...]
    total: float
    cut: bool
    gaps: bool


class VoiceTexts:
    """One per server. `use` names the account of the current call before `get` and `put`."""

    def __init__(
        self,
        clock: Callable[[], float] = sleep_clock,
        max_chars: int = MAX_CHARS,
        ttl: float = TTL_SECONDS,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self._clock, self._max_chars, self._ttl = clock, max_chars, ttl
        self._wall = wall
        self._account = 0
        # In the order of their last use, the oldest first: (value, size, last use by `clock`
        # and by `wall`).
        self._kept: OrderedDict[Hashable, tuple[Transcript, int, float, float]] = OrderedDict()
        self._timer: asyncio.TimerHandle | None = None
        self.chars = 0

    def __len__(self) -> int:
        return len(self._kept)

    def use(self, account: int) -> None:
        """Text of another account is dropped. 0 means "not known": nothing is kept."""
        if account != self._account:
            self.clear()
            self._account = account

    def clear(self) -> None:
        self._kept.clear()
        self.chars = 0

    def get(self, key: Hashable) -> Transcript | None:
        entry = self._kept.get(key)
        if entry is None:
            return None
        value, size, used, seen = entry
        if self._age(used, seen) >= self._ttl:
            self._drop(key)
            return None
        self._kept[key] = (value, size, self._clock(), self._wall())
        self._kept.move_to_end(key)
        return value

    def put(self, key: Hashable, value: Transcript) -> None:
        self._expire()
        size = ENTRY_COST + sum(len(text) for _, text in value.pieces)
        if not self._account or size > self._max_chars:
            return
        self._drop(key)
        self._kept[key] = (value, size, self._clock(), self._wall())
        self.chars += size
        while self.chars > self._max_chars:
            self._drop(next(iter(self._kept)))
        self._arm()

    def _drop(self, key: Hashable) -> None:
        entry = self._kept.pop(key, None)
        if entry is not None:
            self.chars -= entry[1]

    def _age(self, used: float, seen: float) -> float:
        """The larger of the two: a clock that missed a sleep, or a system time set by hand,
        can end a text earlier and never later."""
        return max(self._clock() - used, self._wall() - seen)

    def _expire(self) -> None:
        old = [
            k for k, (_, _, used, seen) in self._kept.items() if self._age(used, seen) >= self._ttl
        ]
        for key in old:
            self._drop(key)

    def _arm(self) -> None:
        """A timer, so that old text also goes while no search comes."""
        if self._timer is not None or not self._kept:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # no loop: the next `get` or `put` drops the old entries
            return
        _, _, used, seen = next(iter(self._kept.values()))
        wait = min(max(self._ttl - self._age(used, seen), 0.0), SWEEP_SECONDS)
        self._timer = loop.call_later(wait, self._sweep)

    def _sweep(self) -> None:
        self._timer = None
        self._expire()
        self._arm()
