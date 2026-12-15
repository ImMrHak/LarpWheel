"""Change scalar values in a TOML file without losing its comments.

Why not tomllib + a writer: wheel.toml is documentation as much as config,
and every key carries a comment explaining it. A parse-and-dump round trip
would throw all of that away the first time the menu saves. So this edits
the text: it finds ``key = value`` inside the right ``[table]`` and swaps
only the value, keeping indentation and the trailing ``# comment``. Keys
that are missing are inserted after the table's last key; tables that are
missing are appended at the end.

Scope is deliberately small: bare scalar values (numbers, booleans, basic
strings) of ``[table]`` keys, which is everything the menu edits. The result
is always re-parsed by the caller, so a construct this does not understand
fails validation instead of silently corrupting the file.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

_HEADER = re.compile(r"^\s*(\[\[?)\s*([^\[\]]+?)\s*\]\]?\s*(#.*)?$")
_VALUE = r'"(?:[^"\\]|\\.)*"|\'[^\']*\'|[^\s#]+'


def format_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"cannot write {value} to TOML")
        # Slider values arrive as 360.00000001 or 0.18000000000000002; six
        # decimals is far below anything a wheel setting can feel.
        value = round(value, 6)
        return str(int(value)) if value.is_integer() and abs(value) < 1e15 else repr(value)
    if isinstance(value, str):
        return json.dumps(value)  # a valid TOML basic string for any text
    raise ValueError(f"cannot write {type(value).__name__} values")


def _key_pattern(key: str) -> re.Pattern[str]:
    quoted = re.escape(key)
    return re.compile(rf'^(\s*)(?:{quoted}|"{quoted}")(\s*=\s*)({_VALUE})(.*)$')


def set_values(text: str, values: dict[str, Any]) -> str:
    """Return ``text`` with each dotted key (``table.sub.key``) set."""
    lines = text.splitlines()
    trailing_newline = text.endswith("\n")
    for dotted, value in values.items():
        table, _, key = dotted.rpartition(".")
        if not table:
            raise ValueError(f"{dotted}: top-level keys are not supported")
        lines = _set_one(lines, table, key, format_value(value))
    result = "\n".join(lines)
    return result + "\n" if trailing_newline or not text else result


def _set_one(lines: list[str], table: str, key: str, rendered: str) -> list[str]:
    pattern = _key_pattern(key)
    current: str | None = None
    table_header: int | None = None
    last_key_line: int | None = None
    for index, line in enumerate(lines):
        header = _HEADER.match(line)
        if header:
            if current == table:
                break  # left our table without finding the key
            is_array = header.group(1) == "[["
            current = None if is_array else header.group(2).replace(" ", "")
            if current == table:
                table_header = index
                last_key_line = index
            continue
        if current != table:
            continue
        match = pattern.match(line)
        if match:
            indent, equals, _old, rest = match.groups()
            lines[index] = f"{indent}{key}{equals}{rendered}{rest}"
            return lines
        if line.strip() and not line.lstrip().startswith("#"):
            last_key_line = index
    if table_header is None:
        # New table at the end, separated by a blank line.
        if lines and lines[-1].strip():
            lines.append("")
        lines += [f"[{table}]", f"{key} = {rendered}"]
        return lines
    assert last_key_line is not None
    lines.insert(last_key_line + 1, f"{key} = {rendered}")
    return lines
