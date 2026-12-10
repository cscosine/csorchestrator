"""YAML text of plain data (mappings, lists, strings, numbers, booleans, ``None``), for the files csorchestrator
generates (a GitHub workflow): block style, keys in the order given, a string plain when YAML reads it back as the
same string, else double-quoted (JSON's escapes are YAML's), a multi-line one as a literal block. Deterministic: the
same data, the same text. Not a YAML parser: csorchestrator only writes YAML."""

import json
import re
from collections.abc import Mapping, Sequence

INDENT = "  "
_PLAIN = re.compile(r"[A-Za-z_./$][A-Za-z0-9 _./@+=,()<>$-]*")
"""A string YAML reads back as itself without quotes: no indicator first, no ``: `` or `` #`` inside."""
_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
_WORDS = frozenset({"true", "false", "yes", "no", "on", "off", "null", "y", "n", "~"})
"""Plain words YAML (1.1 or 1.2) reads as something else than a string."""

Data = Mapping[str, "Data"] | Sequence["Data"] | str | int | float | bool | None


def dump(data: object) -> str:
    """``data`` (``Data``: anything else is a ``TypeError``) as a YAML document, ending with a newline."""
    return "\n".join(_lines(data, 0)) + "\n"


def _lines(data: object, depth: int) -> list[str]:
    pad = INDENT * depth
    if isinstance(data, Mapping):
        if not data:
            return [pad + "{}"]
        lines: list[str] = []
        for key, value in data.items():
            head = f"{pad}{_key(key)}:"
            lines += _entry(head, value, depth)
        return lines
    if isinstance(data, Sequence) and not isinstance(data, str):
        if not data:
            return [pad + "[]"]
        lines = []
        for item in data:
            inner = _lines(item, depth + 1)
            first = inner[0][len(INDENT * (depth + 1)) :]
            if isinstance(item, Mapping) and item or _is_block(item):  # "- key: value", the other keys under it
                lines += [f"{pad}- {first}", *inner[1:]]
            else:
                lines.append(f"{pad}- {first}")
        return lines
    if isinstance(data, str) and _is_block(data):
        return _block(data, depth)
    return [pad + _scalar(data)]


def _entry(head: str, value: object, depth: int) -> list[str]:
    if isinstance(value, Mapping) and value or (isinstance(value, Sequence) and not isinstance(value, str) and value):
        return [head, *_lines(value, depth + 1)]
    if _is_block(value):
        assert isinstance(value, str)
        block = _block(value, depth + 1)
        return [f"{head} {block[0].strip()}", *block[1:]]
    return [f"{head} {_lines(value, 0)[0]}"]


def _is_block(value: object) -> bool:
    return isinstance(value, str) and "\n" in value.rstrip("\n")


def _block(text: str, depth: int) -> list[str]:
    """A literal block: ``|`` keeps one final newline, ``|-`` none; the lines as they are, indented."""
    indicator = "|" if text.endswith("\n") else "|-"
    pad = INDENT * depth
    body = text[:-1] if text.endswith("\n") else text
    return [pad + indicator, *(pad + line if line else "" for line in body.split("\n"))]


def _key(key: str) -> str:
    return key if _KEY.fullmatch(key) else json.dumps(key)


def _scalar(value: object) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return repr(value)
    if not isinstance(value, str):
        raise TypeError(f"no YAML for a {type(value).__name__}")
    if _PLAIN.fullmatch(value) and value.lower() not in _WORDS and not value.endswith(" ") and "  " not in value:
        return value
    return json.dumps(value, ensure_ascii=False)
