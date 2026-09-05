from typing import Any


class ToolInputError(ValueError):
    """Raised when a model-supplied tool input violates its input schema."""


def validate_input(schema: dict[str, Any], value: Any, path: str = "arguments") -> None:
    if not isinstance(value, dict):
        raise ToolInputError(f"{path} must be an object")
    _validate_object(schema, value, path)


def _validate_object(schema: dict[str, Any], value: dict[str, Any], path: str) -> None:
    required = schema.get("required", [])
    for name in required:
        if name not in value:
            raise ToolInputError(f"{path}.{name} is required")
    properties = schema.get("properties", {})
    if schema.get("additionalProperties") is False:
        unexpected = sorted(set(value) - set(properties))
        if unexpected:
            raise ToolInputError(f"{path} contains unknown fields: {', '.join(unexpected)}")
    for name, child_schema in properties.items():
        if name in value:
            _validate_value(child_schema, value[name], f"{path}.{name}")


def _validate_value(schema: dict[str, Any], value: Any, path: str) -> None:
    expected = schema.get("type")
    valid = {
        "string": isinstance(value, str),
        "object": isinstance(value, dict),
        "array": isinstance(value, list),
        "boolean": isinstance(value, bool),
        "integer": isinstance(value, int) and not isinstance(value, bool),
        "number": isinstance(value, (int, float)) and not isinstance(value, bool),
        "null": value is None,
    }
    if expected in valid and not valid[expected]:
        raise ToolInputError(f"{path} must be {expected}")
    if isinstance(value, dict) and expected == "object":
        _validate_object(schema, value, path)
    if isinstance(value, list) and expected == "array" and "items" in schema:
        for index, item in enumerate(value):
            _validate_value(schema["items"], item, f"{path}[{index}]")
    if "enum" in schema and value not in schema["enum"]:
        raise ToolInputError(f"{path} must be one of {schema['enum']}")