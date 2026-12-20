import asyncio
import json
import signal

import keyring
import pytest
from fakes import FakeTelegram
from test_dialogs import run as run_dialogs
from test_login import factory_for, scripted

from tg_reader import errors, secrets_store
from tg_reader.commands import login, logout
from tg_reader.errors import FloodWait, LongWait, message_for
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import ChatInfo, ChatKind
from tg_reader.waits import FloodWaiter, format_wait

KEY = (secrets_store.SERVICE, secrets_store.ACCOUNT)


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (1, "1 second"),
        (45, "45 seconds"),
        (59, "59 seconds"),
        (60, "1 minute"),
        (61, "2 minutes"),
        (90, "2 minutes"),
        (180, "3 minutes"),
        (3540, "59 minutes"),
        (3541, "1 hour"),
        (3599, "1 hour"),
        (3600, "1 hour"),
        (3601, "1 hour 1 minute"),
        (7500, "2 hours 5 minutes"),
        (7200, "2 hours"),
        (7261, "2 hours 2 minutes"),
    ],
)
def test_format_wait_rounds_up(seconds: int, text: str) -> None:
    assert format_wait(seconds) == text


class Slept:
    def __init__(self) -> None:
        self.durations: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.durations.append(seconds)


def failing(seconds_list: list[int]):  # type: ignore[no-untyped-def]
    pending = list(seconds_list)

    async def fn() -> str:
        if pending:
            raise FloodWait(pending.pop(0))
        return "ok"

    return fn


def test_short_wait_prints_sleeps_and_retries(capsys: pytest.CaptureFixture[str]) -> None:
    slept = Slept()
    assert asyncio.run(FloodWaiter(slept).call(failing([45]))) == "ok"
    assert slept.durations == [45]
    assert capsys.readouterr().out == "Telegram asked to wait 45 seconds. Waiting…\n"


def test_exactly_60_seconds_is_waited_out() -> None:
    slept = Slept()
    assert asyncio.run(FloodWaiter(slept).call(failing([60]))) == "ok"
    assert slept.durations == [60]


def test_over_60_seconds_is_long_and_does_not_sleep() -> None:
    slept = Slept()
    with pytest.raises(LongWait) as info:
        asyncio.run(FloodWaiter(slept).call(failing([61])))
    assert slept.durations == []
    assert message_for(info.value) == errors.wait_long("2 minutes")


def test_third_wait_counts_as_long() -> None:
    slept = Slept()
    waiter = FloodWaiter(slept)
    with pytest.raises(LongWait):
        asyncio.run(waiter.call(failing([5, 5, 5])))
    assert slept.durations == [5, 5]


def test_wait_budget_is_shared_across_calls() -> None:
    slept = Slept()
    waiter = FloodWaiter(slept)

    async def two_calls() -> None:
        await waiter.call(failing([5]))
        await waiter.call(failing([5]))
        await waiter.call(failing([5]))

    with pytest.raises(LongWait):
        asyncio.run(two_calls())
    assert slept.durations == [5, 5]


