"""Cypher text helpers: identifier quoting and a statement splitter that respects strings and comments."""

from __future__ import annotations

import re

_PLAIN_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def quote(identifier: str) -> str:
    """``identifier`` as is when it is a plain name, otherwise backtick-quoted with backticks doubled."""
    if _PLAIN_IDENTIFIER.fullmatch(identifier):
        return identifier
    return "`" + identifier.replace("`", "``") + "`"


def split_statements(text: str) -> list[str]:
    """Split a ``.cypher`` file into statements on ``;``, dropping ``//`` and ``/* */`` comments.

    A ``;`` or ``//`` inside a single-, double- or backtick-quoted string is part of the string. In single and
    double quotes a backslash escapes the next character; in backticks a doubled backtick is a literal one.
    Statements come back stripped of surrounding whitespace, empty ones dropped; the last needs no ``;``.
    """
    statements: list[str] = []
    current: list[str] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        pair = text[i:i + 2]
        if pair == "//":
            end = text.find("\n", i)
            i = n if end == -1 else end           # keep the newline itself
            continue
        if pair == "/*":
            end = text.find("*/", i + 2)
            current.append(" ")
            i = n if end == -1 else end + 2
            continue
        if ch in "'\"`":
            j = i + 1
            while j < n:
                if text[j] == "\\" and ch != "`":
                    j += 2
                    continue
                if text[j] == ch:
                    break
                j += 1
            current.append(text[i:j + 1])
            i = j + 1
            continue
        if ch == ";":
            statements.append("".join(current))
            current = []
        else:
            current.append(ch)
        i += 1
    statements.append("".join(current))
    return [s.strip() for s in statements if s.strip()]
