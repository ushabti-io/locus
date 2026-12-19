"""Minimal frontmatter parser, dependency-free.

Locus deliberately avoids PyYAML on the recall path: the hook that calls
``locus recall`` on every prompt should pay for ``sqlite3`` and nothing
else.  The parser covers the subset of YAML that palaces, OKF bundles, and
Claude Code memory files actually use:

- ``key: value`` scalars (surrounding quotes stripped, trailing comments dropped)
- flow lists ``[a, b, c]`` and flow mappings ``{ by: x, at: y }``, nested
  either way (``[{by: x}]``)
- block lists of scalars (``- item``) and of mappings (``- by: x`` / ``  at: y``)
- nested mappings (``metadata:`` / ``  type: project``), any depth

Anything else is kept as its raw string.  Unknown keys are preserved, as OKF
requires of consumers.  Scalars are always returned as ``str``; the caller
decides what a value means.
"""

from __future__ import annotations

import re
from typing import Any

_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)(?:\r?\n)?---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
_KEY_RE = re.compile(r"[A-Za-z0-9_.\-]+")

# (indent, content) pairs; blank lines and comment lines are dropped up front.
_Line = tuple[int, str]


def split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Return ``(frontmatter, body)``; frontmatter is ``{}`` when absent."""
    text = text.lstrip("﻿")
    match = _FRONTMATTER_RE.match(text)
    if match is None:
        return {}, text
    return parse_mapping(match.group(1)), text[match.end():]


def parse_mapping(text: str) -> dict[str, Any]:
    """Parse a block of ``key: value`` lines into a dict."""
    lines = _lines(text)
    if not lines:
        return {}
    result, _ = _parse_mapping(lines, 0, lines[0][0])
    return result


def _lines(text: str) -> list[_Line]:
    out: list[_Line] = []
    for raw in text.splitlines():
        stripped = raw.lstrip(" ")
        if not stripped.strip() or stripped.startswith("#"):
            continue
        out.append((len(raw) - len(stripped), stripped.rstrip()))
    return out


def _parse_mapping(lines: list[_Line], i: int, indent: int) -> tuple[dict[str, Any], int]:
    result: dict[str, Any] = {}
    while i < len(lines):
        ind, content = lines[i]
        if ind < indent or content.startswith("- ") or content == "-":
            break
        if ind > indent:
            i += 1  # stray deeper line with no parent key: skip it
            continue
        key, sep, rest = content.partition(":")
        if not sep or not _KEY_RE.fullmatch(key.strip()):
            i += 1
            continue
        key = key.strip()
        rest = rest.strip()
        if rest:
            result[key] = _scalar_or_flow(rest)
            i += 1
            continue
        # ``key:`` with the value on the following, deeper-indented lines.
        if i + 1 < len(lines) and lines[i + 1][0] > indent:
            child_indent, child = lines[i + 1]
            if child.startswith("- ") or child == "-":
                result[key], i = _parse_list(lines, i + 1, child_indent)
            else:
                result[key], i = _parse_mapping(lines, i + 1, child_indent)
        else:
            result[key] = ""
            i += 1
    return result, i


def _parse_list(lines: list[_Line], i: int, indent: int) -> tuple[list[Any], int]:
    items: list[Any] = []
    while i < len(lines):
        ind, content = lines[i]
        if ind != indent or not (content.startswith("- ") or content == "-"):
            break
        body = content[1:].strip()
        if not body:
            if i + 1 < len(lines) and lines[i + 1][0] > indent:
                value, i = _parse_mapping(lines, i + 1, lines[i + 1][0])
                items.append(value)
            else:
                items.append("")
                i += 1
            continue
        key, sep, rest = body.partition(":")
        if sep and _KEY_RE.fullmatch(key.strip()) and (rest == "" or rest[0] == " "):
            # ``- key: value`` opens a mapping item; its other keys sit under
            # the column where ``key`` starts.
            column = indent + (len(content) - len(content[1:].lstrip()))
            patched = lines[:]
            patched[i] = (column, body)
            value, i = _parse_mapping(patched, i, column)
            items.append(value)
            continue
        items.append(_scalar_or_flow(body))
        i += 1
    return items, i


def _scalar_or_flow(raw: str) -> Any:
    return _flow(_strip_comment(raw))


def _flow(raw: str) -> Any:
    """A flow list, a flow mapping, or a scalar.

    A flow collection that does not split cleanly (an unbalanced bracket or a
    mapping entry with no ``key:``) is kept as its raw string, the same
    fallback every other unsupported construct gets.
    """
    raw = raw.strip()
    if raw.startswith("[") and raw.endswith("]"):
        parts = _split_flow(raw[1:-1])
        if parts is None:
            return raw
        return [_flow(part) for part in parts]
    if raw.startswith("{") and raw.endswith("}"):
        parts = _split_flow(raw[1:-1])
        if parts is None:
            return raw
        mapping: dict[str, Any] = {}
        for part in parts:
            key, sep, value = part.partition(":")
            key = _unquote(key.strip())
            if not sep or not _KEY_RE.fullmatch(key) or (value and value[0] != " "):
                return raw
            mapping[key] = _flow(value)
        return mapping
    return _unquote(raw)


def _split_flow(inner: str) -> list[str] | None:
    """Split a flow collection's contents on its top-level commas.

    Commas inside quotes or nested brackets do not split.  A quote only opens
    where a YAML scalar can start, so the apostrophe in ``[don't, x]`` is
    plain text rather than an unterminated string.  Returns ``None``
    when the brackets do not balance.
    """
    parts: list[str] = []
    depth = 0
    quote = ""
    start = 0
    for position, character in enumerate(inner):
        if quote:
            if character == quote:
                quote = ""
        elif character in ("'", '"') and _opens_quote(inner[start:position]):
            quote = character
        elif character in "[{":
            depth += 1
        elif character in "]}":
            depth -= 1
            if depth < 0:
                return None
        elif character == "," and depth == 0:
            parts.append(inner[start:position])
            start = position + 1
    if depth or quote:
        return None
    parts.append(inner[start:])
    return [part.strip() for part in parts if part.strip()]


def _opens_quote(before: str) -> bool:
    """True when a quote after ``before`` starts a scalar rather than sits in one."""
    before = before.rstrip()
    return not before or before[-1] in ":[{"


def _strip_comment(raw: str) -> str:
    if raw[:1] in ("'", '"'):
        return raw
    idx = raw.find(" #")
    return raw[:idx].rstrip() if idx >= 0 else raw


def _unquote(raw: str) -> str:
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
        return raw[1:-1]
    if raw in ("~", "null", "Null", "NULL"):
        return ""
    return raw
