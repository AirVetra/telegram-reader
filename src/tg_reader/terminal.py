"""All terminal input and output checks in one place, so tests can inject answers."""

import getpass
import os
import shutil
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from tg_reader.errors import NotInTerminal


def _stdin_is_tty() -> bool:
    return sys.stdin.isatty()


def _stdout_is_tty() -> bool:
    return sys.stdout.isatty()


def _window_size() -> tuple[int, int] | None:
    """Columns and lines of the window, or None when nothing says them. The window itself is
    asked first: `COLUMNS` and `LINES` can be left over from another size."""
    try:
        columns, lines = os.get_terminal_size()
    except OSError:
        columns, lines = 0, 0
    if columns <= 0 or lines <= 0:
        columns, lines = shutil.get_terminal_size((0, 0))
    return (columns, lines) if columns > 0 and lines > 0 else None


@dataclass
class Terminal:
    """Injectable terminal. Defaults use the real stdin, stdout, input and getpass."""

    stdin_is_tty: Callable[[], bool] = field(default=_stdin_is_tty)
    stdout_is_tty: Callable[[], bool] = field(default=_stdout_is_tty)
    input_fn: Callable[[str], str] = field(default=input)
    hidden_fn: Callable[[str], str] = field(default=getpass.getpass)
    size: Callable[[], tuple[int, int] | None] = field(default=_window_size)
    env: Mapping[str, str] = field(default_factory=lambda: os.environ)

    def require_tty(self) -> None:
        """Raise NotInTerminal (callers exit 2) unless stdin and stdout are terminals."""
        if not (self.stdin_is_tty() and self.stdout_is_tty()):
            raise NotInTerminal("not a terminal")

    def is_owner_mode(self, env: Mapping[str, str] = os.environ) -> bool:
        """True when the owner types here: both ends are terminals, not run by Claude Code.

        `CLAUDECODE` is set by Claude Code's shell (hardening, not a security boundary).
        """
        return self.stdin_is_tty() and self.stdout_is_tty() and "CLAUDECODE" not in env

    def moves_cursor(self) -> bool:
        """False for a terminal that takes no escape codes (`TERM=dumb`)."""
        return self.env.get("TERM") != "dumb"

    def colour(self) -> bool:
        """False without escape codes, and when the user asks for no colour (`NO_COLOR`)."""
        return self.moves_cursor() and not self.env.get("NO_COLOR")

    def ask(self, prompt: str) -> str:
        """Ask a question; the typed answer is shown on screen."""
        return self.input_fn(prompt)

    def ask_hidden(self, prompt: str) -> str:
        """Ask a question; typed characters are not shown."""
        return self.hidden_fn(prompt)

    def confirm(self, prompt: str) -> bool:
        """Ask y/n. Only "y" or "yes" (any case) is True; anything else is False."""
        return self.input_fn(prompt).strip().lower() in {"y", "yes"}
