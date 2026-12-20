"""Read-only keyword guard for spec 017 (technical spec 4.1).

An AST walk of `reader.py`: the two new methods call `iter_messages` once each with literal
keywords from a fixed set and no `**kwargs`; `reply_to` is passed to `iter_messages` exactly
once in the module; no call anywhere passes `ids` (a fetch by number).
"""

import ast
from pathlib import Path

from tg_reader.telegram import reader

TREE = ast.parse(Path(reader.__file__).read_text(encoding="utf-8"))
ALLOWED = {"limit", "offset_id", "min_id", "reverse", "reply_to"}


def _method(name: str) -> ast.AsyncFunctionDef:
    (cls,) = [n for n in TREE.body if isinstance(n, ast.ClassDef) and n.name == "TelethonReader"]
    (fn,) = [n for n in cls.body if isinstance(n, ast.AsyncFunctionDef) and n.name == name]
    return fn


def _iter_calls(node: ast.AST) -> list[ast.Call]:
    return [
        n
        for n in ast.walk(node)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "iter_messages"
    ]


def test_new_methods_call_iter_messages_once_with_literal_allowed_keywords() -> None:
    for name in ("messages_up_to", "messages_after"):
        fn = _method(name)
        (call,) = _iter_calls(fn)
        keywords = [k.arg for k in call.keywords]
        assert None not in keywords, f"{name} passes **kwargs"
        assert set(keywords) <= ALLOWED, f"{name}: {keywords}"
        assert len(call.args) == 1  # the peer only
        assert not any(isinstance(a, ast.Starred) for a in call.args)
        assert not fn.args.kwarg, f"{name} takes **kwargs"


def test_reply_to_is_passed_to_iter_messages_exactly_once() -> None:
    # Changed on purpose by spec 018 (tech spec 2.4: a topic read is `iter_messages(reply_to=
    # topic)`): once in `messages_after` and once in `_topic_messages`. Old value:
    #     passed = [k for c in _iter_calls(TREE) for k in c.keywords if k.arg == "reply_to"]
    #     assert len(passed) == 1
    owners = sorted(
        name
        for name in ("messages_after", "_topic_messages")
        for c in _iter_calls(_method(name))
        for k in c.keywords
        if k.arg == "reply_to"
    )
    passed = [k for c in _iter_calls(TREE) for k in c.keywords if k.arg == "reply_to"]
    assert len(passed) == 2
    assert owners == ["_topic_messages", "messages_after"]


def test_no_call_passes_ids() -> None:
    calls = [n for n in ast.walk(TREE) if isinstance(n, ast.Call)]
    assert not [k for c in calls for k in c.keywords if k.arg == "ids"]
    assert not [
        n for n in ast.walk(TREE) if isinstance(n, ast.Constant) and n.value == "ids"
    ]  # not hidden in a dict of keywords either
