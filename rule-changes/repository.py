"""Read rule files from the working tree and from the merge base."""

from __future__ import annotations

import json
import re
import subprocess
import tomllib
from pathlib import Path


def git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=False)
    if result.returncode:
        raise RuntimeError(f"git {' '.join(args)} exited {result.returncode}: {result.stderr.strip()}")
    return result.stdout


def show_file(root: Path, ref: str, path: str) -> str | None:
    result = subprocess.run(["git", "show", f"{ref}:{path}"], cwd=root, capture_output=True, check=False)
    return result.stdout.decode(errors="replace") if result.returncode == 0 else None


def read_file(root: Path, path: str) -> str | None:
    target = root / path
    return target.read_text(encoding="utf-8", errors="replace") if target.is_file() else None


def parse_rules(path: str, text: str | None) -> dict:
    if text is None:
        return {}
    if path.endswith(".toml"):
        return tomllib.loads(text)
    without_comments = re.sub(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/', lambda m: m.group(1) or "", text, flags=re.DOTALL)
    return json.loads(re.sub(r",(\s*[}\]])", r"\1", without_comments))
