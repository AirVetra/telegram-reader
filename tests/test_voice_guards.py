"""Spec 044, slice 6: guards on the source and on the README text of voice text."""

import ast
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src" / "tg_reader"
PACKAGES = {"sherpa_onnx", "av", "numpy"}


def sources() -> dict[str, str]:
    return {p.name: p.read_text(encoding="utf-8") for p in SRC.rglob("*.py")}


def test_no_module_imports_the_engine_with_a_statement() -> None:
    for name, text in sources().items():
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Import):
                assert not {a.name.split(".")[0] for a in node.names} & PACKAGES, name
            elif isinstance(node, ast.ImportFrom):
                assert (node.module or "").split(".")[0] not in PACKAGES, name


def test_starting_the_server_loads_no_engine_package() -> None:
    code = (
        "import sys, tg_reader.server, tg_reader.cli\n"
        "from tg_reader import voice_model\n"
        "voice_model.LocalEngine().problem()\n"
        f"print(sorted(set(sys.modules) & {PACKAGES!r}))"
    )
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring"},
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "[]"


def test_the_reader_never_marks_as_played_or_asks_telegram_for_text() -> None:
    for name, text in sources().items():
        for word in ("readMessageContents", "ReadMessageContents", "TranscribeAudio"):
            assert word not in text, (name, word)


def test_a_call_writes_no_file() -> None:
    texts = sources()
    for name in ("voice.py", "voice_child.py"):
        for word in ("write_bytes", "write_text", "tempfile", "mkstemp", "open_file"):
            assert word not in texts[name], (name, word)


def test_only_the_model_setup_uses_the_network_library() -> None:
    users = [name for name, text in sources().items() if "urllib.request" in text]
    assert users == ["voice_model.py"]


def readme_section() -> str:
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    return readme.split("\n### Voice text\n")[1].split("\n### ")[0]


def test_the_readme_explains_the_model_and_names_the_licences() -> None:
    """Spec 046: the explanation, and no step with the extra or a restart."""
    text = " ".join(readme_section().split())
    for words in ("--extra voice", "Quit the app fully", "switch it on", "off by default"):
        assert words.casefold() not in text.casefold(), words
    for words in (
        "#### The speech model",
        "a speech recognition program by NVIDIA",
        "1.6 GB of memory",
        "a few seconds",
        "25 European languages",
        "can contain errors",
        "No restart is needed",
        "voice_model_download",
        "tg-reader voice setup",
        "tg-reader voice status",
        "tg-reader voice remove",
        "672 MB",
        "CC-BY-4.0",
        "NVIDIA",
        "Silero VAD",
        "MIT",
        "Accuracy on many real voices is not measured",
        "not tried through a real client on Windows and Linux",
    ):
        assert words in text, words


def test_the_no_file_limit_is_claimed_for_macos_and_linux_only() -> None:
    assert "On macOS and Linux the helper process cannot write files" in readme_section()
    assert "On Windows no limit does that" in readme_section()
    assert "Only the first 5 minutes of this message were read." in (REPO / "README.md").read_text(
        encoding="utf-8"
    )
