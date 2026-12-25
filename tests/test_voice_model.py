"""Spec 044, slice 4: the speech model on disk and the `voice` commands (AC-1 to AC-5). The fetch
is injected: nothing is downloaded and no test touches the network.
"""

import dataclasses
import hashlib
import io
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from conftest import unix_only

from tg_reader import cli, errors, platforms, voice, voice_model

CONTENT = {name: f"content of {name}".encode() for name in voice_model.NAMES}


def small_files() -> tuple[voice_model.ModelFile, ...]:
    return tuple(
        dataclasses.replace(
            item,
            size=len(CONTENT[item.name]),
            sha256=hashlib.sha256(CONTENT[item.name]).hexdigest(),
        )
        for item in voice_model.FILES
    )


@pytest.fixture(autouse=True)
def small(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(voice_model, "FILES", small_files())
    monkeypatch.setattr(voice_model, "extra_installed", lambda: True)


class Fetch:
    def __init__(self, broken: dict[str, bytes] | None = None, cut: str | None = None) -> None:
        self.urls: list[str] = []
        self.broken = broken or {}
        self.cut = cut

    @contextmanager
    def __call__(self, url: str) -> Iterator[io.BytesIO]:
        self.urls.append(url)
        name = url.rsplit("/", 1)[1]
        if name == self.cut:
            stream = io.BytesIO(CONTENT[name][:3])

            def fail(size: int = -1) -> bytes:
                if stream.tell():
                    raise ConnectionResetError
                return io.BytesIO.read(stream, size)

            stream.read = fail  # type: ignore[method-assign]
            yield stream
        else:
            yield io.BytesIO(self.broken.get(name, CONTENT[name]))


def setup(folder: Path, fetch: Fetch, **kwargs: object) -> tuple[int, list[str]]:
    said: list[str] = []
    return voice_model.setup(folder, fetch, said.append, **kwargs), said  # type: ignore[arg-type]


def status(folder: Path) -> list[str]:
    said: list[str] = []
    assert voice_model.status(folder, said.append) == 0
    return said


def test_setup_downloads_checks_and_says_ready(tmp_path: Path) -> None:
    folder = tmp_path / "models"
    fetch = Fetch()
    code, said = setup(folder, fetch)
    assert code == 0 and said[-1] == "Voice text is ready."
    assert any("MB" in line and "huggingface.co" in line for line in said)
    assert voice_model.ready(folder)
    assert (
        folder / voice.OPTIONS_FILE
    ).read_bytes() == b"SessionConfig.session.disable_prepacking=1\n"
    assert sorted(p.name for p in folder.iterdir()) == sorted(
        [*voice_model.NAMES, voice.OPTIONS_FILE]
    )
    assert "Speech model: ready" in status(folder)
    assert len(fetch.urls) == 5 and all(url.startswith("https://") for url in fetch.urls)


def test_a_second_setup_downloads_nothing(tmp_path: Path) -> None:
    setup(tmp_path, Fetch())
    again = Fetch()
    assert setup(tmp_path, again)[0] == 0 and again.urls == []


@pytest.mark.parametrize(
    "data",
    [CONTENT["joiner.int8.onnx"].upper(), CONTENT["joiner.int8.onnx"] + b"and more"],
    ids=["hash", "longer"],
)
def test_a_wrong_file_is_deleted(tmp_path: Path, data: bytes) -> None:
    code, said = setup(tmp_path, Fetch({"joiner.int8.onnx": data}))
    assert code == 1
    assert "The downloaded speech model is not the expected file, so it was deleted." in said
    assert not (tmp_path / "joiner.int8.onnx").exists()
    assert list(tmp_path.glob("*.part")) == []
    assert not voice_model.ready(tmp_path)


def test_an_interrupted_download(tmp_path: Path) -> None:
    code, said = setup(tmp_path, Fetch(cut="decoder.int8.onnx"))
    assert code == 1 and "did not finish" in said[-1]
    assert list(tmp_path.glob("*.part")) == []
    assert "Speech model: not ready" in status(tmp_path)
    assert setup(tmp_path, Fetch())[0] == 0 and voice_model.ready(tmp_path)


def test_ctrl_c_leaves_no_part_file(tmp_path: Path) -> None:
    seen: list[list[str]] = []

    class Stopped(io.BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            if self.tell():
                seen.append(sorted(p.name for p in tmp_path.glob("*.part")))
                raise KeyboardInterrupt
            return super().read(3)

    @contextmanager
    def stop(url: str) -> Iterator[io.BytesIO]:
        yield Stopped(CONTENT[url.rsplit("/", 1)[1]])

    with pytest.raises(KeyboardInterrupt):
        voice_model.setup(tmp_path, stop, lambda _line: None)
    assert seen == [[f"{voice.ENCODER_FILE}.part"]]  # it existed when the stop came
    assert list(tmp_path.glob("*.part")) == []


@unix_only
def test_the_options_file_is_not_written_through_a_link(tmp_path: Path) -> None:
    folder = tmp_path / "models"
    folder.mkdir()
    outside = tmp_path / "owners-own.txt"
    outside.write_text("keep")
    (folder / voice.OPTIONS_FILE).symlink_to(outside)
    assert setup(folder, Fetch())[0] == 0
    assert outside.read_text() == "keep"
    assert not (folder / voice.OPTIONS_FILE).is_symlink() and voice_model.ready(folder)
    assert list(folder.glob("*.part")) == []


def test_too_little_disk_space_downloads_nothing(tmp_path: Path) -> None:
    fetch = Fetch()
    code, said = setup(tmp_path, fetch, free=lambda _folder: 1000)
    assert code == 1 and fetch.urls == [] and "space" in said[-1]


def test_setup_without_the_extra_downloads_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(voice_model, "extra_installed", lambda: False)
    fetch = Fetch()
    code, said = setup(tmp_path, fetch)
    assert code == 1 and fetch.urls == [] and said == [errors.VOICE_UNAVAILABLE]


def test_remove_deletes_the_model_only(tmp_path: Path) -> None:
    folder = tmp_path / "models"
    setup(folder, Fetch())
    (folder / "owners-own.txt").write_text("keep")
    said: list[str] = []
    assert voice_model.remove(folder, said.append) == 0
    assert [p.name for p in folder.iterdir()] == ["owners-own.txt"]
    assert voice_model.remove(folder, said.append) == 0 and "no speech model" in said[-1]


def test_status_says_where_and_whether_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(voice_model, "extra_installed", lambda: False)
    said = status(tmp_path)
    assert "Speech packages: not installed" in said and f"Folder: {tmp_path}" in said


def test_status_hashes_the_files(tmp_path: Path) -> None:
    setup(tmp_path, Fetch())
    path = tmp_path / "tokens.txt"
    path.write_bytes(path.read_bytes().upper())  # same size
    assert voice_model.ready(tmp_path)  # at use: sizes only
    assert "Speech model: not ready" in status(tmp_path)


def test_the_local_engine_states_what_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = voice_model.LocalEngine()
    assert engine.problem() == errors.VOICE_NO_MODEL
    setup(platforms.model_folder(), Fetch())
    assert engine.problem() is None
    (platforms.model_folder() / voice.OPTIONS_FILE).unlink()
    assert engine.problem() == errors.VOICE_NO_MODEL
    monkeypatch.setattr(voice_model, "extra_installed", lambda: False)
    assert engine.problem() == errors.VOICE_UNAVAILABLE


def test_the_real_files_are_pinned(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()
    assert voice_model.TOTAL == 672_251_245
    by_name = {item.name: item for item in voice_model.FILES}
    assert by_name["encoder.int8.onnx"].sha256 == (
        "75746d7d8c3c386eb12e4a853f97bc821c577f2635aba078777ed3466c5dfd2f"
    )
    for item in voice_model.FILES[:4]:
        assert "/resolve/1b9656b62082e659d631466eedad15e7fa75b2e0/" in item.url
        assert item.url.startswith("https://huggingface.co/csukuangfj/")
    assert by_name["silero_vad.onnx"].url.startswith("https://github.com/k2-fsa/")


@pytest.mark.parametrize("address", ["http://example.invalid/x", "ftp://example.invalid/x"])
def test_a_redirect_leaves_https_only(address: str) -> None:
    handler = voice_model.HttpsOnly()
    request = urllib.request.Request("https://example.invalid/a")  # noqa: S310
    with pytest.raises(urllib.error.HTTPError):
        handler.redirect_request(request, io.BytesIO(), 302, "Found", {}, address)  # type: ignore[arg-type]
    assert handler.redirect_request(
        request,
        io.BytesIO(),
        302,
        "Found",
        {},
        "https://example.invalid/b",  # type: ignore[arg-type]
    )
    with pytest.raises(ValueError), voice_model.fetch(address):
        pass


@pytest.mark.parametrize("action", ["setup", "status", "remove"])
def test_the_commands(action: str, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setattr(voice_model, "run", lambda name: seen.append(name) or 0)
    assert cli.main(["voice", action]) == 0
    assert seen == [action]
