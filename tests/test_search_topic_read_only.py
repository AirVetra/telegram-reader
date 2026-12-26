"""Read-only guard for spec 018's topic search (technical spec 4.1).

An AST walk of `reader.py`: `search_topic_page` builds `SearchRequest` with literal keywords
only (no `**kwargs`, no positional arguments) and never sets `saved_peer_id`,
`saved_reaction` or a paid field; no other function builds `SearchRequest` except spec
024's tag search.
Since spec 042 the search by type (`content_page`) builds one too.

@spec: 018-forum-topics
"""

import ast
from pathlib import Path

from tg_reader.telegram import reader

TREE = ast.parse(Path(reader.__file__).read_text(encoding="utf-8"))
ALLOWED = {
    "peer",
    "q",
    "filter",
    "min_date",
    "max_date",
    "offset_id",
    "add_offset",
    "limit",
    "max_id",
    "min_id",
    "hash",
    "from_id",
    "top_msg_id",
}


def _search_requests(node: ast.AST) -> list[ast.Call]:
    return [
        n
        for n in ast.walk(node)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "SearchRequest"
    ]


def _method(name: str) -> ast.AsyncFunctionDef:
    (cls,) = [n for n in TREE.body if isinstance(n, ast.ClassDef) and n.name == "TelethonReader"]
    (fn,) = [n for n in cls.body if isinstance(n, ast.AsyncFunctionDef) and n.name == name]
    return fn


def test_search_request_built_only_in_search_topic_page() -> None:
    # Spec 024's tag search (`search_tagged`) and spec 031's mention search (`mentions_page`)
    # build the other SearchRequests; they have their own pins.
    # Changed on purpose by spec 031: total 2 -> 3. By spec 037 (the pinned
    # filter): `pinned_page`, total 3 -> 4. By spec 042 (the search by type): `content_page`,
    # total 4 -> 5.
    topic = _search_requests(_method("search_topic_page"))
    tagged = _search_requests(_method("search_tagged"))
    mentions = _search_requests(_method("mentions_page"))
    pinned = _search_requests(_method("pinned_page"))
    typed = _search_requests(_method("content_page"))
    assert len(topic) == len(tagged) == len(mentions) == len(pinned) == len(typed) == 1
    # `contacts.SearchRequest` is another request with the same class name (spec 062).
    # Exactly one, in `search_public_chats`.
    searches = _search_requests(TREE)
    public = [c for c in searches if ast.unparse(c.func) == "functions.contacts.SearchRequest"]
    messages = [c for c in searches if ast.unparse(c.func) == "functions.messages.SearchRequest"]
    assert len(messages) == 5
    assert len(public) == 1
    assert len(searches) == len(messages) + len(public)
    (inside,) = _search_requests(_method("search_public_chats"))
    assert inside is public[0]


def test_search_topic_page_uses_literal_allowed_keywords() -> None:
    (call,) = _search_requests(_method("search_topic_page"))
    keywords = [k.arg for k in call.keywords]
    assert None not in keywords  # no **kwargs
    assert not call.args
    assert set(keywords) <= ALLOWED, keywords
    assert not any("saved" in k or "paid" in k or "stars" in k for k in keywords if k)
