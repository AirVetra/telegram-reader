"""Command line entry point: `tg-reader login | logout | dialogs | status | serve | voice |
uninstall`."""

import argparse
import io
import sys
from collections.abc import Callable

from tg_reader import connection_lock, errors, platforms, safe_log, secrets_store, voice_model
from tg_reader.commands import calls, serve
from tg_reader.terminal import Terminal

EXIT_OK = 0
EXIT_FAILED = 1  # the command could not do its job (for example: not signed in)
EXIT_USAGE = 2  # bad usage, or a command that needs a terminal was not run in one
EXIT_INTERRUPTED = 130

type Handler = Callable[[], int]

# The commands that may open the unlock prompt of a locked keyring, when the user runs them.
_MAY_PROMPT = frozenset({"login", "logout", "status", "dialogs", "uninstall"})


# `serve` imports only its own command: the others bring the QR code and picture packages in.
def _login() -> int:
    from tg_reader.commands import login

    return login.run()


def _login_code() -> int:
    from tg_reader.commands import login

    return login.run(use_code=True)


def _logout() -> int:
    from tg_reader.commands import logout

    return logout.run()


def _logout_all() -> int:
    from tg_reader.commands import logout

    return logout.run(remove_keys=True)


def _dialogs() -> int:
    from tg_reader.commands import dialogs

    return dialogs.run()


def _status() -> int:
    from tg_reader.commands import status

    return status.run()


def _serve() -> int:
    with connection_lock.present():  # so that `uninstall` sees an idle server (spec 068)
        return serve.run()


def _uninstall() -> int:
    from tg_reader.commands import uninstall

    return uninstall.run()


def _uninstall_dry_run() -> int:
    from tg_reader.commands import uninstall

    return uninstall.run(dry_run=True)


HANDLERS: dict[str, Handler] = {
    "login": _login,
    "login --code": _login_code,
    "logout": _logout,
    "logout --all": _logout_all,
    "dialogs": _dialogs,
    "status": _status,
    "serve": _serve,
    "voice setup": lambda: voice_model.run("setup"),
    "voice status": lambda: voice_model.run("status"),
    "voice remove": lambda: voice_model.run("remove"),
    "uninstall": _uninstall,
    "uninstall --dry-run": _uninstall_dry_run,
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tg-reader", description="Read-only Telegram reader.")
    sub = parser.add_subparsers(dest="command", required=True, metavar="command")
    login_parser = sub.add_parser("login", help="sign in to your Telegram account")
    login_parser.add_argument(
        "--code",
        action="store_true",
        help="sign in with a phone number and login code instead of a QR code",
    )
    logout_parser = sub.add_parser("logout", help="sign out and remove the stored session")
    logout_parser.add_argument(
        "--all",
        action="store_true",
        help="also remove the stored app keys (API ID and API hash)",
    )
    sub.add_parser("dialogs", help="list your chats with their chat numbers")
    sub.add_parser("status", help="show whether you are signed in and the app keys are stored")
    sub.add_parser("calls", help="show what Claude asked in the last days (your own terminal only)")
    sub.add_parser("serve", help="run the MCP server for Claude Code (stdio)")
    voice_parser = sub.add_parser("voice", help="voice messages as text, made on this computer")
    voice_parser.add_argument(
        "action",
        choices=("setup", "status", "remove"),
        help="download the speech model, show whether it is ready, or delete it",
    )
    uninstall_parser = sub.add_parser(
        "uninstall", help="remove everything the reader stored here (your own terminal only)"
    )
    uninstall_parser.add_argument(
        "--dry-run", action="store_true", help="only show what was found; change nothing"
    )
    return parser


def _utf8_output() -> None:
    """On Windows, Python 3.13 and 3.14 write to a pipe in the system's code page, which cannot
    hold every chat name."""
    if platforms.system() != "windows":
        return
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8")


def _crashed(error: Exception) -> int:
    """An error no command expected: its class and place in the code, never its text, which
    can hold message text (spec 054)."""
    print(errors.unexpected_error(safe_log.describe(error)), file=sys.stderr)
    return EXIT_FAILED


def main(argv: list[str] | None = None) -> int:
    safe_log.install()
    _utf8_output()
    words = sys.argv[1:] if argv is None else argv
    if words[:1] == ["calls"]:
        # Before argparse: `calls -x` or `calls --help` from a program must get only the refusal.
        try:
            return calls.run(words[1:])
        except KeyboardInterrupt:
            return EXIT_INTERRUPTED
        except Exception as error:  # noqa: BLE001 - reported, with no text of the error
            return _crashed(error)
    args = build_parser().parse_args(argv)
    secrets_store.allow_unlock_prompt(args.command in _MAY_PROMPT and Terminal().is_owner_mode())
    try:
        key = args.command
        if args.command == "login" and args.code:
            key = "login --code"
        elif args.command == "logout" and args.all:
            key = "logout --all"
        elif args.command == "voice":
            key = f"voice {args.action}"
        elif args.command == "uninstall" and args.dry_run:
            key = "uninstall --dry-run"
        return HANDLERS[key]()
    except KeyboardInterrupt:
        return EXIT_INTERRUPTED  # the Ctrl-C message comes in slice 2
    except Exception as error:  # noqa: BLE001 - reported, with no text of the error
        return _crashed(error)
