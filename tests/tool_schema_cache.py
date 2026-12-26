"""Build the argument model and the input schema of each tool once per test run.

`build_server` registers 30 tools, and the SDK makes a new pydantic model and a new JSON schema
for each one every time. The suite builds thousands of servers, and all get the same models. A
model is kept under the function's code and its full signature (types, defaults, limits and
descriptions), so a tool that differs in any of these gets a model of its own. The server, the
tool and the tool function stay new for each build. Tests that start the server as a child
process do not use this.
"""

import inspect
import pickle
from collections.abc import Callable, Sequence
from typing import Any

from mcp.server.mcpserver.tools import base
from mcp.server.mcpserver.utilities.func_metadata import FuncMetadata

_original = base.func_metadata
_built: dict[tuple[object, ...], FuncMetadata] = {}


def _keep_schema(metadata: FuncMetadata) -> None:
    """The model answers `model_json_schema` with a fresh copy of its first answer."""
    model = metadata.arg_model
    build = model.model_json_schema
    kept: dict[tuple[object, ...], bytes] = {}

    def model_json_schema(*args: Any, **kwargs: Any) -> dict[str, Any]:
        key = (args, tuple(sorted(kwargs.items())))
        if key not in kept:
            kept[key] = pickle.dumps(build(*args, **kwargs))
        return pickle.loads(kept[key])  # noqa: S301 - our own bytes, made just above

    model.model_json_schema = model_json_schema  # type: ignore[method-assign]


def _cached(
    func: Callable[..., Any],
    skip_names: Sequence[str] = (),
    structured_output: bool | None = None,
) -> FuncMetadata:
    code = getattr(func, "__code__", None)
    if code is None:
        return _original(func, skip_names=skip_names, structured_output=structured_output)
    signature = str(inspect.signature(func, eval_str=True))
    key = (code, func.__name__, signature, tuple(skip_names), structured_output)
    if key not in _built:
        metadata = _original(func, skip_names=skip_names, structured_output=structured_output)
        _keep_schema(metadata)
        _built[key] = metadata
    return _built[key]


def install() -> None:
    base.func_metadata = _cached
