"""Spec 015: the record of known chats (tech spec 2.3, 2.4, 4.1 "Record units")."""

import asyncio
import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path

import pytest
from conftest import unix_only

from tg_reader import errors, known_chats
from tg_reader.known_chats import MISSING, Record, RecordProblem, ensure_record, load_record

NOW = datetime(2026, 12, 18, 9, 30, 0, tzinfo=UTC)
LATER = datetime(2026, 12, 19, 10, 0, 0, tzinfo=UTC)
ACCOUNT = 123456789
EXACT = (
    b'{"version": 1, "account": 123456789, "review_day": "2026-12-18T09:30:00Z",'
    b' "chats": [-1001, 42, 77]}'
)


def seed(path: Path, chats: list[int], when: datetime = NOW, account: int = ACCOUNT):  # type: ignore[no-untyped-def]
    return asyncio.run(ensure_record(path, account, chats, when))


def tmp_files(folder: Path) -> list[str]:
    return [p.name for p in folder.iterdir() if p.name.startswith("known-chats.json.tmp.")]


def test_create_writes_the_exact_json(tmp_path: Path) -> None:
    path = tmp_path / "known-chats.json"
    result = seed(path, [77, -1001, 42, 42])
    assert result == Record(frozenset({-1001, 42, 77}), NOW)
    assert path.read_bytes() == EXACT
    assert tmp_files(tmp_path) == []


@unix_only
def test_record_file_mode_600(tmp_path: Path) -> None:
    path = tmp_path / "known-chats.json"
    old = os.umask(0)  # so the umask cannot hide a missing mode
    try:
        seed(path, [1])
    finally:
        os.umask(old)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_record_not_rewritten_on_second_call(tmp_path: Path) -> None:
    path = tmp_path / "known-chats.json"
    seed(path, [1, 2])
    before, inode = path.read_bytes(), path.stat().st_ino
    again = seed(path, [1, 2, 3], LATER)
    assert path.read_bytes() == before
    assert path.stat().st_ino == inode
    assert isinstance(again, Record)
    assert again.chats == frozenset({1, 2})


def test_competing_writer_keeps_winner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "known-chats.json"
    winner = EXACT.replace(b"[-1001, 42, 77]", b"[5]")
    real_link = os.link

    def racing_link(src: str | Path, dst: str | Path) -> None:
        Path(dst).write_bytes(winner)  # the other process wins between steps 2 and 3
        real_link(src, dst)

    monkeypatch.setattr(known_chats.os, "link", racing_link)
    result = seed(path, [1, 2, 3])
    assert path.read_bytes() == winner
    assert result == Record(frozenset({5}), NOW)
    assert tmp_files(tmp_path) == []


def test_fsync_failure_leaves_no_final_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "known-chats.json"

    def boom(_fd: int) -> None:
        raise OSError("crash")

    monkeypatch.setattr(known_chats.os, "fsync", boom)
    assert seed(path, [1]) == RecordProblem(known_chats.REASON_NOT_SAVED)
    assert not path.exists()
    assert tmp_files(tmp_path) == []


def test_failing_link_is_cannot_be_saved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_: object) -> None:
        raise OSError("no links")

    monkeypatch.setattr(known_chats.os, "link", boom)
    assert seed(tmp_path / "known-chats.json", [1]) == RecordProblem("it cannot be saved")
    assert tmp_files(tmp_path) == []


@unix_only
def test_read_only_folder_is_cannot_be_saved(tmp_path: Path) -> None:
    folder = tmp_path / "ro"
    folder.mkdir()
    folder.chmod(0o500)
    try:
        assert seed(folder / "known-chats.json", [1]) == RecordProblem("it cannot be saved")
    finally:
        folder.chmod(0o700)
    assert list(folder.iterdir()) == []


def test_account_zero_is_a_problem_and_writes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "known-chats.json"
    assert seed(path, [1], account=0) == RecordProblem("the account is unknown")
    assert not path.exists()


def test_stale_temporary_file_is_removed_on_seed(tmp_path: Path) -> None:
    old = tmp_path / "known-chats.json.tmp.old"
    fresh = tmp_path / "known-chats.json.tmp.new"
    old.write_text("x")
    fresh.write_text("x")
    past = old.stat().st_mtime - 3600
    os.utime(old, (past, past))
    seed(tmp_path / "known-chats.json", [1])
    assert tmp_files(tmp_path) == ["known-chats.json.tmp.new"]