def test_login_short_wait_then_signs_in(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.sequences["send_code"] = [FloodWait(30)]
    slept = Slept()
    term = scripted(["12345", "hash-secret", "+10000001234", "55555"], [])
    assert login.run(term, factory_for(fake), slept, use_code=True) == 0
    out = capsys.readouterr().out
    assert "Telegram asked to wait 30 seconds. Waiting…" in out
    assert out.endswith("Signed in as Test User (+•••••••1234).\n")
    assert slept.durations == [30]
    assert [c for c in fake.calls if c[0] == "send_code"].__len__() == 2


def test_login_long_wait_stores_nothing_and_logs_out(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.sequences["send_code"] = [FloodWait(3600)]
    term = scripted(["12345", "hash-secret", "+10000001234"], [])
    assert login.run(term, factory_for(fake), Slept(), use_code=True) == 1
    assert capsys.readouterr().out == errors.wait_long("1 hour") + "\n"
    assert keyring.get_password(*KEY) is None
    assert ("log_out", ()) in fake.calls


def test_dialogs_short_wait_then_list(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.dialogs = [ChatInfo(1, ChatKind.PERSON, "Alice", None, False)]
    fake.sequences["list_dialogs"] = [FloodWait(20)]
    slept = Slept()
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32, session="s"))
    from tg_reader.commands import dialogs

    assert dialogs.run(lambda _: fake, slept) == 0
    assert capsys.readouterr().out.splitlines() == [
        "Telegram asked to wait 20 seconds. Waiting…",
        "1  person  Alice",
        "1 chat",
    ]
    assert slept.durations == [20]


def test_dialogs_long_wait_stops(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.sequences["list_dialogs"] = [FloodWait(7500)]
    assert run_dialogs(fake) == 1
    assert capsys.readouterr().out == errors.wait_long("2 hours 5 minutes") + "\n"
    assert keyring.get_password(*KEY) is not None


def test_logout_short_wait_then_signed_out(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.sequences["log_out"] = [FloodWait(10)]
    slept = Slept()
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32, session="s"))
    assert logout.run(lambda _: fake, slept) == 0
    assert capsys.readouterr().out.splitlines() == [
        "Telegram asked to wait 10 seconds. Waiting…",
        errors.SIGNED_OUT,
    ]
    assert json.loads(keyring.get_password(*KEY) or "null")["session"] is None  # keys kept


def test_logout_long_wait_keeps_item(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.sequences["log_out"] = [FloodWait(120)]
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32, session="s"))
    assert logout.run(lambda _: fake, Slept()) == 1
    assert capsys.readouterr().out == errors.wait_long("2 minutes") + "\n"
    assert keyring.get_password(*KEY) is not None


def test_login_long_wait_at_sign_in_code_stores_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    fake.sequences["sign_in_code"] = [FloodWait(90)]
    slept = Slept()
    term = scripted(["12345", "hash-secret", "+10000001234", "55555"], [])
    assert login.run(term, factory_for(fake), slept, use_code=True) == 1
    assert capsys.readouterr().out.endswith(errors.wait_long("2 minutes") + "\n")
    assert slept.durations == []
    assert keyring.get_password(*KEY) is None
    assert ("log_out", ()) in fake.calls


def test_login_short_wait_at_sign_in_code_then_signs_in(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    fake.sequences["sign_in_code"] = [FloodWait(60)]
    slept = Slept()
    term = scripted(["12345", "hash-secret", "+10000001234", "55555"], [])
    assert login.run(term, factory_for(fake), slept, use_code=True) == 0
    assert "Telegram asked to wait 1 minute. Waiting…" in capsys.readouterr().out
    assert slept.durations == [60]
    assert keyring.get_password(*KEY) is not None


def test_login_ctrl_c_during_wait_cancels_and_stores_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    fake.sequences["send_code"] = [FloodWait(30)]

    async def sigint_sleep(seconds: float) -> None:
        signal.raise_signal(signal.SIGINT)  # asyncio.run turns this into a cancel
        await asyncio.sleep(10)  # never finishes: the cancel arrives first

    term = scripted(["12345", "hash-secret", "+10000001234"], [])
    before = signal.getsignal(signal.SIGINT)
    try:
        assert login.run(term, factory_for(fake), sigint_sleep, use_code=True) == 130
    finally:
        signal.signal(signal.SIGINT, before)
    assert capsys.readouterr().out.endswith("Sign-in cancelled. Nothing was stored.\n")
    assert keyring.get_password(*KEY) is None
    assert ("log_out", ()) in fake.calls


async def _record_waited(waiter: FloodWaiter, seen: list[float], _: float) -> None:
    seen.append(waiter.waited)


def test_waited_adds_the_seconds_before_each_sleep() -> None:
    seen: list[float] = []
    waiter = FloodWaiter(lambda seconds: _record_waited(waiter, seen, seconds))
    assert waiter.waited == 0
    assert asyncio.run(waiter.call(failing([5, 7]))) == "ok"
    assert seen == [5, 12]  # already counted when the sleep starts
    assert waiter.waited == 12


def test_a_long_wait_adds_nothing() -> None:
    waiter = FloodWaiter(Slept())
    with pytest.raises(LongWait):
        asyncio.run(waiter.call(failing([61])))
    assert waiter.waited == 0
