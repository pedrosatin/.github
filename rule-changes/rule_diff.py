"""Compare two versions of a rule file and keep only the differences that loosen it."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass

SEVERITY = {"off": 0, "allow": 0, "disabled": 0, "warn": 1, "error": 2, "deny": 2}
SEVERITY_OFF = [name for name, rank in SEVERITY.items() if rank == 0]
EXCLUDES = re.compile(r"ignore|exclude|allow|external|skip|test_patterns", re.IGNORECASE)
ENABLES = re.compile(r"select|plugins|include|project", re.IGNORECASE)
NOT_RULES = {"$schema", "config_version"}


@dataclass(frozen=True)
class Change:
    path: str
    key: tuple[str, ...]
    kind: str
    before: object
    after: object

    def __str__(self) -> str:
        name = " › ".join(" ".join(part.replace("`", "").split()) for part in self.key)
        if self.kind in {"new exclusion", "no longer listed"}:
            return f"{self.kind}: {name}: {show(self.after)}"
        return f"{self.kind}: {name}{': ' if name else ''}{show(self.before)} → {show(self.after)}"


def show(value: object) -> str:
    if value is None:
        return "unset"
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return f"`{' '.join(text.replace('`', '').split())}`"


def named_severity(value: object, key: tuple[str, ...]) -> object:
    """Oxlint also accepts 0, 1 and 2, alone or as the first item of a list."""
    if key[-2:-1] not in {("rules",), ("categories",)}:
        return value
    if isinstance(value, list) and value:
        return [named_severity(value[0], key), *value[1:]]
    return ("off", "warn", "error")[value] if type(value) is int and 0 <= value <= 2 else value


def list_leaves(items: list, key: tuple[str, ...]) -> Iterator[tuple[tuple[str, ...], object]]:
    if str(items[0]) in SEVERITY:
        yield key, items[0]
        for index, option in enumerate(items[1:], 1):
            yield from leaves(option, key if isinstance(option, dict) else (*key, f"option {index}"))
        return
    for index, item in enumerate(items):
        name = item.get("files") or item.get("name") or item.get("file_patterns") or index
        yield from leaves({k: v for k, v in item.items() if k != "files"}, (*key, str(name)))


def leaves(value: object, key: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], object]]:
    """Yield every setting by path; `["warn", {"max": 15}]` becomes a severity and one leaf per option."""
    value = named_severity(value, key)
    if isinstance(value, dict):
        for name, item in value.items():
            if key or name not in NOT_RULES:
                yield from leaves(item, (*key, name))
    elif isinstance(value, list) and value and (str(value[0]) in SEVERITY or all(isinstance(item, dict) for item in value)):
        yield from list_leaves(value, key)
    else:
        yield key, value


def list_changes(path: str, key: tuple[str, ...], before: list | None, after: list | None) -> Iterator[Change]:
    where = " ".join(key)
    added = [item for item in after or [] if item not in (before or [])]
    removed = [item for item in before or [] if item not in (after or [])]
    if EXCLUDES.search(where):
        if added:
            yield Change(path, key, "new exclusion", before, added)
    elif ENABLES.search(where):
        if removed:
            yield Change(path, key, "no longer listed", before, removed)
        if negated := [item for item in added if str(item).startswith("!")]:
            yield Change(path, key, "new exclusion", before, negated)


def severity_change(before: object, after: object) -> str | None:
    old, new = SEVERITY.get(str(before)), SEVERITY.get(str(after))
    if new is None:
        return "rule removed" if old else None
    if new == 0:
        return None if old == 0 else "turned off"
    return "downgraded" if (old or 0) > new else None


def scalar_change(before: object, after: object) -> str | None:
    if str(before) in SEVERITY or str(after) in SEVERITY:
        return severity_change(before, after)
    if before is None:
        return "option set" if isinstance(after, bool) else "limit set" if is_number(after) else None
    if not is_number(before) or not (after is None or is_number(after)):
        return "option changed"
    if after is None:
        return "limit removed"
    return "limit raised" if after > before else None


def is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def as_list(value: object) -> list | None:
    return value if value is None or isinstance(value, list) else [value]


def inherited(settings: dict[tuple[str, ...], object], key: tuple[str, ...]) -> object:
    """An override starts from the value the rule has for every file."""
    return settings.get(("rules", *key[3:])) if key[0] == "overrides" and key[2:3] == ("rules",) else None


def is_new_rule(old: dict[tuple[str, ...], object], new: dict[tuple[str, ...], object], key: tuple[str, ...]) -> bool:
    """The limit of a rule that did not run before makes the check stricter."""
    return key[0] == "rules" and key[:2] in new and key[:2] not in old


def compare_rules(path: str, before: dict, after: dict) -> list[Change]:
    old, new = dict(leaves(before)), dict(leaves(after))
    changes: list[Change] = []
    for key in [*old, *(key for key in new if key not in old)]:
        was, now = old.get(key), new.get(key)
        if was == now or (was is None and is_new_rule(old, new, key) and now not in SEVERITY_OFF):
            continue
        if isinstance(was, list) or isinstance(now, list):
            changes += list_changes(path, key, as_list(was), as_list(now))
        elif kind := scalar_change(inherited(old, key) if was is None else was, now):
            changes.append(Change(path, key, kind, was, now))
    return changes
