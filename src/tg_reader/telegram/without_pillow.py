"""Keeps `pillow` out while Telethon is imported (spec 066).

Telethon takes `pillow` when it is installed, to make pictures smaller before it sends them. The
reader sends nothing, and only the process that draws PDF pages may load `pillow`.
"""

import sys
from collections.abc import Iterator
from contextlib import contextmanager


@contextmanager
def without_pillow() -> Iterator[None]:
    """An `import PIL` inside fails, unless `pillow` was already loaded."""
    hide = "PIL" not in sys.modules
    if hide:
        sys.modules["PIL"] = None  # type: ignore[assignment]
    try:
        yield
    finally:
        if hide:
            del sys.modules["PIL"]
