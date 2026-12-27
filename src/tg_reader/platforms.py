"""What differs between macOS, Windows and Linux (spec 036). Standard library only.

`system()` chooses the words and places, so a test can ask for another system's words. The
calls into the operating system (the file lock) follow the real `sys.platform`.
"""

import ctypes
import errno
import os
import platform
import re
import sys
from pathlib import Path
from typing import Any, Literal

type System = Literal["macos", "windows", "linux"]


def system() -> System:
    """The running system. Any other Unix counts as Linux."""
    match sys.platform:
        case "darwin":
            return "macos"
        case "win32":
            return "windows"
        case _:
            return "linux"


# --- words -----------------------------------------------------------------------------------


def store_name() -> str:
    """The system's secret store, as a text names it."""
    return {"macos": "Keychain", "windows": "Credential Manager", "linux": "keyring"}[system()]


def this_computer() -> str:
    return "this Mac" if system() == "macos" else "this computer"


def device_model() -> str:
    """The name of this kind of computer in Telegram's Devices list."""
    return {"macos": "Mac", "windows": "Windows PC", "linux": "Linux PC"}[system()]


def system_version() -> str:
    version = platform.mac_ver()[0] if system() == "macos" else ""
    return version or platform.release()


def warns_about_the_store() -> bool:
    """Linux: `login` says what an unlocked or unencrypted keyring gives away."""
    return system() == "linux"


# --- places ----------------------------------------------------------------------------------


def log_folder() -> Path:
    """The per-user place for the call log. Deny rules name these paths, so no variable moves
    it, except `LOCALAPPDATA`, which is where Windows keeps a user's local data."""
    match system():
        case "macos":
            return Path.home() / "Library" / "Logs" / "tg-reader"
        case "windows":
            local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
            return Path(local) / "tg-reader" / "Logs"
        case _:
            return Path.home() / ".local" / "state" / "tg-reader"


def model_folder() -> Path:
    """The per-user place of the speech model (spec 044)."""
    match system():
        case "macos":
            return Path.home() / "Library" / "Application Support" / "tg-reader" / "models"
        case "windows":
            local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
            return Path(local) / "tg-reader" / "models"
        case _:
            data = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
            return Path(data) / "tg-reader" / "models"


def model_folders() -> list[Path]:
    """Every place where the speech model can be, for `uninstall`: on Linux also the default
    one, because an app may run with another `XDG_DATA_HOME` than the terminal (spec 068)."""
    folders = [model_folder()]
    if system() == "linux":
        default = Path.home() / ".local" / "share" / "tg-reader" / "models"
        if os.path.realpath(default) != os.path.realpath(folders[0]):
            folders.append(default)
    return folders


# The package of the Claude app from the Microsoft Store: today with the publisher, older
# installs without it (measured 27 Dec 2026). No other package is ever looked at.
_APP_PACKAGE = re.compile(r"(AnthropicPBC\.)?Claude_[a-z0-9]{13}", re.IGNORECASE)


def _app_data(variable: str, name: str) -> Path:
    return Path(os.environ.get(variable) or str(Path.home() / "AppData" / name))


def packages_folder() -> Path | None:
    """Windows: where the Store packages keep their private files; `None` elsewhere."""
    if system() != "windows":
        return None
    folder = _app_data("LOCALAPPDATA", "Local") / "Packages"
    return folder if folder.is_absolute() else None


def is_app_package(name: str) -> bool:
    return _APP_PACKAGE.fullmatch(name) is not None


def private_copy(folder: Path, cache: Path) -> Path | None:
    """Where the private copy in `cache` (a package's `LocalCache`) keeps `folder`, or `None` if
    the folder is not one that Windows redirects."""
    for variable, name in (("LOCALAPPDATA", "Local"), ("APPDATA", "Roaming")):
        root = os.path.normpath(_app_data(variable, name))
        path = Path(os.path.normpath(folder))
        if path.is_relative_to(root):
            return cache / name / path.relative_to(root)
    return None


def lock_folder() -> Path:
    """The per-user place of the connection lock (spec 063). No variable moves it: two
    processes of one user must find the same file. On Windows it is outside `AppData`: a Store
    package, as the Claude desktop app is, writes new files there to a private copy, so the app
    and a terminal would lock two different files."""
    match system():
        case "macos":
            return Path.home() / "Library" / "Application Support" / "tg-reader"
        case "windows":
            return Path.home() / ".tg-reader"
        case _:
            return Path.home() / ".local" / "share" / "tg-reader"


