"""`tg-reader uninstall`: remove everything the reader stored on this computer (spec 068).

Order: look, first yes, question about the lists, sign-out on Telegram, deletes, lock files
last. Only known names that are plain files are deleted; a folder only when it is empty; a
linked folder is not entered. Nothing here prints a chat name, a line of a file or a key.
"""

import asyncio
import contextlib
import enum
import os
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from tg_reader import (
    access,
    call_log,
    connection_lock,
    errors,
    known_chats,
    morning_offer,
    platforms,
    secrets_store,
    voice_model,
)
from tg_reader.commands import logout
from tg_reader.errors import TgError, message_for
from tg_reader.telegram.reader import connect_client
from tg_reader.terminal import Terminal
from tg_reader.waits import Sleep

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2

# The reader no longer reads it, but earlier versions did (README, "Old allowed-chats file").
OLD_LIST_NAME = "allowed-chats.txt"
# The folders that the reader makes. A link among them, or above them up to these, is not entered.
_OWN_NAMES = frozenset({"tg-reader", ".tg-reader"})

MODEL = "Speech model"
LOG = "Call log"
SERVICE_FILES = "Service files"
LISTS = "Chat lists"

# After these no sign-in is stored any more. Every other outcome stops the command.
_SIGNED_OUT = frozenset(
    {
        logout.Result.SIGNED_OUT_ALL,
        logout.Result.SIGN_IN_INVALID,
        logout.Result.SESSION_DAMAGED_ALL,
        logout.Result.NOT_RECOGNISED_ALL,
        logout.Result.KEYS_REMOVED,
        logout.Result.NOT_SIGNED_IN,
    }
)


def _is_link(path: Path) -> bool:
    return os.path.islink(path) or os.path.isjunction(path)


def _linked(folder: Path) -> bool:
    """The folder, or a folder of the reader above it, is a link. Inside `Packages` every level
    below it counts."""
    chain = (folder, *folder.parents)
    packages = platforms.packages_folder()
    if packages is not None and packages in folder.parents:
        top = chain.index(packages) - 1
    else:
        top = next((i for i, part in enumerate(chain) if part.name in _OWN_NAMES), 0)
    return any(_is_link(part) for part in chain[: top + 1])


@dataclass(frozen=True)
class Place:
    """One folder of one part, and the names the reader writes there."""

    part: str
    folder: Path
    names: tuple[str, ...] = ()
    prefix: str | None = None

    def knows(self, name: str) -> bool:
        return name in self.names or (self.prefix is not None and name.startswith(self.prefix))

    def files(self) -> list[Path]:
        """The plain files with a known name; a link or a folder of that name is not one."""
        if _linked(self.folder):
            return []
        found = []
        for name in _listing(self.folder) or []:
            path = self.folder / name
            if self.knows(name):
                with contextlib.suppress(OSError):
                    if stat.S_ISREG(path.lstat().st_mode):
                        found.append(path)
        return found


def _listing(folder: Path) -> list[str] | None:
    """The names in a folder: none if it is missing, `None` if it is there but cannot be read."""
    try:
        names = sorted(os.listdir(folder))
        if names:  # a folder can give its names and still not let them be looked at
            os.lstat(folder / names[0])
    except FileNotFoundError:
        return []
    except OSError:
        return None
    return names


def _unreadable(places: Iterable[Place]) -> list[Path]:
    folders = dict.fromkeys(place.folder for place in places)
    return [folder for folder in folders if not _linked(folder) and _listing(folder) is None]


def _lists_folder() -> Path | None:
    path = access.default_path()
    if path is None:
        return None
    if platforms.system() == "windows":  # it resolves `..` in the text of a path, as this does
        return Path(os.path.normpath(path.parent))
    return path.parent


def _listing_names(folder: Path) -> list[str] | None:
    """As `_listing`, without a look at any entry."""
    try:
        return sorted(os.listdir(folder))
    except FileNotFoundError:
        return []
    except OSError:
        return None


