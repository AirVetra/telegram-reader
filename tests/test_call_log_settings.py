"""Isolation guards of the call log (spec 020): nothing moves the log, nobody else imports it."""

import importlib.util
import re
import sys
from pathlib import Path

import pytest

from tg_reader import call_log, platforms

SRC = Path(__file__).resolve().parent.parent / "src" / "tg_reader"
ALLOWED_IMPORTERS = {"server.py", "status.py", "calls.py"}


def sources() -> list[Path]:
    return sorted(SRC.rglob("*.py"))


def test_default_folder_is_never_imported_by_name() -> None:
    bad = [
        p
        for p in sources()
        if re.search(r"import[^\n]*\bdefault_folder\b", p.read_text(encoding="utf-8"))
    ]
    assert bad == []


def test_default_folder_is_never_a_default_argument() -> None:
    bad = [
        p
        for p in sources()
        if re.search(r"=\s*[\w.]*default_folder\(\)\s*[,)]", p.read_text(encoding="utf-8"))
    ]
    # call_log.py defines it; a call inside a signature is the only thing this pattern matches
    assert bad == []


def test_only_three_modules_import_call_log() -> None:
    pattern = re.compile(
        r"^\s*(from\s+tg_reader(\.\w+)*\s+import\s+[^\n]*\bcall_log\b|"
        r"from\s+tg_reader\.call_log\b|import\s+tg_reader\.call_log\b|"
        r"from\s+\.+(call_log|\s+import[^\n]*call_log)\b)",
        re.M,
    )
    users = {
        p.name
        for p in sources()
        if p.name != "call_log.py" and pattern.search(p.read_text(encoding="utf-8"))
    }
    assert users <= ALLOWED_IMPORTERS


def test_no_environment_variable_moves_the_log(monkeypatch: pytest.MonkeyPatch) -> None:
    text = (SRC / "call_log.py").read_text(encoding="utf-8")
    assert "environ" not in text and "getenv" not in text
    for name in ("TG_READER_LOG_DIR", "TG_FAKE_READER_LOG_DIR", "TG_READER_LOG_FOLDER"):
        monkeypatch.setenv(name, "/elsewhere")
    # The conftest patch hides the real function: load a fresh copy of the module.
    spec = importlib.util.spec_from_file_location("call_log_fresh", SRC / "call_log.py")
    assert spec is not None and spec.loader is not None
    fresh = importlib.util.module_from_spec(spec)
    sys.modules["call_log_fresh"] = fresh  # dataclasses look the module up by name
    try:
        spec.loader.exec_module(fresh)
        assert fresh.default_folder() == platforms.log_folder()
    finally:
        del sys.modules["call_log_fresh"]


def test_the_conftest_guard_points_the_default_folder_into_tmp(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    folder = call_log.default_folder()
    assert folder.parent.parent == tmp_path_factory.getbasetemp()
    assert tmp_path not in folder.parents
