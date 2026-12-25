"""Nothing that came from outside reaches stderr or a log (spec 054). Standard library only.

The text of an error can hold message text of any chat, also of an excluded one (Telethon's
`TypeNotFoundError` holds the unread rest of Telegram's answer). So an error is written as its
class and the places in the code, never its text or a value. The same holds for every message
of a logger that is not the reader's own, because its words may already hold such a text.

`install` covers every logger of the process (the MCP SDK's and Telethon's too, and asyncio's
"Task exception was never retrieved"), warnings and the interpreter's three hooks for errors
that nothing caught.
"""

import logging
import sys
import threading
import warnings
from collections.abc import Mapping
from types import TracebackType
from typing import Any, TextIO

_OWN = "tg_reader"
_MARK = "keeps_foreign_text_out"
_MAX_ERRORS = 20  # causes and members of a group that are described


def _place(path: str) -> str:
    """A code file from its package on: no folder of the computer or its user."""
    parts = path.replace("\\", "/").split("/")
    for marker in ("site-packages", "src"):
        if marker in parts:
            return "/".join(parts[len(parts) - parts[::-1].index(marker) :])
    return "/".join(parts[-2:])


def describe(error: BaseException) -> str:
    """The class of `error`, of its causes and of the members of a group, each with the places
    in the code it went through. Never a message, an argument or a value."""
    lines: list[str] = []
    seen: set[int] = set()

    def add(one: BaseException, label: str) -> None:
        if id(one) in seen or len(seen) >= _MAX_ERRORS:
            return
        seen.add(id(one))
        lines.append(f"{label}{type(one).__qualname__}")
        step = one.__traceback__
        while step is not None:
            code = step.tb_frame.f_code
            lines.append(f"  at {_place(code.co_filename)}:{step.tb_lineno} in {code.co_name}")
            step = step.tb_next
        if isinstance(one, BaseExceptionGroup):
            for member in one.exceptions:
                add(member, "holds ")
        cause = one.__cause__ or one.__context__
        if cause is not None:
            add(cause, "caused by ")

    add(error, "")
    return "\n".join(lines)


def _safe_value(value: object) -> object:
    """A value of one of the reader's own log lines: names and numbers pass, an error gives
    its class."""
    if value is None or isinstance(value, str | int | float):
        return value
    return type(value).__qualname__


def _clean(record: logging.LogRecord) -> logging.LogRecord:
    error = record.exc_info[1] if record.exc_info else None
    described = "" if error is None else describe(error)
    name = record.name or ""  # a record made by hand gets its name after this
    if name == _OWN or name.startswith(f"{_OWN}."):
        if not isinstance(record.msg, str):
            record.msg, record.args = type(record.msg).__qualname__, ()
        if isinstance(record.args, Mapping):
            record.args = {key: _safe_value(v) for key, v in record.args.items()}
        elif record.args:
            record.args = tuple(_safe_value(v) for v in record.args)
        if described:
            # With arguments the text is a template: a "%" in a path must stay a "%".
            tail = described.replace("%", "%%") if record.args else described
            record.msg = f"{record.msg}\n{tail}"
    else:
        text = (
            f"a message of another package is not shown (logged at "
            f"{_place(record.pathname)}:{record.lineno} in {record.funcName})"
        )
        record.msg, record.args = f"{text}\n{described}" if described else text, ()
    record.exc_info = record.exc_text = record.stack_info = None
    return record


def _write(text: str) -> None:
    stream: TextIO | None = sys.stderr  # None without a console (Windows, pythonw)
    if stream is not None:
        stream.write(f"{text}\n")
        stream.flush()


def except_hook(
    kind: type[BaseException], error: BaseException, trace: TracebackType | None
) -> None:
    _write(describe(error.with_traceback(trace)))


def thread_hook(args: threading.ExceptHookArgs) -> None:
    if args.exc_type is SystemExit:  # as the interpreter's own hook
        return
    error = args.exc_value
    _write(args.exc_type.__qualname__ if error is None else describe(error))


def unraisable_hook(args: "sys.UnraisableHookArgs") -> None:
    error = args.exc_value
    name = args.exc_type.__qualname__ if error is None else describe(error)
    _write(f"ignored while closing: {name}")


def show_warning(
    message: Warning | str,
    category: type[Warning],
    filename: str,
    lineno: int,
    file: TextIO | None = None,
    line: str | None = None,
) -> None:
    _write(f"{category.__qualname__} at {_place(filename)}:{lineno}")


def install() -> None:
    """Put the rule on the whole process. Calling it again changes nothing."""
    # A line that cannot be formatted would make `logging` print the current error with its
    # text; with this it is dropped without a word.
    logging.raiseExceptions = False
    make = logging.getLogRecordFactory()
    if not getattr(make, _MARK, False):

        def record_factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
            return _clean(make(*args, **kwargs))

        setattr(record_factory, _MARK, True)
        logging.setLogRecordFactory(record_factory)
    sys.excepthook = except_hook
    threading.excepthook = thread_hook
    sys.unraisablehook = unraisable_hook
    warnings.showwarning = show_warning