def _caches() -> list[Path]:
    """Windows: the `LocalCache` of each package of the Claude app. Other packages are only
    seen as names in the list of `Packages`."""
    packages = platforms.packages_folder()
    if packages is None:
        return []
    names = _listing_names(packages) or []
    return [packages / name / "LocalCache" for name in names if platforms.is_app_package(name)]


def _unlisted_packages() -> Path | None:
    packages = platforms.packages_folder()
    if packages is not None and _listing_names(packages) is None:
        return packages
    return None


def _copies(folder: Path) -> list[Path]:
    """The folder and its private copies."""
    copies = (platforms.private_copy(folder, cache) for cache in _caches())
    return [folder, *(copy for copy in copies if copy is not None)]


def _model_folders() -> list[Path]:
    return [copy for folder in platforms.model_folders() for copy in _copies(folder)]


def _places() -> list[Place]:
    """Every place the reader writes to, from the modules that write there."""
    lock = connection_lock.default_path()
    places = [Place(SERVICE_FILES, lock.parent, (lock.name, connection_lock.PRESENCE_NAME))]
    offer = morning_offer.path()
    for folder in _copies(offer.parent):  # spec 069: the answer to the morning offer
        place = Place(SERVICE_FILES, folder, (offer.name,), prefix=morning_offer.TMP_PREFIX)
        places.append(place)
    for log in _copies(call_log.default_folder()):
        places.append(Place(LOG, log, call_log.FILE_NAMES))
        places.append(Place(SERVICE_FILES, log, (call_log.LOCK_NAME, secrets_store.LOCK_NAME)))
    for model in _model_folders():
        places.append(Place(MODEL, model, voice_model.file_names()))
        places.append(Place(SERVICE_FILES, model.parent, (voice_model.lock_path(model).name,)))
    lists = _lists_folder()
    if lists is not None:
        names = (access.FILE_NAME, access.OPENED_FILE_NAME, access.RECORD_FILE_NAME, OLD_LIST_NAME)
        for folder in _copies(lists):
            places.append(Place(LISTS, folder, names, prefix=known_chats.TMP_PREFIX))
    return places


def _safe_home() -> bool:
    """False for a home folder that would turn the places into places of the whole system."""
    try:
        home = Path.home()
        if not home.is_absolute():
            return False
        real = Path(os.path.realpath(home))
        if real == real.parent:
            return False
        folders = [*platforms.model_folders(), call_log.default_folder()]
        folders.append(connection_lock.default_path().parent)
    except (OSError, RuntimeError):  # no home folder at all
        return False
    return all(folder.is_absolute() for folder in folders)


def _identity(path: Path) -> object:
    """The same file under two paths has one identity."""
    try:
        status = path.lstat()
    except OSError:
        return path
    return (status.st_dev, status.st_ino) if status.st_ino else path


def _once(paths: Iterable[Path]) -> list[Path]:
    return list({_identity(path): path for path in paths}.values())


def _size(paths: Iterable[Path]) -> str:
    total = 0
    for path in paths:
        with contextlib.suppress(OSError):
            total += path.lstat().st_size
    if total >= 1_000_000:
        return f"{total / 1_000_000:.0f} MB"
    return f"{total / 1000:.0f} KB" if total >= 1000 else f"{total} bytes"


def _count(number: int, one: str, many: str) -> str:
    return f"{number} {one if number == 1 else many}"


class Stored(enum.Enum):
    NOTHING = enum.auto()
    SIGN_IN = enum.auto()
    KEYS = enum.auto()
    DAMAGED = enum.auto()
    OLD_COPY = enum.auto()  # Windows: only the copy that the library made of an older item
    UNREADABLE = enum.auto()


