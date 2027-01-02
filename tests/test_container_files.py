"""The start script and the Dockerfile of docs/container.md, run with stubs (no Docker)."""

import re
import shutil
import stat
import subprocess
import tomllib
from pathlib import Path

import pytest
from conftest import unix_only

ROOT = Path(__file__).resolve().parent.parent
FOLDER = ROOT / "docs" / "container"
SCRIPT = FOLDER / "tg-reader-container.sh"
DOCKERFILE = FOLDER / "Dockerfile"

_STUBS = {
    # Says what it was started with and what it sees. Stands for the reader.
    "uvx": """#!/bin/sh
printf '%s\\n' "$@" >"$STUB_OUT/args"
printf '%s\\n' "$XDG_DATA_HOME" "$TG_READER_LISTS_FOLDER" "$XDG_RUNTIME_DIR" >"$STUB_OUT/env"
echo ready
exit "${STUB_EXIT:-0}"
""",
    "dbus-run-session": """#!/bin/sh
[ "$1" = -- ] || exit 97
shift
exec "$@"
""",
    # Keeps what it read on stdin, as the unlock does.
    "gnome-keyring-daemon": """#!/bin/sh
cat >"$STUB_OUT/unlock"
echo noise
""",
    # Says whether the keyring is locked, as the Secret Service does. For the first
    # STUB_BUSY_FOR seconds it says STUB_BUSY (none: no answer), after that STUB_LOCKED.
    "dbus-send": """#!/bin/sh
echo "$@" >>"$STUB_OUT/asked"
answer="${STUB_LOCKED:-false}"
now="$(cat "$STUB_OUT/clock" 2>/dev/null || echo 0)"
[ "$now" -lt "${STUB_BUSY_FOR:-0}" ] && answer="$STUB_BUSY"
[ "$answer" = none ] && exit 1
echo "   variant       boolean $answer"
""",
    # Time passes only when the script waits.
    "date": """#!/bin/sh
cat "$STUB_OUT/clock" 2>/dev/null || echo 0
""",
    "sleep": """#!/bin/sh
echo $(($(cat "$STUB_OUT/clock" 2>/dev/null || echo 0) + $1)) >"$STUB_OUT/clock"
""",
}


