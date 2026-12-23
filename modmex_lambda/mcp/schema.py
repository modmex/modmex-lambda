"""Provider-neutral input schemas for MCP operations."""

from __future__ import annotations

import inspect
import types
from collections.abc import Sequence
from copy import deepcopy
from enum import Enum
from typing import Annotated, Any, Literal, Union, get_args, get_origin, get_type_hints

from modmex import BaseModel


_INJECTED = {"self", "request", "context", "ctx"}


def body_parameter(callable_: Any, hints: dict[str, Any] | None = None) -> tuple[str, type[BaseModel]] | None:
    """The parameter that takes the whole tool input, as in an HTTP route.

    ``options: Annotated[SearchOptions, Body()]`` makes the model's fields the
    tool's arguments (``{"origin": ...}``) instead of one argument named after
    the parameter (``{"options": {"origin": ...}}``). It must be a model and the
    tool's only input; dependencies, ``request`` and ``ctx`` still come too.
    """
    if hints is None:
        try:
            hints = get_type_hints(callable_, include_extras=True)
        except Exception:
            hints = {}
    body: tuple[str, type[BaseModel]] | None = None
    inputs: list[str] = []
    for name, parameter in inspect.signature(callable_).parameters.items():
        if name in _INJECTED:
            continue
        annotation = hints.get(name, parameter.annotation)
        if _is_dependency(annotation):
            continue
        inputs.append(name)
        if not _is_body(annotation):
            continue
        model = get_args(annotation)[0]
        if not (inspect.isclass(model) and issubclass(model, BaseModel)):
            raise TypeError(f"Body() parameter {name!r} must be a model, not {model!r}")
        if body is not None:
            raise TypeError(f"Only one parameter can be the tool's Body(): {body[0]!r} and {name!r}")
        body = (name, model)
    if body is not None and len(inputs) > 1:
        others = ", ".join(repr(name) for name in inputs if name != body[0])
        raise TypeError(
            f"Body() parameter {body[0]!r} takes the whole tool input; move {others} into its model"
        )
    return body


def input_schema(
    callable_: Any,
    *,
    excluded: set[str] | None = None,
) -> dict[str, Any]:
    """Build an object schema from a callable signature.

    Dependency-injected parameters are excluded from the public MCP input. With
    a ``Body()`` parameter, the schema is its model's.
    """
    excluded = excluded or set()
    try:
        hints = get_type_hints(callable_, include_extras=True)
    except Exception:
        hints = {}
    body = body_parameter(callable_, hints)
    if body is not None:
        schema = deepcopy(body[1].model_json_schema())
        schema.setdefault("type", "object")
        schema.setdefault("properties", {})
        schema.setdefault("required", [])
        schema["additionalProperties"] = False
        return schema

    properties: dict[str, Any] = {}
    required: list[str] = []
    for name, parameter in inspect.signature(callable_).parameters.items():
        if name in excluded or name in {"self", "request", "context", "ctx"}:
            continue
        annotation = hints.get(name, parameter.annotation)
        if _is_dependency(annotation):
            continue
        properties[name] = schema_for_type(annotation)
        if parameter.default is inspect.Signature.empty:
            required.append(name)

    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def schema_for_type(annotation: Any) -> dict[str, Any]:
    if annotation is inspect.Signature.empty or annotation is Any:
        return {}
    origin = get_origin(annotation)
    args = get_args(annotation)

    if origin in (Union, types.UnionType):
        non_none = [arg for arg in args if arg is not type(None)]
        if len(non_none) == 1 and len(non_none) != len(args):
            return {"anyOf": [schema_for_type(non_none[0]), {"type": "null"}]}
        return {"anyOf": [schema_for_type(arg) for arg in args]}
    if origin in (list, Sequence):
        return {"type": "array", "items": schema_for_type(args[0] if args else Any)}
    if origin is dict:
        return {"type": "object"}
    if origin is Literal:
        values = list(args)
        return {"enum": values, "type": _json_type(type(values[0])) if values else "string"}
    if inspect.isclass(annotation) and issubclass(annotation, Enum):
        values = [item.value for item in annotation]
        return {"enum": values, "type": _json_type(type(values[0])) if values else "string"}
    if inspect.isclass(annotation) and issubclass(annotation, BaseModel):
        return deepcopy(annotation.model_json_schema())
    return {"type": _json_type(annotation)}


def _is_body(annotation: Any) -> bool:
    from modmex_lambda.event_handler.params import Body

    if get_origin(annotation) is not Annotated:
        return False
    return any(isinstance(item, Body) for item in get_args(annotation)[1:])


def _is_dependency(annotation: Any) -> bool:
    from modmex_lambda.event_handler.dependencies.depends import Depends

    if get_origin(annotation) is not Annotated:
        return False
    return any(isinstance(item, Depends) for item in get_args(annotation)[1:])


def _accepts_none(annotation: Any) -> bool:
    origin = get_origin(annotation)
    return origin in (Union, types.UnionType) and any(arg is type(None) for arg in get_args(annotation))


def _json_type(annotation: Any) -> str:
    return {
        str: "string",
        int: "integer",
        float: "number",
        bool: "boolean",
        list: "array",
        dict: "object",
    }.get(annotation, "string")
