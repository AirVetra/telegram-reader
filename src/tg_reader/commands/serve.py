"""`tg-reader serve`: the MCP server on stdio. Logs go to stderr at WARNING; nothing prints.

Without the exclusion list file or the opened list file the server does not start: the
refusal goes to stderr (stdout belongs to the MCP protocol) and the exit code is 1.
"""

import logging
import sys

from tg_reader import access, safe_log, server

EXIT_OK = 0
EXIT_FAILED = 1


def configure_logging() -> None:
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    safe_log.install()  # spec 054: stdio clients keep stderr in a file


def run() -> int:
    configure_logging()
    missing = access.missing_text()
    if missing is not None:
        print(missing, file=sys.stderr)
        return EXIT_FAILED
    server.build_server().run(transport="stdio")
    return EXIT_OK