class World:
    def __init__(self, tmp_path: Path) -> None:
        self.home = tmp_path / "home with spaces"
        self.stubs = tmp_path / "stub folder"
        self.out = tmp_path / "out"
        for folder in (self.home, self.stubs, self.out):
            folder.mkdir()
        for name, text in _STUBS.items():
            (self.stubs / name).write_text(text, encoding="utf-8")
            (self.stubs / name).chmod(0o755)
        self.base = self.home / ".telegram-reader"

    def run(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 - the script of this repository with stubs
            ["/bin/sh", str(SCRIPT), *args],
            env={
                "HOME": str(self.home),
                "PATH": f"{self.stubs}:/usr/bin:/bin",
                "STUB_OUT": str(self.out),
                **env,
            },
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    def seen(self, name: str) -> list[str]:
        return (self.out / name).read_text(encoding="utf-8").splitlines()


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@unix_only
def test_the_script_has_no_syntax_error() -> None:
    subprocess.run(["/bin/sh", "-n", str(SCRIPT)], check=True, timeout=30)  # noqa: S603


@unix_only
def test_first_start_makes_private_folders_and_a_password_that_is_never_printed(
    world: World,
) -> None:
    done = world.run("status", "two words")

    assert done.returncode == 0, done.stderr
    assert done.stdout == "ready\n"  # nothing of the script or of the keyring: stdio stays clean
    password = (world.base / ".kp").read_text(encoding="utf-8")
    assert len(password) >= 40 and "\n" not in password
    assert password not in done.stdout + done.stderr
    assert world.seen("unlock") == [password]
    assert mode(world.base / ".kp") == 0o600
    for folder in (world.base, world.base / "data", world.base / "lists"):
        assert mode(folder) == 0o700
    assert sorted(p.name for p in world.base.iterdir()) == [".kp", "data", "lists"]
    assert world.seen("args")[-2:] == ["status", "two words"]
    assert re.fullmatch(r"telegram-reader@\d+\.\d+\.\d+", world.seen("args")[2])
    data, lists, runtime = world.seen("env")
    assert (data, lists) == (str(world.base / "data"), str(world.base / "lists"))
    assert not Path(runtime).exists()  # the short-lived folder is removed
    assert not list((world.base / "lists").iterdir())  # the lists are the person's to make


@unix_only
def test_a_second_start_keeps_the_password_and_repairs_loose_modes(world: World) -> None:
    assert world.run("status").returncode == 0
    password = (world.base / ".kp").read_bytes()
    (world.base / ".kp").chmod(0o644)
    world.base.chmod(0o755)

    assert world.run("status", STUB_EXIT="3").returncode == 3  # the reader's exit code

    assert (world.base / ".kp").read_bytes() == password
    assert mode(world.base / ".kp") == 0o600 and mode(world.base) == 0o700


@unix_only
def test_a_lost_password_file_beside_a_keyring_stops_the_start(world: World) -> None:
    keyrings = world.base / "data" / "keyrings"
    keyrings.mkdir(parents=True)
    (keyrings / "login.keyring").write_bytes(b"made up")

    done = world.run("status")

    assert done.returncode != 0 and done.stdout == ""
    assert ".kp" in done.stderr
    assert not (world.base / ".kp").exists()
    assert not (world.out / "args").exists()


@unix_only
def test_another_folder_can_be_named(world: World, tmp_path: Path) -> None:
    other = tmp_path / "volume with spaces"
    assert world.run("status", TG_READER_HOME=str(other)).returncode == 0
    assert (other / ".kp").is_file()
    assert not world.base.exists()


@unix_only
def test_the_installed_reader_is_used_when_there_is_one(world: World) -> None:
    shutil.copy(world.stubs / "uvx", world.stubs / "tg-reader")

    assert world.run("serve").returncode == 0

    assert world.seen("args") == ["serve"]


def test_the_image_has_no_secret_and_pins_the_version_of_the_script() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")
    pin = re.search(r"^ARG READER_VERSION=(\S+)$", text, re.MULTILINE)
    assert pin is not None
    script = SCRIPT.read_text(encoding="utf-8")
    assert f"TG_READER_VERSION:-{pin[1]}" in script
    assert not re.search(r"(?i)api_hash|api_id|session=|password=|\.kp\b", text)


def test_the_guide_points_to_both_files() -> None:
    guide = (ROOT / "docs" / "container.md").read_text(encoding="utf-8")
    assert "(container/Dockerfile)" in guide
    assert "(container/tg-reader-container.sh)" in guide
    assert "MCP_TIMEOUT=120000" in guide


def test_the_image_installs_the_reader_with_compiled_bytecode() -> None:
    """The .pyc files are in the image, so a container that is made again does not build them."""
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "uv tool install --compile-bytecode " in text


@unix_only
def test_two_first_starts_at_once_end_with_one_password(world: World) -> None:
    """The second start runs whole while the first one makes its password, before it puts it
    in place. The first must then take the password that is there."""
    (world.stubs / "base64").write_text(
        f'''#!/bin/sh
if [ ! -e "$STUB_OUT/second" ]; then
    : >"$STUB_OUT/second"
    /bin/sh "{SCRIPT}" status >/dev/null || exit 1
    cp "$TG_READER_HOME/.kp" "$STUB_OUT/first-in-place"
fi
exec /usr/bin/base64
''',
        encoding="utf-8",
    )
    (world.stubs / "base64").chmod(0o755)

    done = world.run("status", TG_READER_HOME=str(world.base))

    assert done.returncode == 0, done.stderr
    password = (world.base / ".kp").read_bytes()
    assert password == (world.out / "first-in-place").read_bytes()
    assert (world.out / "unlock").read_bytes() == password  # the later start used it too
    assert sorted(p.name for p in world.base.iterdir()) == [".kp", "data", "lists"]


@unix_only
def test_a_folder_that_cannot_publish_the_password_stops_with_a_line(world: World) -> None:
    (world.stubs / "ln").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    (world.stubs / "ln").chmod(0o755)

    done = world.run("status")

    assert done.returncode != 0 and done.stdout == ""
    assert "hard links" in done.stderr
    assert not list(world.base.glob(".kp*"))
    assert not (world.out / "args").exists()


@unix_only
@pytest.mark.parametrize(
    ("answer", "says", "never"),
    [
        ("true", "does not open", "try again"),
        ("none", "try again before you change anything", "password"),
    ],
    ids=["wrong password", "no answer"],
)
def test_a_keyring_that_is_not_unlocked_gets_one_line_after_20_seconds(
    world: World, answer: str, says: str, never: str
) -> None:
    done = world.run("serve", STUB_LOCKED=answer)

    assert done.stdout == "ready\n"  # the reader still starts and stdout stays clean
    assert done.stderr.count("\n") == 1
    assert says in done.stderr and never not in done.stderr
    assert (world.base / ".kp").read_text(encoding="utf-8") not in done.stderr
    assert world.seen("clock") == ["20"]
    timeouts = [int(re.findall(r"--reply-timeout=(\d+)", line)[0]) for line in world.seen("asked")]
    assert max(timeouts) <= 20000 and timeouts[-1] >= 1000


@unix_only
@pytest.mark.parametrize("busy", ["none", "true"], ids=["not up yet", "still locked"])
def test_a_slow_keyring_gets_no_line(world: World, busy: str) -> None:
    done = world.run("status", STUB_BUSY=busy, STUB_BUSY_FOR="12")

    assert done.stderr == ""
    assert world.seen("clock") == ["12"]  # no wait after the answer


@unix_only
def test_an_unlocked_keyring_says_nothing(world: World) -> None:
    assert world.run("status").stderr == ""


def test_the_image_has_a_first_process_that_collects_ended_ones() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert re.search(r"apt-get install .*\btini\b", text)
    assert 'ENTRYPOINT ["/usr/bin/tini", "--"]' in text


def test_the_pins_are_the_version_of_the_project() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    version = project["project"]["version"]
    assert f"ARG READER_VERSION={version}\n" in DOCKERFILE.read_text(encoding="utf-8")
    assert f"TG_READER_VERSION:-{version}}}" in SCRIPT.read_text(encoding="utf-8")
