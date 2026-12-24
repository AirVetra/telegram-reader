"""Spec 036, slice 5: the limits of the attachment reader on Windows, with a fake `kernel32`.
The real job object runs only on Windows, where `scripts/job_probe.py` checks it in CI."""

import ctypes
import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from attachment_scene import ANNA_SCENE, add_scene
from default_access_world import CREDS
from fakes import FakeTelegram

from tg_reader import (
    attachment_child,
    attachment_extract,
    attachments,
    errors,
    platforms,
    secrets_store,
    service,
    windows_job,
)
from tg_reader.waits import FloodWaiter

PROBE = Path(__file__).resolve().parent.parent / "scripts" / "job_probe.py"


class FakeKernel32:
    """Records the calls; `fail` names the one that returns 0."""

    def __init__(self, fail: str | None = None) -> None:
        self.fail = fail
        self.calls: list[str] = []
        self.info: windows_job.ExtendedLimits | None = None

    def _done(self, name: str, result: int = 1) -> int:
        self.calls.append(name)
        return 0 if name == self.fail else result

    def CreateJobObjectW(self, attributes: object, name: object) -> int:  # noqa: N802
        assert (attributes, name) == (None, None)  # unnamed: nobody else can open it
        return self._done("create", 77)

    def SetInformationJobObject(  # noqa: N802
        self, job: int, kind: int, info: Any, size: int
    ) -> int:
        assert (job, kind, size) == (77, 9, ctypes.sizeof(windows_job.ExtendedLimits))
        self.info = info._obj
        return self._done("set")

    def GetCurrentProcess(self) -> int:  # noqa: N802
        return -1

    def AssignProcessToJobObject(self, job: int, process: int) -> int:  # noqa: N802
        assert (job, process) == (77, -1)
        return self._done("assign")

    def CloseHandle(self, job: int) -> int:  # noqa: N802
        assert job == 77
        return self._done("close")


@pytest.mark.skipif(ctypes.sizeof(ctypes.c_void_p) != 8, reason="64-bit layout")
def test_the_structure_has_the_size_windows_expects() -> None:
    assert ctypes.sizeof(windows_job.ExtendedLimits) == 144


def test_the_process_limits_itself_and_gives_up_the_handle() -> None:
    fake = FakeKernel32()
    windows_job.limit_self(fake, cpu_seconds=35, memory_bytes=1000)
    assert fake.calls == ["create", "set", "assign", "close"]
    assert fake.info is not None
    basic = fake.info.basic
    assert basic.limit_flags == 0x2 | 0x8 | 0x100  # CPU time, one process, memory
    assert basic.per_process_user_time == 35 * 10_000_000  # ticks of 100 ns
    assert basic.active_process_limit == 1
    assert fake.info.process_memory_limit == 1000


@pytest.mark.parametrize(
    ("fail", "calls"),
    [
        ("create", ["create"]),
        ("set", ["create", "set", "close"]),
        ("assign", ["create", "set", "assign", "close"]),
        ("close", ["create", "set", "assign", "close"]),
    ],
)
def test_any_failed_step_means_no_limits(fail: str, calls: list[str]) -> None:
    fake = FakeKernel32(fail)
    with pytest.raises(windows_job.NoLimits):
        windows_job.limit_self(fake, cpu_seconds=35, memory_bytes=1000)
    assert fake.calls == calls


def windows(monkeypatch: pytest.MonkeyPatch, fake: FakeKernel32) -> None:
    monkeypatch.setattr(platforms, "system", lambda: "windows")
    monkeypatch.setattr(windows_job, "kernel32", lambda: fake)


def test_on_windows_the_child_uses_the_job(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeKernel32()
    windows(monkeypatch, fake)
    attachment_child.set_limits()
    assert fake.info is not None
    assert fake.info.process_memory_limit == 1024 * 1024 * 1024
    assert fake.info.basic.per_process_user_time == attachment_child.CPU_SECONDS * 10_000_000


def test_without_limits_the_child_answers_and_reads_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    windows(monkeypatch, FakeKernel32("assign"))
    stdin = io.TextIOWrapper(io.BytesIO(b"pdf 1\nfile bytes"))
    monkeypatch.setattr(sys, "stdin", stdin)
    attachment_child.main()
    assert json.loads(capsys.readouterr().out) == {"ok": False, "why": "no_limits"}
    assert stdin.buffer.tell() == 0


def test_the_child_environment_per_system(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SYSTEMROOT", "C:\\Windows")
    monkeypatch.setenv("TG_READER_CANARY", "secret")
    monkeypatch.setattr(platforms, "system", lambda: "windows")
    assert attachment_child._environment() == {"SYSTEMROOT": "C:\\Windows"}
    for other in ("macos", "linux"):
        monkeypatch.setattr(platforms, "system", lambda name=other: name)
        assert attachment_child._environment() == {}


@pytest.mark.skipif(sys.platform == "win32", reason="the probe runs for real there, in CI")
def test_the_probe_refuses_to_run_off_windows() -> None:
    done = subprocess.run(  # noqa: S603 - our own script
        [sys.executable, str(PROBE)], capture_output=True, text=True, timeout=60
    )
    assert (done.returncode, done.stdout) == (1, "The job probe runs on Windows only.\n")


# --- the parent (slice 7) --------------------------------------------------------------------

# The real child code on any system, with a job object that cannot be made.
NO_JOB = """
from tg_reader import attachment_child, platforms, windows_job

def refuse():
    raise windows_job.NoLimits("test")

platforms.system = lambda: "windows"
windows_job.kernel32 = refuse
attachment_child.main()
"""


@pytest.mark.parametrize("kind", ["pdf", "docx", "xlsx", "pptx"])
async def test_a_child_without_limits_is_not_reported_as_a_damaged_file(
    monkeypatch: pytest.MonkeyPatch, kind: attachments.Kind
) -> None:
    argv = [sys.executable, "-I", "-B", "-c", NO_JOB]
    monkeypatch.setattr(attachment_child, "_argv", lambda: argv)
    with pytest.raises(attachment_extract.NoLimits):
        await attachment_child.run_in_child(kind, b"file bytes", 1, 30)


@pytest.mark.parametrize("message", [70, 72], ids=["pdf", "docx"])
async def test_the_tool_says_that_the_file_was_not_opened(message: int) -> None:
    secrets_store.save(CREDS)
    fake = FakeTelegram()
    add_scene(fake)

    async def no_limits(*args: object) -> attachment_extract.Extracted:
        raise attachment_extract.NoLimits

    result = await service.attachment_text(
        ANNA_SCENE.chat_id,
        [message, 71],
        None,
        lambda _creds: fake,
        FloodWaiter(),
        extractor=no_limits,
    )
    notices = {item.message.id: item.notice for item in result.items}
    # A plain text file needs no child process, so it is still read.
    assert notices == {message: errors.NOT_OPENED_NO_LIMITS, 71: None}
    assert "not opened" in errors.NOT_OPENED_NO_LIMITS