# --- the console -----------------------------------------------------------------------------

_STANDARD_OUTPUT = -11
_PROCESSED_OUTPUT = 0x0001
_TERMINAL_SEQUENCES = 0x0004  # ENABLE_VIRTUAL_TERMINAL_PROCESSING


def enable_colour(kernel32: Any) -> bool:
    """Windows: turn on the colour and cursor codes of the console; False if it cannot."""
    handle = kernel32.GetStdHandle(_STANDARD_OUTPUT)
    mode = ctypes.c_uint32()
    if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
        return False  # not a console window
    wanted = mode.value | _PROCESSED_OUTPUT | _TERMINAL_SEQUENCES
    return bool(kernel32.SetConsoleMode(handle, wanted))


def console_draws_colour() -> bool:
    """True if the QR code can be drawn. Only Windows has to switch anything on."""
    if system() != "windows" or sys.platform != "win32":
        return True
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
    kernel32.GetStdHandle.restype = wintypes.HANDLE
    kernel32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    kernel32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    return enable_colour(kernel32)


# --- files -----------------------------------------------------------------------------------

_NOFOLLOW: int = getattr(os, "O_NOFOLLOW", 0)  # 0 on Windows
_BINARY: int = getattr(os, "O_BINARY", 0)  # Windows only: no CR LF translation


def open_file(path: Path, flags: int, mode: int = 0o777) -> int:
    """`os.open` that refuses a symbolic link and writes bytes as they are."""
    if not _NOFOLLOW and os.path.islink(path):
        raise OSError(errno.ELOOP, "a link is refused")
    return os.open(path, flags | _NOFOLLOW | _BINARY, mode)


def try_lock(fd: int) -> bool:
    """Take the exclusive lock of an open file without waiting; False if another holds it.
    Any other `OSError` means that this file cannot be locked."""
    if sys.platform == "win32":
        import msvcrt

        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EDEADLK):  # held by another
                return False
            raise
    else:
        import fcntl

        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
    return True


def unlock(fd: int) -> None:
    """Release `try_lock`. Closing the file releases it too; Windows asks for this first."""
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


# A lock that many processes hold at once, and that one other can take only when none does.
# Windows has no shared lock: each holder takes one byte of its own, the other takes them all.
_PLACES = 64


def try_lock_shared(fd: int) -> bool:
    """One of many holders, without waiting; False if the file is taken whole (or full)."""
    if sys.platform == "win32":
        import msvcrt

        for place in range(1, _PLACES + 1):
            os.lseek(fd, place, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EDEADLK):
                    raise
            else:
                return True
        return False
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def try_lock_alone(fd: int) -> bool:
    """The only holder, without waiting; False while anyone holds `try_lock_shared`."""
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, 1, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, _PLACES)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EDEADLK):
                return False
            raise
        return True
    return try_lock(fd)


def unlock_alone(fd: int) -> None:
    """Release `try_lock_alone`."""
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, 1, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, _PLACES)
    else:
        unlock(fd)


def memory_of(pid: int) -> int | None:
    """Bytes of memory a process holds, compressed or swapped pages included, read without
    starting a program. `None` when it cannot be read, and on Windows (spec 047)."""
    if sys.platform == "darwin":
        # `rusage_info_v0` of libproc: a 16-byte id, then 10 numbers of 8 bytes.
        usage = (ctypes.c_uint64 * 12)()
        library = ctypes.CDLL("/usr/lib/libproc.dylib")
        if library.proc_pid_rusage(pid, 0, ctypes.byref(usage)) != 0:
            return None
        return int(usage[9])  # the physical footprint
    if sys.platform == "linux":
        try:
            status = Path(f"/proc/{pid}/status").read_text(encoding="ascii", errors="replace")
        except OSError:
            return None  # the process ended
        sizes = [
            int(line.split()[1])
            for line in status.splitlines()
            if line.startswith(("VmRSS:", "VmSwap:"))
        ]
        return 1024 * sum(sizes) if sizes else None
    return None
