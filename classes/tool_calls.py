"""Turns NOVA's Python functions into tools the model can call, and fixes up its calls."""

from __future__ import annotations

import inspect
import json
import re
import typing
from typing import Any, Callable

_JSON_TYPES = {str: "string", int: "integer", float: "number", bool: "boolean", list: "array", dict: "object"}


def _docstring_args(fn: Callable) -> tuple[str, dict[str, str]]:
    """Split a Google-style docstring into its summary and Args descriptions.

    Args:
        fn (Callable): The function whose docstring to read.

    Returns:
        tuple[str, dict[str, str]]: The text before the Args section, and each
        argument's name mapped to its description.
    """
    doc = inspect.getdoc(fn) or ""
    summary_lines, args, current, in_args, in_other = [], {}, None, False, False
    for line in doc.splitlines():
        stripped = line.strip()
        if stripped in ("Args:", "Arguments:"):
            in_args, in_other = True, False
            continue
        if stripped in ("Returns:", "Raises:", "Yields:", "Examples:", "Note:"):
            in_args, in_other = False, True  # Not shown to the model.
            continue
        if in_other:
            continue
        if in_args:
            match = re.match(r"^(\w+)(?:\s*\([^)]*\))?:\s*(.*)$", stripped)
            if match and line.startswith(("    ", "\t")) and not line.startswith(("        ", "\t\t")):
                current = match.group(1)
                args[current] = match.group(2)
            elif current and stripped:
                args[current] += " " + stripped
        elif not args:
            summary_lines.append(line)
    return "\n".join(summary_lines).strip(), args


def _json_type(annotation: Any) -> str:
    """Map a Python type hint to a JSON schema type.

    Args:
        annotation (Any): A type hint, like ``int`` or ``Optional[str]``.

    Returns:
        str: "string", "integer", "number", "boolean", "array" or "object".
    """
    origin = typing.get_origin(annotation)
    if origin is typing.Union:
        options = [a for a in typing.get_args(annotation) if a is not type(None)]
        return _json_type(options[0]) if options else "string"
    return _JSON_TYPES.get(origin or annotation, "string")


def tool_schema(fn: Callable) -> dict:
    """Describe a Python function as a tool for the model, from its signature and docstring.

    Args:
        fn (Callable): The tool function.

    Returns:
        dict: The tool definition, with its parameters as a JSON schema.
    """
    target = inspect.unwrap(fn)
    try:
        hints = typing.get_type_hints(target)
    except Exception:
        hints = {}
    summary, arg_docs = _docstring_args(target)
    properties, required = {}, []
    for name, param in inspect.signature(target).parameters.items():
        if name in ("self", "cls") or param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
            continue
        prop: dict[str, Any] = {"type": _json_type(hints.get(name, str))}
        if name in arg_docs:
            prop["description"] = arg_docs[name]
        properties[name] = prop
        if param.default is inspect.Parameter.empty:
            required.append(name)
    return {
        "type": "function",
        "function": {
            "name": fn.__name__,
            "description": summary,
            "parameters": {"type": "object", "properties": properties, "required": required},
        },
    }


def coerce_args(fn: Callable, arguments: Any) -> dict:
    """Fix up the model's arguments for a tool call.

    Parses JSON text, drops names the function doesn't take, and converts
    simple types (e.g. "3" to 3 for an int argument).

    Args:
        fn (Callable): The tool function.
        arguments (Any): The arguments the model gave (a dict or JSON text).

    Returns:
        dict: Keyword arguments for the function.
    """
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments or "{}")
        except ValueError:
            arguments = {}
    if not isinstance(arguments, dict):
        arguments = {}
    target = inspect.unwrap(fn)
    try:
        hints = typing.get_type_hints(target)
    except Exception:
        hints = {}
    params = inspect.signature(target).parameters
    fixed = {}
    for name, value in arguments.items():
        if name not in params:
            continue
        kind = hints.get(name)
        try:
            if kind is int and not isinstance(value, int):
                value = int(float(value))
            elif kind is float and not isinstance(value, (int, float)):
                value = float(value)
            elif kind is str and not isinstance(value, str):
                value = json.dumps(value) if isinstance(value, (dict, list)) else str(value)
            elif kind is bool and not isinstance(value, bool):
                value = str(value).strip().lower() in ("true", "yes", "1")
        except (TypeError, ValueError):
            pass
        fixed[name] = value
    return fixed


def result_text(result: Any) -> str:
    """Turn a tool's result into text for the model.

    Args:
        result (Any): What the tool returned.

    Returns:
        str: The result as text (JSON for lists and dicts).
    """
    if isinstance(result, str):
        return result
    try:
        return json.dumps(result, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(result)
