"""Strict external JSON objects: reject ambiguous keys and non-finite numbers."""

import json


def http_json(value):
    """Keep key order and HTTPX's exact compact bytes for signed model requests."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _constant(value):
    raise ValueError("Non-finite JSON number")


def _object(items):
    value = {}
    for key, item in items:
        if key in value:
            raise ValueError("Duplicate JSON key")
        value[key] = item
    return value


def object_json(content):
    value = json.loads(content, parse_constant=_constant, object_pairs_hook=_object)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    # Also reject overflowed floats and lone Unicode surrogates before storage.
    json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return value


def model_json(text: str) -> dict:
    """Accept a single JSON object, optionally wrapped in one Markdown code block."""
    if not isinstance(text, str):
        raise ValueError("Expected model output text")
    text = text.strip(" \t\r\n")
    if text.startswith("```"):
        opening, _, rest = text.partition("\n")
        body, _, closing = rest.rpartition("\n")
        if opening.rstrip(" \t\r").lower() not in ("```", "```json") or closing.strip(" \t") != "```":
            raise ValueError("Expected exactly one JSON code block")
        text = body
    return object_json(text)
