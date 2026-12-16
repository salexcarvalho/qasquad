"""Minimal JSON Schema validator for the fixed keyword subset used by the session schema.

Only the Python standard library is used. Supported keywords: `$ref`, `type`, `const`, `enum`,
`required`, `properties`, `additionalProperties`, `items`, `minItems`, `minLength`, `minimum` and
`pattern`. This is exactly the subset that docs/schemas/session-1.schema.json is restricted to
(session format spec FR-013); any other keyword is ignored, not enforced.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

JSON_TYPES = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "boolean": lambda v: isinstance(v, bool),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "null": lambda v: v is None,
}


def load_schema(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _resolve_ref(schema: dict, ref: str) -> dict:
    node = schema
    for part in ref.lstrip("#/").split("/"):
        node = node[part]
    return node


def _check_type(value, node: dict, path: str) -> list:
    wanted = node["type"]
    names = wanted if isinstance(wanted, list) else [wanted]
    if any(JSON_TYPES[n](value) for n in names):
        return []
    return [f"{path}: expected type {'|'.join(names)}"]


def _check_scalar(value, node: dict, path: str) -> list:
    errors = []
    if "const" in node and value != node["const"]:
        errors.append(f"{path}: must equal {node['const']!r}")
    if "enum" in node and value not in node["enum"]:
        errors.append(f"{path}: must be one of {node['enum']}")
    if isinstance(value, str):
        if len(value) < node.get("minLength", 0):
            errors.append(f"{path}: string is too short")
        if "pattern" in node and not re.search(node["pattern"], value):
            errors.append(f"{path}: does not match pattern {node['pattern']}")
    if JSON_TYPES["number"](value) and value < node.get("minimum", value):
        errors.append(f"{path}: must be >= {node['minimum']}")
    return errors


def _check_object(schema: dict, value: dict, node: dict, path: str) -> list:
    errors = []
    props = node.get("properties", {})
    for name in node.get("required", []):
        if name not in value:
            errors.append(f"{path}.{name}: required field is missing")
    for name, item in value.items():
        if name in props:
            errors.extend(validate(schema, item, props[name], f"{path}.{name}"))
        elif node.get("additionalProperties") is False:
            errors.append(f"{path}.{name}: unknown field")
    return errors


def _check_array(schema: dict, value: list, node: dict, path: str) -> list:
    errors = []
    if len(value) < node.get("minItems", 0):
        errors.append(f"{path}: needs at least {node['minItems']} item(s)")
    if "items" in node:
        for index, item in enumerate(value):
            errors.extend(validate(schema, item, node["items"], f"{path}[{index}]"))
    return errors


def validate(schema: dict, value, node: dict, path: str = "$") -> list:
    """Return a list of 'path: message' strings; an empty list means valid."""
    if "$ref" in node:
        return validate(schema, value, _resolve_ref(schema, node["$ref"]), path)
    errors = _check_type(value, node, path) if "type" in node else []
    if errors:
        return errors
    errors = _check_scalar(value, node, path)
    if isinstance(value, dict):
        errors += _check_object(schema, value, node, path)
    elif isinstance(value, list):
        errors += _check_array(schema, value, node, path)
    return errors


def validate_def(schema: dict, value, name: str) -> list:
    """Validate `value` against `$defs/<name>` of the schema."""
    return validate(schema, value, {"$ref": f"#/$defs/{name}"})
