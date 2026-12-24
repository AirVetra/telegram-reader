"""Prove on Windows that the attachment reader limits itself (spec 036, slice 5).

Run it with the interpreter of an environment where the package is installed, not from the
source tree: `<env>\\Scripts\\python.exe -I scripts/job_probe.py`. It reads only the synthetic
files of the tests, prints one line per check and exits 1 if one fails.
"""

import asyncio
import ctypes
import json
import os
import subprocess
import sys
import time
from pathlib import Path

TIMEOUT = 90  # seconds for one child
FLAGS = 0x2 | 0x8 | 0x100  # CPU time, active processes, process memory


def inner(mode: str) -> None:
    """What one child process does. It uses the installed package."""
    from tg_reader import attachment_child, windows_job

    if mode == "no_limits":

        def refuse(*args: object, **kwargs: object) -> None:
            raise windows_job.NoLimits("probe")

        windows_job.limit_self = refuse
        attachment_child.main()
        return
    if mode == "cpu":
        attachment_child.CPU_SECONDS = 2
    attachment_child.set_limits()
    if mode == "report":
        info = windows_job.ExtendedLimits()
        dll = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        dll.QueryInformationJobObject(None, 9, ctypes.byref(info), ctypes.sizeof(info), None)
        print(
            json.dumps(
                {
                    "flags": info.basic.limit_flags,
                    "cpu": info.basic.per_process_user_time,
                    "active": info.basic.active_process_limit,
                    "memory": info.process_memory_limit,
                    "pid": os.getpid(),
                }
            )
        )
    elif mode == "memory":
        print("started", flush=True)
        try:
            bytearray(attachment_child.MEMORY_BYTES + 100 * 1024 * 1024)
        except MemoryError:
            print("stopped")
        else:
            print("allocated")
    elif mode == "cpu":
        print("started", flush=True)
        end = time.monotonic() + TIMEOUT
        while time.monotonic() < end:
            pass
        print("still running")
    elif mode == "spawn":
        print("started", flush=True)
        base = getattr(sys, "_base_executable", sys.executable)  # no launcher in between
        try:
            done = subprocess.run([base, "-c", "print('child')"], capture_output=True)  # noqa: S603
        except OSError:
            print("stopped")
        else:
            print("second process" if done.stdout.strip() == b"child" else "stopped")
    elif mode == "sleep":
        print(os.getpid(), flush=True)
        time.sleep(60)


def argv(mode: str) -> list[str]:
    return [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "inner", mode]


def run(mode: str, stdin: bytes = b"") -> tuple[int, str, str]:
    env = {"SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows")}
    done = subprocess.run(  # noqa: S603 - this script again
        argv(mode), input=stdin, capture_output=True, timeout=TIMEOUT, env=env
    )
    out = done.stdout.decode("utf-8", "replace").strip()
    return done.returncode, out, done.stderr.decode("utf-8", "replace")[-600:]


def alive(pid: int) -> bool:
    dll = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    dll.OpenProcess.restype = ctypes.c_void_p
    handle = dll.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return False
    try:
        return bool(dll.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 0x102)  # WAIT_TIMEOUT
    finally:
        dll.CloseHandle(ctypes.c_void_p(handle))


def check_tree_is_gone() -> tuple[bool, str]:
    """Kill the started process as the reader does at the deadline; the interpreter must go."""
    proc = subprocess.Popen(argv("sleep"), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)  # noqa: S603
    assert proc.stdout is not None  # noqa: S101 - PIPE was asked
    pid = int(proc.stdout.readline())
    proc.kill()
    proc.wait(timeout=10)
    end = time.monotonic() + 5
    while alive(pid) and time.monotonic() < end:
        time.sleep(0.1)
    left = alive(pid)
    launcher = "a launcher" if pid != proc.pid else "no launcher"
    if left:
        os.kill(pid, 9)
    return not left, f"{launcher} in between; interpreter {'still alive' if left else 'gone'}"


def check_reading() -> tuple[bool, str]:
    """The installed reader reads a PDF, DOCX, XLSX and PPTX under the limits."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))
    from attachment_files import budget_xlsx, contract_pdf, deck_pptx, report_docx

    from tg_reader import attachment_child

    files = (
        ("pdf", contract_pdf(), "Payment"),
        ("docx", report_docx(), "Quarter"),
        ("xlsx", budget_xlsx(), "Rent"),
        ("pptx", deck_pptx(), "Plan"),
    )
    seen = []
    for kind, data, word in files:
        got = asyncio.run(attachment_child.run_in_child(kind, data, 1, TIMEOUT))  # type: ignore[arg-type]
        seen.append(word in got.text)
    return all(seen), f"read: {seen}"


def checks() -> list[tuple[str, bool, str]]:
    from tg_reader import attachment_child

    results: list[tuple[str, bool, str]] = []

    def add(name: str, ok: bool, detail: object) -> None:
        results.append((name, ok, str(detail)))
        mark = "ok  " if ok else "FAIL"
        print(f"{mark} {name}: {detail}", flush=True)  # kept if a later check dies

    code, out, err = run("report")
    try:
        info = json.loads(out)
        ok = (
            info["flags"] == FLAGS
            and info["cpu"] == attachment_child.CPU_SECONDS * 10_000_000
            and info["active"] == 1
            and info["memory"] == attachment_child.MEMORY_BYTES
        )
    except (ValueError, KeyError):
        ok = False
    add("limits are set in the reading interpreter", ok, (code, out, err))
    code, out, err = run("memory")
    stopped = out.split() == ["started", "stopped"] or (out == "started" and code != 0)
    add("over the memory limit is stopped", stopped, (code, out, err))
    code, out, err = run("cpu")
    add("over the CPU limit is stopped", code != 0 and out == "started", (code, out, err))
    code, out, err = run("spawn")
    stopped = out.split() == ["started", "stopped"] or (out == "started" and code != 0)
    add("no second process", stopped, (code, out, err))
    code, out, err = run("no_limits", b"pdf 1\nbytes")
    add(
        "a failed job answers no_limits",
        out == '{"ok": false, "why": "no_limits"}',
        (code, out, err),
    )
    add("no process is left after the kill", *check_tree_is_gone())
    add("the installed child reads under the limits", *check_reading())
    return results


def main() -> int:
    if sys.platform != "win32":
        print("The job probe runs on Windows only.")
        return 1
    if sys.argv[1:2] == ["inner"]:
        inner(sys.argv[2])
        return 0
    import tg_reader

    print(f"Python {sys.version.split()[0]}, package from {Path(tg_reader.__file__).parent}")
    return 0 if all(ok for _, ok, _ in checks()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
