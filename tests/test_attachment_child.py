"""Spec 023, slice 2: the child process for PDF and DOCX (technical spec 2.5). Real subprocesses
on small synthetic files; no network, no account.
"""

import asyncio
import contextlib
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest
from attachment_files import (
    all_blank_pdf,
    bomb_docx,
    build_pdf,
    contract_pdf,
    dtd_docx,
    fake_pdf,
    ole_password_file,
    rc4_locked_pdf,
    report_docx,
    row,
    text_cell,
    worksheet,
    xlsx,
)
from conftest import unix_only

from tg_reader import attachment_child, attachment_extract, attachments

if sys.platform != "win32":
    import resource


def code_for(script: str) -> list[str]:
    """A child variant (a test hook that lives here, not in src/): the same interpreter flags."""
    return [sys.executable, "-I", "-B", "-c", script]


def use(monkeypatch: pytest.MonkeyPatch, script: str) -> None:
    monkeypatch.setattr(attachment_child, "_argv", lambda: code_for(script))


@pytest.fixture
def pids(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The process ids of the children started; any still running at the end is killed."""
    started: list[int] = []
    real = asyncio.create_subprocess_exec

    async def spy(*args: object, **kwargs: object) -> asyncio.subprocess.Process:
        proc = await real(*args, **kwargs)  # type: ignore[arg-type]
        started.append(proc.pid)
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)
    yield started
    for pid in started:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, 9)


def is_gone(pid: int) -> bool:
    """No process (a zombie that is not awaited still counts as present)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


# --- reading real files ----------------------------------------------------------------------


async def test_pdf_read_in_the_child() -> None:
    got = await attachment_child.run_in_child("pdf", contract_pdf(), 1, 30)
    assert got == attachment_extract.Extracted(
        "[page 1]\nPayment is due in 30 days.\n[page 2]\nSigned by both sides.", 2, 66
    )


async def test_docx_read_in_the_child() -> None:
    got = await attachment_child.run_in_child("docx", report_docx(), 1, 30)
    assert got.text.startswith("Quarter results are good.\nNorth | 12")
    assert got.pages is None and got.total == len(got.text)


async def test_child_returns_the_part_from_start_with_the_whole_length() -> None:
    got = await attachment_child.run_in_child("pdf", contract_pdf(), 10, 30)
    assert got.text == "[page 1]\nPayment is due in 30 days.\n[page 2]\nSigned by both sides."[9:]
    assert got.total == 66
    past = await attachment_child.run_in_child("pdf", contract_pdf(), 67, 30)
    assert (past.text, past.total) == ("", 66)


async def test_child_part_is_at_most_one_window() -> None:
    page = "x" * 200
    pdf = build_pdf([page] * 100)
    got = await attachment_child.run_in_child("pdf", pdf, 1, 30)
    assert len(got.text) == attachments.WINDOW
    assert got.total is not None and got.total > attachments.WINDOW


@pytest.mark.parametrize(
    ("kind", "data", "error"),
    [
        ("pdf", all_blank_pdf(), attachment_extract.NoText),
        ("pdf", rc4_locked_pdf(), attachment_extract.PasswordProtected),
        ("pdf", fake_pdf(), attachment_extract.Damaged),
        ("docx", dtd_docx(), attachment_extract.Damaged),
        ("docx", ole_password_file(), attachment_extract.PasswordProtected),
        ("docx", bomb_docx(), attachment_extract.TooBigOpened),
    ],
)
async def test_the_four_failures_come_back_as_their_exceptions(
    kind: attachments.Kind, data: bytes, error: type[Exception]
) -> None:
    with pytest.raises(error):
        await attachment_child.run_in_child(kind, data, 1, 30)


async def test_unknown_kind_or_header_is_damaged() -> None:
    with pytest.raises(attachment_extract.Damaged):
        await attachment_child.run_in_child("text", b"abc", 1, 30)  # type: ignore[arg-type]


@pytest.mark.skipif(sys.platform != "darwin", reason="the two names are what macOS adds")
async def test_child_environment_is_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TG_READER_CANARY", "secret")
    use(
        monkeypatch,
        "import os, json; print(json.dumps({'ok': True, 'total': 0, 'pages': None,"
        " 'text': ','.join(sorted(os.environ))}))",
    )
    got = await attachment_child.run_in_child("pdf", b"", 1, 30)
    # Python itself and macOS add these two; nothing of ours (no HOME, PATH or canary) comes in.
    assert got.text == "LC_CTYPE,__CF_USER_TEXT_ENCODING"


async def test_a_very_deep_xml_part_gets_an_answer_or_a_refusal() -> None:
    """200,000 nested elements in one part: the child ends with an answer or a refusal, and
    the parent does not fail (a crashed child already comes back as `Damaged`)."""
    deep = "<x>" * 200_000 + "</x>" * 200_000
    data = xlsx([("S", "", worksheet(row(1, text_cell("A1", "x")), extra=deep))])
    try:
        got = await attachment_child.run_in_child("xlsx", data, 1, 60)
    except (
        attachment_extract.NoText,
        attachment_extract.PasswordProtected,
        attachment_extract.Damaged,
        attachment_extract.TooBigOpened,
    ):
        return
    assert got.text.startswith("[sheet: S]")


# --- the deadline ------------------------------------------------------------------------------


@unix_only
async def test_child_killed_on_deadline(monkeypatch: pytest.MonkeyPatch, pids: list[int]) -> None:
    """Row s: a child that never answers is killed at the deadline and is gone (not a zombie)."""
    use(monkeypatch, "import time; time.sleep(60)")
    with pytest.raises(TimeoutError):
        await attachment_child.run_in_child("pdf", b"data", 1, 0.3)
    assert len(pids) == 1
    assert is_gone(pids[0])


@unix_only
async def test_real_child_with_a_tiny_deadline_leaves_no_process(pids: list[int]) -> None:
    with pytest.raises(TimeoutError):
        await attachment_child.run_in_child("pdf", contract_pdf(), 1, 0.001)
    assert len(pids) == 1
    assert is_gone(pids[0])


@unix_only
async def test_child_killed_on_cancel(monkeypatch: pytest.MonkeyPatch, pids: list[int]) -> None:
    use(monkeypatch, "import time; time.sleep(60)")
    task = asyncio.create_task(attachment_child.run_in_child("pdf", b"data", 1, 60))
    await asyncio.sleep(0.5)  # the child is started and waiting
    assert len(pids) == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert is_gone(pids[0])


async def test_slow_reader_of_a_big_file_does_not_block_the_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A child that never reads its input: the feeding stops at the deadline, no hang."""
    use(monkeypatch, "import time; time.sleep(60)")
    with pytest.raises(TimeoutError):
        await attachment_child.run_in_child("pdf", b"x" * (20 * 1024 * 1024), 1, 0.5)


# --- a bad end ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "script",
    [
        "print('not json')",
        "print('[1, 2]')",
        'print(\'{"ok": true, "total": "many", "pages": null, "text": ""}\')',
        'print(\'{"ok": false, "why": "other"}\')',
        "pass",  # no line at all
        "import os, signal; os.kill(os.getpid(), signal.SIGKILL)",
        'import sys; print(\'{"ok": true, "total": 1, "pages": null, "text": "a"}\'); sys.exit(3)',
        "print('x' * 2_000_000)",  # over the 1 MB cap
    ],
)
async def test_bad_end_is_damaged_with_the_fixed_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, script: str
) -> None:
    use(monkeypatch, script)
    with caplog.at_level(logging.WARNING), pytest.raises(attachment_extract.Damaged):
        await attachment_child.run_in_child("pdf", b"secret-name.pdf bytes", 1, 30)
    assert [r.getMessage() for r in caplog.records] == ["attachment reader ended without an answer"]


async def test_failure_to_start_is_not_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(attachment_child, "_argv", lambda: ["/nonexistent/python"])
    with pytest.raises(OSError):
        await attachment_child.run_in_child("pdf", b"", 1, 30)


# --- the limits --------------------------------------------------------------------------------


def run_variant(script: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - our own interpreter and our own script
        [*code_for(script), *args], capture_output=True, text=True, timeout=60, env={}
    )


@unix_only
def test_the_limits_are_set() -> None:
    done = run_variant(
        "import resource; from tg_reader.attachment_child import set_limits; set_limits();"
        "print(resource.getrlimit(resource.RLIMIT_CPU), resource.getrlimit(resource.RLIMIT_FSIZE),"
        " resource.getrlimit(resource.RLIMIT_CORE))"
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "(35, 35) (0, 0) (0, 0)"
    assert resource.getrlimit(resource.RLIMIT_FSIZE) != (0, 0)  # only the child is limited


@unix_only
def test_the_child_cannot_write_a_file(tmp_path: Path) -> None:
    """RLIMIT_FSIZE = 0 on this system: a write of even one byte fails (SIGXFSZ is ignored by
    Python, so the call fails with an OSError instead of ending the process)."""
    target = tmp_path / "out.txt"
    done = run_variant(
        "import sys\n"
        "from tg_reader.attachment_child import set_limits\n"
        "set_limits()\n"
        "try:\n"
        "    with open(sys.argv[1], 'w') as f:\n"
        "        f.write('x')\n"
        "except OSError as exc:\n"
        "    print('failed', exc.errno)\n"
        "else:\n"
        "    print('written')\n",
        str(target),
    )
    assert done.stdout.strip().startswith("failed"), (done.returncode, done.stdout, done.stderr)
    assert not target.exists() or target.stat().st_size == 0
