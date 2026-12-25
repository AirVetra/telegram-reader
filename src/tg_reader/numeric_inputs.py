"""No tool reads `true` as 1 or `false` as 0.

pydantic makes a `bool` the number 1 or 0 wherever a type holds `int` or `float`. Every tool is
registered through `refuse_booleans`, which puts one check before each such input.
"""

import inspect
from collections.abc import Callable
from typing import Annotated, Any, get_args, get_origin

from pydantic import BeforeValidator
from pydantic_core import PydanticCustomError

NOT_A_NUMBER = "Give a number here, not true or false."


def _types(annotation: Any) -> set[type]:
    """The plain types inside an annotation: the arms of a union and the items of a list."""
    if get_origin(annotation) is Annotated:
        return _types(get_args(annotation)[0])
    if arguments := get_args(annotation):
        return set().union(*(_types(argument) for argument in arguments))
    return {annotation}


def _no_bool(value: object) -> object:
    """Refuse `true` and `false`, alone or in a list; every other value goes on unchanged."""
    items = value if isinstance(value, list) else [value]
    if any(isinstance(item, bool) for item in items):
        raise PydanticCustomError("boolean_not_number", NOT_A_NUMBER)
    return value


def refuse_booleans[**P, R](function: Callable[P, R]) -> Callable[P, R]:
    """`function`, its numeric inputs marked for the check. The input schema does not change."""
    signature = inspect.signature(function, eval_str=True)
    parameters = [
        parameter.replace(annotation=Annotated[parameter.annotation, BeforeValidator(_no_bool)])
        if _types(parameter.annotation) & {int, float}
        else parameter
        for parameter in signature.parameters.values()
    ]
    function.__signature__ = signature.replace(parameters=parameters)  # type: ignore[attr-defined]
    return function
