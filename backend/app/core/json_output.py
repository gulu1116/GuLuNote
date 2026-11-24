"""Strict external JSON objects: reject ambiguous keys and non-finite numbers."""

import json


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
