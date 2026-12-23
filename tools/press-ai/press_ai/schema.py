"""Small JSON Schema validator for tool inputs.

The supported keys are limited to those used in this package's schemas: type, properties, required,
additionalProperties (false only), items, enum, const, minLength, maxLength, pattern, minItems,
maxItems, minimum, maximum. An unrecognised key is a programming error and is refused; this way a
loose schema is not silently accepted by mistake.
"""
from __future__ import annotations

import re

from .errors import ValidationError

_KNOWN = {
    "type", "properties", "required", "additionalProperties", "items", "enum", "const",
    "minLength", "maxLength", "pattern", "minItems", "maxItems", "minimum", "maximum",
    "description", "default", "title",
}
_TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
    "null": type(None),
}


def _is_type(candidate, name: str) -> bool:
    if name == "integer":
        return isinstance(candidate, int) and not isinstance(candidate, bool)
    if name == "number":
        return isinstance(candidate, (int, float)) and not isinstance(candidate, bool)
    expected = _TYPES.get(name)
    if expected is None:
        raise ValueError("Unsupported schema type: " + name)
    if expected is dict or expected is list:
        return isinstance(candidate, expected)
    return type(candidate) is expected


def check_schema(schema: dict, where: str = "$") -> None:
    """Checks that the schema uses only supported keys and that objects are closed."""
    if not isinstance(schema, dict):
        raise ValueError(where + ": schema must be an object")
    unknown = set(schema) - _KNOWN
    if unknown:
        raise ValueError(where + ": unsupported schema keys " + ", ".join(sorted(unknown)))
    types = schema.get("type")
    names = types if isinstance(types, list) else [types] if types else []
    if "object" in names:
        # A free-form object is used only in envelope fields that define no `properties` and whose content is validated
        # separately by an operation-specific schema (e.g. press_read.params); objects with defined fields are closed.
        open_envelope = "properties" not in schema and schema.get("additionalProperties") is True
        if schema.get("additionalProperties") is not False and not open_envelope:
            raise ValueError(where + ": object schemas must set additionalProperties to false")
        for key, sub in schema.get("properties", {}).items():
            check_schema(sub, where + "." + key)
        missing = set(schema.get("required", [])) - set(schema.get("properties", {}))
        if missing:
            raise ValueError(where + ": required keys without properties " + ", ".join(sorted(missing)))
    if "array" in names and "items" in schema:
        check_schema(schema["items"], where + "[]")


def validate(candidate, schema: dict, where: str = "params") -> None:
    """Validates the value against the schema. Raises ValidationError at the first mismatch."""
    types = schema.get("type")
    if types is not None:
        names = types if isinstance(types, list) else [types]
        if not any(_is_type(candidate, name) for name in names):
            raise ValidationError(where + ": expected " + " or ".join(names))
    if "const" in schema and candidate != schema["const"]:
        raise ValidationError(where + ": unexpected value")
    if "enum" in schema and candidate not in schema["enum"]:
        raise ValidationError(where + ": must be one of " + ", ".join(map(str, schema["enum"])))
    if isinstance(candidate, str):
        if len(candidate) < schema.get("minLength", 0):
            raise ValidationError(where + ": too short")
        if "maxLength" in schema and len(candidate) > schema["maxLength"]:
            raise ValidationError(where + ": too long")
        if "pattern" in schema and not re.fullmatch(schema["pattern"], candidate):
            raise ValidationError(where + ": invalid format")
    if isinstance(candidate, (int, float)) and not isinstance(candidate, bool):
        if "minimum" in schema and candidate < schema["minimum"]:
            raise ValidationError(where + ": below minimum")
        if "maximum" in schema and candidate > schema["maximum"]:
            raise ValidationError(where + ": above maximum")
    if isinstance(candidate, list):
        if len(candidate) < schema.get("minItems", 0):
            raise ValidationError(where + ": too few items")
        if "maxItems" in schema and len(candidate) > schema["maxItems"]:
            raise ValidationError(where + ": too many items")
        if "items" in schema:
            for index, entry in enumerate(candidate):
                validate(entry, schema["items"], "{}[{}]".format(where, index))
    if isinstance(candidate, dict):
        properties = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in candidate:
                raise ValidationError(where + ": missing " + key)
        extra = set(candidate) - set(properties)
        if extra and schema.get("additionalProperties") is False:
            raise ValidationError(where + ": unexpected fields " + ", ".join(sorted(extra)))
        for key, sub in properties.items():
            if key in candidate:
                validate(candidate[key], sub, where + "." + key)