def _stored() -> Stored:
    """What the secret store holds, read without any change and without the sign-in lock."""
    try:
        backend = secrets_store._check_backend()  # noqa: SLF001
        raw = secrets_store._read(backend)  # noqa: SLF001
        if raw is None:
            if isinstance(backend, secrets_store.WINDOWS_BACKENDS) and (
                secrets_store._read_back(backend, secrets_store._COPY) is not None  # noqa: SLF001
            ):
                return Stored.OLD_COPY
            return Stored.NOTHING
    except secrets_store.STORE_ERRORS:
        return Stored.UNREADABLE
    creds = secrets_store._parse(raw)  # noqa: SLF001
    if creds is None:
        return Stored.DAMAGED
    return Stored.SIGN_IN if creds.session else Stored.KEYS


def _stored_text(stored: Stored) -> str:
    store = platforms.store_name()
    return {
        Stored.NOTHING: "not found",
        Stored.SIGN_IN: f"sign-in and app keys in the {store}",
        Stored.KEYS: f"app keys in the {store}, no sign-in",
        Stored.DAMAGED: f"a damaged item in the {store}",
        Stored.OLD_COPY: f"an old copy of the sign-in in the {store}",
        Stored.UNREADABLE: f"could not be checked: the {store} cannot be read",
    }[stored]


def _left_alone(places: list[Place]) -> list[str]:
    """What stays for sure: unknown files, as a number only, and linked folders."""
    lines = []
    folders = dict.fromkeys(place.folder for place in places)
    for folder in folders:
        names = _listing(folder)
        if _linked(folder):
            if os.path.lexists(folder):
                lines.append(f"A linked folder is not followed: {folder}")
            continue
        if names is None:
            lines.append(f"A folder cannot be read: {folder}")
            continue
        here = [place for place in places if place.folder == folder]
        others = 0
        for name in names:
            path = folder / name
            if path in folders and not _is_link(path):
                continue  # another folder of the reader
            plain = not _is_link(path) and path.is_file()
            if not (plain and any(place.knows(name) for place in here)):
                others += 1
        if others:
            lines.append(f"{_count(others, 'other file stays', 'other files stay')} in {folder}")
    return lines


def _describe(places: list[Place], stored: Stored) -> bool:
    """Print the list; False if there is nothing to delete."""
    print(errors.UNINSTALL_FOUND)
    print(f"  Sign-in and app keys: {_stored_text(stored)}")
    found = stored is not Stored.NOTHING
    for part in (MODEL, LOG, SERVICE_FILES, LISTS):
        mine = [place for place in places if place.part == part]
        files = list(dict.fromkeys(path for place in mine for path in place.files()))
        if not files:
            print(f"  {part}: {'cannot be read' if _unreadable(mine) else 'not found'}")
            continue
        found = True
        folders = ", ".join(dict.fromkeys(str(path.parent) for path in files))
        once = _once(files)
        print(f"  {part}: {_count(len(once), 'file', 'files')}, {_size(once)}, in {folders}")
    if packages := _unlisted_packages():
        print(f"A folder cannot be read: {packages}")
    for line in _left_alone(places):
        print(line)
    if not os.environ.get(errors.LISTS_FOLDER_ENV, "").strip():
        print(errors.UNINSTALL_LISTS_ENV_NOT_SET)
    if platforms.system() == "linux" and not os.environ.get("XDG_DATA_HOME"):
        print(errors.UNINSTALL_XDG_NOT_SET)
    return found


def _busy() -> bool:
    return connection_lock.reader_running() or any(
        not _linked(model.parent) and voice_model.running(model) for model in _model_folders()
    )


def _yes(terminal: Terminal, question: str) -> bool:
    try:
        return terminal.ask(question).strip().lower() == "yes"
    except EOFError:
        return False


