"""Run a check again under the rules of the base, for the rule files a change loosens."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from repository import git, parse_rules, show_file
from rule_diff import Change


def is_named_dependency(change: Change) -> bool:
    """Knip rejects an ignored dependency that is not installed, so both have to arrive in the same change."""
    return change.key[-1:] in {("ignoreDependencies",), ("ignoreBinaries",)} and all(
        re.fullmatch(r"[@\w./-]+", str(item)) for item in change.after or []
    )


def undo(rules: dict, change: Change) -> None:
    *parents, last = change.key
    for name in parents:
        if not isinstance(rules.get(name), dict):
            rules[name] = {}
        rules = rules[name]
    if change.before is None:
        rules.pop(last, None)
    else:
        rules[last] = change.before


def restore(directory: Path, root: Path, base: str, path: str, changes: list[Change]) -> None:
    """knip.json also maps the entry files, so only its loosened keys go back to the base."""
    target = directory / path
    if target.name == "knip.json" and target.is_file():
        rules = parse_rules(path, target.read_text(encoding="utf-8"))
        for change in changes:
            undo(rules, change)
        target.write_text(json.dumps(rules), encoding="utf-8")
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(show_file(root, base, path) or "", encoding="utf-8")


def link_untracked(directory: Path, root: Path, links: tuple[str, ...]) -> None:
    packages = [Path(path).parent for path in git(root, "ls-files", "-z", "package.json", "*/package.json").split("\0") if path]
    for relative in [*(package / "node_modules" for package in packages), *map(Path, links)]:
        source, target = root / relative, directory / relative
        if source.is_dir() and target.parent.is_dir() and not target.exists():
            target.symlink_to(source.resolve(), target_is_directory=True)


@contextmanager
def checkout(root: Path, ref: str, links: tuple[str, ...]) -> Iterator[Path]:
    parent = os.environ.get("RUNNER_TEMP") or Path.home() / ".cache"
    Path(parent).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="rule-changes-", dir=parent) as temporary:
        directory = Path(temporary) / "tree"
        git(root, "worktree", "add", "--detach", "--quiet", str(directory), ref)
        try:
            link_untracked(directory, root, links)
            yield directory
        finally:
            git(root, "worktree", "remove", "--force", str(directory))


def run_check(command: str, directory: Path, base: str) -> tuple[int, list[str]]:
    environment = {key: value for key, value in os.environ.items() if key not in {"GITHUB_STEP_SUMMARY", "GITHUB_ACTIONS"}}
    result = subprocess.run(  # noqa: S602
        command, shell=True, cwd=directory, env={**environment, "BASE": base, "NO_COLOR": "1"}, capture_output=True, text=True, check=False
    )
    text = (result.stdout + result.stderr).replace(str(directory), ".")
    return result.returncode, [line.strip() for line in text.splitlines() if line.strip() and not line.startswith("> ")]


def same_line(line: str) -> str:
    without_times = re.sub(r"\b\d+(?:\.\d+)?\s?(?:[mµn]?s|m)\b", "T", line)
    return re.sub(r"\s+", " ", re.sub(r"\d+", "N", without_times))


def added_lines(before: list[str], after: list[str]) -> list[str]:
    left, added = Counter(map(same_line, before)), []
    for line in after:
        if left[same_line(line)]:
            left[same_line(line)] -= 1
        else:
            added.append(line)
    return added


def recheck(root: Path, base: str, changes: list[Change], commands: dict[str, str], links: tuple[str, ...]) -> list[str]:
    """Output lines the base does not have. The base runs only when the change fails, to tell old findings apart."""
    hidden = []
    identity = ("-c", "user.name=rule-changes", "-c", "user.email=rule-changes@localhost")
    head = git(root, *identity, "stash", "create").strip() or "HEAD"
    for path, command in commands.items():
        loosened = [change for change in changes if change.path == path and not is_named_dependency(change)]
        if not loosened or show_file(root, base, path) is None:
            continue
        print(f"Running again with the {path} of the base: {command}")
        with checkout(root, head, links) as directory:
            restore(directory, root, base, path, loosened)
            status, after = run_check(command, directory, base)
        if status == 0:
            continue
        with checkout(root, base, links) as directory:
            base_status, before = run_check(command, directory, base)
        hidden += after if base_status == 0 else added_lines(before, after)
    return hidden