def test_empty_chats_list_is_valid(tmp_path: Path) -> None:
    path = tmp_path / "known-chats.json"
    assert seed(path, []) == Record(frozenset(), NOW)
    assert load_record(path, ACCOUNT) == Record(frozenset(), NOW)


def test_missing_file_is_missing_not_a_problem(tmp_path: Path) -> None:
    assert load_record(tmp_path / "known-chats.json", ACCOUNT) is MISSING


def doc(**changes: object) -> bytes:
    body: dict[str, object] = {
        "version": 1,
        "account": ACCOUNT,
        "review_day": "2026-12-18T09:30:00Z",
        "chats": [1, 2],
    }
    body.update(changes)
    return json.dumps(body).encode()


BAD: list[tuple[str, bytes, str]] = [
    ("zero-byte", b"", known_chats.REASON_EMPTY),
    ("truncated", EXACT[:40], known_chats.REASON_INVALID),
    ("not utf-8", b"\xff\xfe{", known_chats.REASON_INVALID),
    ("array", b"[1, 2]", known_chats.REASON_INVALID),
    ("unknown version", doc(version=2), known_chats.REASON_VERSION),
    ("bool version", doc(version=True), known_chats.REASON_INVALID),
    ("duplicate number", doc(chats=[1, 1]), known_chats.REASON_INVALID),
    ("unsorted", doc(chats=[2, 1]), known_chats.REASON_INVALID),
    ("bool chat", doc(chats=[True]), known_chats.REASON_INVALID),
    ("string chat", doc(chats=["1"]), known_chats.REASON_INVALID),
    ("chats not a list", doc(chats="1"), known_chats.REASON_INVALID),
    ("bool account", doc(account=True), known_chats.REASON_INVALID),
    ("extra key", doc(extra=1), known_chats.REASON_INVALID),
    ("bad day", doc(review_day="2026-12-18"), known_chats.REASON_INVALID),
    ("oversize", b" " * (known_chats.MAX_BYTES + 1), known_chats.REASON_INVALID),
    ("other account", doc(account=ACCOUNT + 1), known_chats.REASON_OTHER_ACCOUNT),
]


@pytest.mark.parametrize(("data", "reason"), [b[1:] for b in BAD], ids=[b[0] for b in BAD])
def test_bad_record_is_problem_not_missing(tmp_path: Path, data: bytes, reason: str) -> None:
    path = tmp_path / "known-chats.json"
    path.write_bytes(data)
    assert load_record(path, ACCOUNT) == RecordProblem(reason)
    before = path.read_bytes()
    assert seed(path, [9]) == RecordProblem(reason)  # never repaired, never rewritten
    assert path.read_bytes() == before


def test_other_account_record_is_problem(tmp_path: Path) -> None:
    path = tmp_path / "known-chats.json"
    seed(path, [1])
    assert load_record(path, ACCOUNT + 1) == RecordProblem(known_chats.REASON_OTHER_ACCOUNT)


def test_unreadable_path_is_a_problem(tmp_path: Path) -> None:
    folder = tmp_path / "known-chats.json"
    folder.mkdir()  # a directory cannot be read as a file
    assert load_record(folder, ACCOUNT) == RecordProblem(known_chats.REASON_UNREADABLE)


def test_record_problem_text() -> None:
    assert errors.record_problem("it cannot be saved") == (
        "The record of known chats (known-chats.json) cannot be used: it cannot be saved. "
        "No chat can be read until the owner fixes it. Deleting the file starts a new review "
        "day: every chat that exists then is open."
    )
    exc = errors.RecordProblem("the file is empty")
    assert (
        errors.message_for(exc) == errors.mcp_message_for(exc) == errors.record_problem(exc.reason)
    )


def test_two_concurrent_first_calls_end_with_one_record(tmp_path: Path) -> None:
    path = tmp_path / "known-chats.json"

    async def both() -> list[Record | RecordProblem]:
        return list(
            await asyncio.gather(
                ensure_record(path, ACCOUNT, [1], NOW), ensure_record(path, ACCOUNT, [1, 2], LATER)
            )
        )

    first, second = asyncio.run(both())
    assert first == second
    assert tmp_files(tmp_path) == []
