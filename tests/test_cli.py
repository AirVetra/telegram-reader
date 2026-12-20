import pytest

from tg_reader import cli


@pytest.mark.parametrize(
    ("argv", "key"),
    [
        (["login"], "login"),
        (["login", "--code"], "login --code"),
        (["logout"], "logout"),
        (["logout", "--all"], "logout --all"),
        (["dialogs"], "dialogs"),
        (["status"], "status"),
        (["serve"], "serve"),
    ],
)
def test_each_subcommand_dispatches(
    argv: list[str], key: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    for name in list(cli.HANDLERS):
        monkeypatch.setitem(cli.HANDLERS, name, lambda n=name: calls.append(n) or 7)
    assert cli.main(argv) == 7
    assert calls == [key]


def test_no_subcommand_prints_usage_and_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as info:
        cli.main([])
    assert info.value.code == 2
    assert "usage: tg-reader" in capsys.readouterr().err


def test_unknown_subcommand_exits_2() -> None:
    with pytest.raises(SystemExit) as info:
        cli.main(["bogus"])
    assert info.value.code == 2


# Added on purpose by spec 020 (changed on purpose by spec 020): `calls` is not in `HANDLERS`;
# `main` gives every word after it to `calls.run` before argparse sees them.
@pytest.mark.parametrize("words", [[], ["30"], ["-x"], ["--help"], ["1", "2"]])
def test_calls_gets_its_words_before_argparse(
    words: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[list[str]] = []
    monkeypatch.setattr(cli.calls, "run", lambda w: seen.append(list(w)) or 7)
    assert cli.main(["calls", *words]) == 7
    assert seen == [words]
