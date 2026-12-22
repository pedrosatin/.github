"""Tell new comments and inline suppressions from text that only moved or was reclassified."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

SUPPRESSION = re.compile(
    r"(?://|/\*|#|<!--)\s*(?:(?:oxlint|eslint)-disable|@ts-(?:ignore|expect-error|nocheck)|noqa\b|type:\s*ignore"
    r"|(?:ruff|flake8):\s*noqa|qlty-ignore)"
)
COMMENT_BLOCKS = (("/*", "*/"), ('"""', '"""'), ("<!--", "-->"))
LINE_COMMENT = re.compile(r"(?:^|\s)(?://|#|--)(?:\s|$)")


def open_block(line: str) -> tuple[bool, str | None]:
    """Whether a block comment starts on the line, and the marker that still has to close it."""
    for start, end in COMMENT_BLOCKS:
        if start in line:
            return True, None if end in line.split(start, 1)[1] else end
    return False, None


def comment_lines(text: str) -> list[str]:
    found, closing = [], None
    for line in map(str.strip, text.splitlines()):
        if closing:
            is_comment, closing = True, None if closing in line else closing
        else:
            is_comment, closing = open_block(line)
        if is_comment or LINE_COMMENT.search(line):
            found.append(line)
    return found


@dataclass(frozen=True)
class RaisedBaseline:
    path: str
    before: int
    after: int
    new_lines: int

    def __str__(self) -> str:
        origin = f"{self.new_lines} new comment line(s)" if self.new_lines else "no new comment text, only reclassified or moved"
        return f"limit raised: {self.path}: `{self.before}` → `{self.after}` ({origin})"


def raised_baseline(
    before: dict, after: dict, old_lines: Counter, read_head: Callable[[str], str | None]
) -> list[RaisedBaseline]:
    """`old_lines` holds every line of the changed files at the base, so moved text does not count as new."""
    was, now = before.get("files", {}), after.get("files", {})
    raised, left = [], Counter(old_lines)
    for path, limit in now.items():
        if limit <= was.get(path, 0):
            continue
        new = 0
        for line in comment_lines(read_head(path) or ""):
            if left[line]:
                left[line] -= 1
            else:
                new += 1
        raised.append(RaisedBaseline(path, was.get(path, 0), limit, new))
    return raised


def new_suppressions(diff: str) -> list[tuple[str, str]]:
    path, added, removed = "", [], Counter()
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = line[4:].removeprefix("b/")
        elif line.startswith("+") and SUPPRESSION.search(line):
            added.append((path, line[1:].strip()))
        elif line.startswith("-") and SUPPRESSION.search(line):
            removed[line[1:].strip()] += 1
    result = []
    for path, text in added:
        if removed[text]:
            removed[text] -= 1
        else:
            result.append((path, f"new inline suppression: {path}: `{text.replace('`', '')[:140]}`"))
    return result
