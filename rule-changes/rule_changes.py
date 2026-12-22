#!/usr/bin/env python3
"""Report where a change loosens the static analysis rules it is checked with.

It compares the rule files with the ones of the merge base and lists raised limits, rules turned off, new
exclusions and new inline suppressions. The list never fails the job. A command given with --recheck runs again
under the rules of the base when its rule file is loosened, and fails the job on findings the base does not have.

The pull request can edit the workflow that calls this, so it helps a reviewer and does not protect the repository.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from recheck import recheck
from repository import git, parse_rules, read_file, show_file
from rule_diff import Change, compare_rules
from rule_text import RaisedBaseline, new_suppressions, raised_baseline

RULE_FILES = (".oxlintrc.json", "knip.json", "qlty.toml", "ruff.toml", "comments-baseline.json")
BASELINE = "comments-baseline.json"


@dataclass
class Report:
    changes: list[Change]
    baseline: list[RaisedBaseline]
    totals: tuple[int, int] | None
    suppressions: list[tuple[str, str]]
    checker: list[str]
    unreadable: list[str]
    deleted: list[str] = field(default_factory=list)
    baseline_path: str = BASELINE

    def lines(self) -> list[tuple[str, str]]:
        """Pairs of the file to annotate and the text."""
        lines = [(change.path, f"{change.path}: {change}") for change in self.changes]
        lines += [(self.baseline_path, f"{self.baseline_path}: {item}") for item in self.baseline]
        lines += self.suppressions
        lines += [(path, f"{path}: could not be parsed, compare it by hand") for path in self.unreadable]
        lines += [(path, f"{path}: the rule file was deleted") for path in self.deleted]
        lines += [(path, f"{path}: the check itself changed, read it by hand") for path in self.checker]
        return lines

    def markdown(self) -> str:
        lines = self.lines()
        if not lines:
            return "## Rule changes\n\nNo rule was loosened.\n"
        total = f"\nComment baseline total: {self.totals[0]} → {self.totals[1]}\n" if self.totals else ""
        items = "\n".join(f"- {text}" for _, text in lines)
        return (
            f"## Rule changes\n\nThis change loosens or edits its own checks. A reviewer should agree with each line.\n\n"
            f"{items}\n{total}\n"
            "This is a notice. The pull request can still edit the workflow that calls the check.\n"
        )


def collect(root: Path, base: str, checker_files: tuple[str, ...] = ()) -> Report:
    changed = [path for path in git(root, "diff", "--name-only", "--no-renames", "-z", base).split("\0") if path]
    report = Report([], [], None, [], [path for path in changed if path in checker_files], [])
    for path in changed:
        if Path(path).name not in RULE_FILES:
            continue
        try:
            before, after = parse_rules(path, show_file(root, base, path)), parse_rules(path, read_file(root, path))
        except ValueError:
            report.unreadable.append(path)
            continue
        if not (root / path).is_file():
            report.deleted.append(path)
        if Path(path).name != BASELINE:
            report.changes += compare_rules(path, before, after)
            continue
        old_lines = Counter(line.strip() for name in {*changed, *after.get("files", {})} for line in (show_file(root, base, name) or "").splitlines())
        report.baseline_path = path
        report.baseline = raised_baseline(before, after, old_lines, lambda name: read_file(root, name))
        if report.baseline:
            report.totals = sum(before.get("files", {}).values()), sum(after.get("files", {}).values())
    report.suppressions = new_suppressions(git(root, "diff", "-U0", "--no-color", "--no-ext-diff", base))
    return report


def escape(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def write_summary(text: str) -> None:
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as file:
            file.write(text)


def publish(report: Report) -> None:
    text = report.markdown()
    print(text)
    write_summary(text)
    if os.environ.get("GITHUB_ACTIONS"):
        for path, message in report.lines():
            file = escape(path).replace(":", "%3A").replace(",", "%2C")
            print(f"::warning file={file},title=Rule changes::{escape(message)}")


def parse_rechecks(entries: list[str]) -> dict[str, str]:
    """Read `path/to/rules.json: command` lines."""
    pairs = [line.split(":", 1) for entry in entries for line in entry.splitlines() if line.strip()]
    if any(len(pair) != 2 for pair in pairs):
        raise ValueError("each recheck line has to be `rule file: command`")
    return {path.strip(): command.strip() for path, command in pairs}


def split_lines(entries: list[str]) -> tuple[str, ...]:
    return tuple(line.strip() for entry in entries for line in entry.splitlines() if line.strip())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="ref to compare against")
    parser.add_argument("--checker", action="append", default=[], help="file of the check itself, one per line; repeatable")
    parser.add_argument("--recheck", action="append", default=[], help="`rule file: command`, one per line; repeatable")
    parser.add_argument("--link", action="append", default=[], help="untracked directory the commands need, one per line")
    args = parser.parse_args(argv)
    root = Path(git(Path.cwd(), "rev-parse", "--show-toplevel").strip())
    base = git(root, "merge-base", args.base, "HEAD").strip()
    report = collect(root, base, split_lines(args.checker))
    publish(report)
    hidden = recheck(root, base, report.changes, parse_rechecks(args.recheck), split_lines(args.link))
    if not hidden:
        return 0
    text = "\n".join(f"- {line}" for line in hidden)
    write_summary(f"\n### Findings that only the rules of the base show\n\n{text}\n")
    print(f"{len(hidden)} line(s) that only the rules of {args.base} show:\n{text}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
