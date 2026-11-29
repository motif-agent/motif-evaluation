from typing import Any


def same_value(actual: Any, expected: Any) -> bool:
    if isinstance(actual, bool) or isinstance(expected, bool):
        return type(actual) is type(expected) and actual == expected
    if isinstance(actual, dict) and isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            same_value(actual[key], expected[key]) for key in expected
        )
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(
            same_value(left, right) for left, right in zip(actual, expected, strict=True)
        )
    if isinstance(actual, dict | list) or isinstance(expected, dict | list):
        return False
    return bool(actual == expected)