def _old_session() -> bool:
    """Windows: the old copy holds another session than the main item. The values are only
    compared, never shown."""
    try:
        backend = secrets_store._check_backend()  # noqa: SLF001
        if not isinstance(backend, secrets_store.WINDOWS_BACKENDS):
            return False
        raw = secrets_store._read_back(backend, secrets_store._COPY)  # noqa: SLF001
        if raw is None:
            return False
        old = secrets_store._parse(raw)  # noqa: SLF001
        main = secrets_store._parse(secrets_store._read(backend) or "")  # noqa: SLF001
    except secrets_store.STORE_ERRORS:
        return False  # the sign-out says what is wrong with the store
    if old is None:
        return True
    return old.session is not None and (main is None or old.session != main.session)


def _sign_out(client_factory: logout.ClientFactory, sleep: Sleep) -> bool:
    """`logout --all`; True when no sign-in and no app keys are left."""
    stored = _stored()
    try:
        if stored in (Stored.NOTHING, Stored.OLD_COPY, Stored.DAMAGED):  # no session to end
            secrets_store.delete()
            if stored is Stored.OLD_COPY:
                print(errors.UNINSTALL_OLD_COPY)
            elif stored is Stored.DAMAGED:
                print(errors.UNINSTALL_DAMAGED)
            return True
        old_session = _old_session()
        outcome = logout._execute(  # noqa: SLF001 - the result itself is needed
            remove_keys=True, client_factory=client_factory, sleep=sleep
        )
    except secrets_store.STORE_ERRORS as exc:
        outcome = exc
    if isinstance(outcome, TgError):
        print(message_for(outcome))
        return False
    print(logout._TEXTS[outcome])  # noqa: SLF001
    if outcome in _SIGNED_OUT and old_session:
        print(errors.UNINSTALL_OLD_COPY)
    return outcome in _SIGNED_OUT


def _unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except PermissionError:
        if platforms.system() != "windows":
            raise
        path.chmod(stat.S_IREAD | stat.S_IWRITE)  # Windows does not delete a read-only file
        path.unlink(missing_ok=True)


def _delete(part: str, places: list[Place]) -> bool:
    """Delete the files of one part and say whether they are gone."""
    files = dict.fromkeys(path for place in places if place.part == part for path in place.files())
    if not files:
        return True
    left = 0
    for path in files:
        try:
            _unlink(path)
        except OSError:
            left += 1
    if left:
        print(f"{part}: {_count(left, 'file', 'files')} could not be deleted.")
    else:
        print(f"{part}: deleted.")
    return not left


def _linked_copies(places: Iterable[Place]) -> bool:
    """A link below `Packages` hides a private copy: its files are not looked at, so the
    command cannot say that they are gone."""
    packages = platforms.packages_folder()
    return packages is not None and any(
        packages in place.folder.parents and _linked(place.folder) and os.path.lexists(place.folder)
        for place in places
    )


def _remove_empty(folders: Iterable[Path]) -> None:
    home = Path(os.path.realpath(Path.home()))
    packages = platforms.packages_folder()
    # The deepest first, so that a parent is empty when its turn comes.
    for folder in sorted(set(folders), key=lambda path: len(path.parts), reverse=True):
        real = Path(os.path.realpath(folder))
        if _linked(folder) or real == real.parent or real == home:
            continue
        # In a package only `tg-reader` and what is inside it: the rest is the app's.
        inside = folder.parts[len(packages.parts) :] if packages else ()
        if packages and folder.is_relative_to(packages) and "tg-reader" not in inside[3:]:
            continue
        with contextlib.suppress(OSError):  # not empty, or already gone
            folder.rmdir()


def _delete_files(with_lists: bool) -> bool | None:
    """Everything but the sign-in and the lock files; `None`: a download started, nothing done.
    The places are read again: the sign-out writes files."""
    places = _places()
    done = True
    with contextlib.ExitStack() as downloads:
        held: set[object] = set()
        for model in _model_folders():
            # The download lock only where a model can be: taking it makes its file.
            if not os.path.isdir(model.parent) or _linked(model.parent):
                continue
            lock = voice_model.lock_path(model)
            if os.path.lexists(lock) and _identity(lock) in held:
                continue  # one lock file under two paths: it is held already
            if not downloads.enter_context(voice_model.no_download(model)):
                print(errors.UNINSTALL_BUSY)
                return None
            held.add(_identity(lock))
        for part in (MODEL, LOG, *((LISTS,) if with_lists else ())):
            done = _delete(part, places) and done
    return done


def _finish(places: list[Place], with_lists: bool, emptied: set[Path]) -> bool:
    """The lock files, after every lock is free (Windows cannot delete a held file), then the
    empty folders."""
    done = _delete(SERVICE_FILES, places)
    folders = [place.folder for place in places if place.part != LISTS]
    folders += [f.parent for f in folders if f.parent.name in _OWN_NAMES]
    # A lists folder only if this run deleted a list file in it.
    folders += [p.folder for p in places if p.folder in emptied and not p.files()]
    _remove_empty(folders)
    for model in _model_folders():
        lock = voice_model.lock_path(model)
        if not _linked(model.parent) and os.path.islink(lock):
            print(f"The lock file of the speech model is a link, so it stays: {lock}")
            done = False
    for line in _left_alone(places):
        print(line)
    for place in places:
        if place.part == LISTS and not with_lists and place.files():
            print(f"Your chat lists stay in {place.folder}")
    return done and not (_unreadable(places) or _unlisted_packages() or _linked_copies(places))


def _by_hand() -> None:
    print(errors.UNINSTALL_AFTER)
    if platforms.system() == "windows":
        print(errors.UNINSTALL_STORE_APP)


def run(
    client_factory: logout.ClientFactory = connect_client,
    sleep: Sleep = asyncio.sleep,
    *,
    dry_run: bool = False,
    terminal: Terminal | None = None,
) -> int:
    terminal = terminal or Terminal()
    if not dry_run and not terminal.is_owner_mode():
        print(errors.NOT_IN_TERMINAL)
        return EXIT_USAGE
    if not _safe_home():
        print(errors.UNINSTALL_NO_HOME)
        return EXIT_FAILED
    places = _places()
    stored = _stored()
    found = _describe(places, stored)
    unread = bool(_unreadable(places) or _unlisted_packages() or _linked_copies(places))
    if dry_run:
        if platforms.system() == "windows":
            print(errors.UNINSTALL_STORE_APP)
        print(errors.UNINSTALL_DRY_RUN)
        return EXIT_FAILED if unread else EXIT_OK
    if not found:
        if not unread:
            print(errors.UNINSTALL_NOTHING)
        _by_hand()
        return EXIT_FAILED if unread else EXIT_OK
    if _busy():
        print(errors.UNINSTALL_BUSY)
        return EXIT_FAILED
    if not _yes(terminal, errors.UNINSTALL_ASK):
        print(errors.UNINSTALL_STOPPED)
        return EXIT_FAILED
    has_lists = any(place.files() for place in places if place.part == LISTS)
    with_lists = has_lists and _yes(terminal, errors.UNINSTALL_ASK_LISTS)
    if _busy():  # an app may have started while the questions were open
        print(errors.UNINSTALL_BUSY)
        return EXIT_FAILED
    with connection_lock.alone() as alone:
        if not alone:
            print(errors.UNINSTALL_BUSY)
            return EXIT_FAILED
        if not _sign_out(client_factory, sleep):
            print(errors.UNINSTALL_SIGN_OUT_FAILED)
            return EXIT_FAILED
        had_lists = {p.folder for p in _places() if with_lists and p.part == LISTS and p.files()}
        done = _delete_files(with_lists)
    if done is None:
        print(errors.UNINSTALL_SIGNED_OUT_ONLY)
        return EXIT_FAILED
    done = _finish(_places(), with_lists, had_lists) and done
    _by_hand()
    return EXIT_OK if done else EXIT_FAILED
