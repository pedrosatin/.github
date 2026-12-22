import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rule-changes"))
from recheck import added_lines, is_named_dependency, recheck, undo
from repository import git, parse_rules
from rule_changes import Report, collect, parse_rechecks, publish
from rule_diff import Change, compare_rules
from rule_text import new_suppressions, raised_baseline


def kinds(before, after, path="web/.oxlintrc.json"):
    return [(change.kind, ".".join(change.key)) for change in compare_rules(path, before, after)]


def raised(before, after, base_text="", head_text=""):
    lines = Counter(line.strip() for line in base_text.splitlines())
    return raised_baseline({"files": before}, {"files": after}, lines, lambda _path: head_text)


class CompareRulesTest(unittest.TestCase):
    def test_reports_raised_limits_and_disabled_rules(self):
        before = {"rules": {"max-depth": ["warn", {"max": 4}], "no-eval": "error", "no-shadow": "error"}}
        after = {"rules": {"max-depth": ["warn", {"max": 6}], "no-eval": "off", "no-shadow": "warn"}}

        self.assertEqual(
            kinds(before, after),
            [("limit raised", "rules.max-depth.max"), ("turned off", "rules.no-eval"), ("downgraded", "rules.no-shadow")],
        )
        self.assertEqual(kinds(after, before), [])

    def test_reports_removed_rules_limits_and_a_rule_added_as_off(self):
        before = {"rules": {"no-eval": "error", "max-depth": ["warn", {"max": 4}]}}

        self.assertEqual(
            kinds(before, {"rules": {"max-depth": "warn", "no-new": "off"}}),
            [("rule removed", "rules.no-eval"), ("limit removed", "rules.max-depth.max"), ("turned off", "rules.no-new")],
        )

    def test_reports_exclusions_but_not_entry_files(self):
        before = parse_rules("ruff.toml", 'extend-exclude = ["data"]\n[lint]\nselect = ["E", "S"]\n')
        after = parse_rules(
            "ruff.toml",
            'extend-exclude = ["data", "scripts"]\n[lint]\nselect = ["E"]\n[lint.per-file-ignores]\n"a.py" = ["F401"]\n',
        )

        self.assertEqual(
            kinds(before, after, "ruff.toml"),
            [
                ("new exclusion", "extend-exclude"),
                ("no longer listed", "lint.select"),
                ("new exclusion", "lint.per-file-ignores.a.py"),
            ],
        )
        self.assertEqual(kinds({"vitest": {"config": ["a"]}}, {"vitest": {"config": ["a", "b"]}}, "web/knip.json"), [])

    def test_reads_positional_options(self):
        before = {"rules": {"max-params": ["error", 4], "eqeqeq": ["error", "always", {"null": "ignore"}]}}

        self.assertEqual(kinds(before, {"rules": {**before["rules"], "max-params": ["error", 6]}}), [("limit raised", "rules.max-params.option 1")])
        self.assertEqual(kinds(before, {"rules": {**before["rules"], "max-params": ["warn", 4]}}), [("downgraded", "rules.max-params")])

        self.assertEqual(kinds(before, {"rules": {"max-params": "off", "eqeqeq": ["off", "always", {"null": "ignore"}]}})[-1:], [("turned off", "rules.eqeqeq")])

    def test_override_starts_from_the_value_of_every_file(self):
        before = {"rules": {"complexity": ["error", {"max": 15}], "no-eval": "error"}}

        def with_override(rules):
            return {**before, "overrides": [{"files": ["src/**"], "rules": rules}]}

        self.assertEqual([kind for kind, _ in kinds(before, with_override({"complexity": ["error", {"max": 999}]}))], ["limit raised"])
        self.assertEqual([kind for kind, _ in kinds(before, with_override({"no-eval": "warn"}))], ["downgraded"])
        self.assertEqual([kind for kind, _ in kinds(before, with_override({"max-depth": ["warn", 99]}))], ["limit set"])
        self.assertEqual(kinds(before, with_override({"complexity": ["error", {"max": 9}]})), [])

    def test_new_limit_is_reported_but_a_new_rule_is_not(self):
        toml = "[smells.function_complexity]\nthreshold = 999\n"

        self.assertEqual([kind for kind, _ in kinds({}, parse_rules("qlty.toml", toml), "qlty.toml")], ["limit set"])
        self.assertEqual(kinds({"rules": {}}, {"rules": {"max-depth": ["error", {"max": 4}]}}), [])

    def test_a_value_of_another_type_does_not_break_the_report(self):
        self.assertEqual(kinds({"line-length": 120}, {"line-length": "120"}), [("option changed", "line-length")])
        self.assertEqual(kinds({"ignore": "a"}, {"ignore": ["a", "b"]}), [("new exclusion", "ignore")])

    def test_reads_numeric_severities(self):
        before = {"rules": {"no-eval": "error", "max-depth": ["error", 2]}, "categories": {"suspicious": 2}}

        self.assertEqual(kinds(before, {**before, "rules": {**before["rules"], "no-eval": [0]}}), [("turned off", "rules.no-eval")])
        self.assertEqual(kinds(before, {**before, "rules": {**before["rules"], "no-eval": 1}}), [("downgraded", "rules.no-eval")])
        self.assertEqual(kinds(before, {**before, "rules": {**before["rules"], "no-eval": [2]}}), [])
        self.assertEqual(kinds(before, {**before, "categories": {"suspicious": 0}}), [("turned off", "categories.suspicious")])
        self.assertEqual(
            [kind for kind, _ in kinds(before, {**before, "overrides": [{"files": ["src/**"], "rules": {"no-eval": [0]}}]})],
            ["turned off"],
        )

    def test_override_order_does_not_matter(self):
        tests = {"files": ["**/*.test.ts"], "rules": {"max-params": "off"}}
        scripts = {"files": ["scripts/**"], "rules": {"no-console": "off"}}

        self.assertEqual(kinds({"overrides": [tests, scripts]}, {"overrides": [scripts, tests]}), [])
        self.assertEqual([kind for kind, _ in kinds({"overrides": [tests]}, {"overrides": [scripts, tests]})], ["turned off"])

    def test_deleted_rule_file_reports_every_rule(self):
        self.assertEqual(kinds({"rules": {"no-eval": "error"}}, {}), [("rule removed", "rules.no-eval")])

    def test_reads_json_with_comments_and_urls(self):
        text = '{\n  // note\n  "$schema": "https://x/y", /* z */ "ignore": ["a//b",],\n}'

        self.assertEqual(parse_rules("knip.json", text), {"$schema": "https://x/y", "ignore": ["a//b"]})

    def test_knip_exclusions_added_with_a_stricter_check(self):
        added = {
            "api/src/groups/unlikelyExacts.ts": ["exports"],
            "api/src/predictions/copiaVectors.ts": ["types"],
            "web/src/lib/copiaVectors.ts": ["types"],
            "scripts/backup/lib/{inventory,counts-baseline}.mjs": ["exports"],
        }

        changes = compare_rules("knip.json", {"workspaces": {}}, {"ignoreIssues": added, "workspaces": {}})

        self.assertEqual([change.kind for change in changes], ["new exclusion"] * 4)


class CommentBaselineTest(unittest.TestCase):
    def test_new_entry_is_reported_when_the_total_drops(self):
        before = {"api/src/matches/fdWork.ts": 44}
        after = {"api/migrations/0058.sql": 1, "api/src/matches/fdWork.ts": 35}

        [item] = raised(before, after, head_text="-- cover the group lookup\nCREATE INDEX a;\n")

        self.assertEqual((item.path, item.before, item.after, item.new_lines), ("api/migrations/0058.sql", 0, 1, 1))

    def test_removing_export_is_a_reclassification(self):
        doc = "/**\n * Picks the round.\n */\n"

        [item] = raised({"a.ts": 8}, {"a.ts": 37}, f"{doc}export function pick() {{}}\n", f"{doc}function pick() {{}}\n")

        self.assertEqual(item.new_lines, 0)
        self.assertIn("only reclassified or moved", str(item))

    def test_copied_comment_is_new_text(self):
        [item] = raised({"a.ts": 1}, {"a.ts": 2}, "// why\n", "// why\n// why\n")

        self.assertEqual(item.new_lines, 1)


class SuppressionTest(unittest.TestCase):
    def test_reports_added_but_not_moved_suppressions(self):
        marker = "// oxlint" + "-disable-next-line no-eval"
        moved = f"--- a/a.ts\n+++ b/a.ts\n-{marker}\n--- a/b.ts\n+++ b/b.ts\n+  {marker}\n"

        self.assertEqual(new_suppressions(moved), [])
        self.assertEqual(len(new_suppressions(f"{moved}+{marker}\n")), 1)


class ReportTest(unittest.TestCase):
    def test_collects_from_git_and_says_the_check_changed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def commit(rules, gate):
                (root / "knip.json").write_text(json.dumps(rules), encoding="utf-8")
                (root / "gate.py").write_text(gate, encoding="utf-8")
                git(root, "add", ".")
                git(root, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.hooksPath=/dev/null", "commit", "-qm", "x")

            git(root, "init", "-q")
            commit({"rules": {"exports": "error"}}, "a = 1\n")
            commit({"rules": {"exports": "off"}}, "a = 2\n")

            text = collect(root, "HEAD~1", ("gate.py",)).markdown()

        self.assertIn("knip.json: turned off: rules › exports: `error` → `off`", text)
        self.assertIn("gate.py: the check itself changed", text)

    def test_annotations_and_summary_escape_the_text_of_the_pull_request(self):
        change = Change("a,b:c.json", ("rules", "x`\n## y"), "option changed", "`\n::error::", "z")
        output = io.StringIO()
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}), contextlib.redirect_stdout(output):
            os.environ.pop("GITHUB_STEP_SUMMARY", None)
            publish(Report([change], [], None, [], [], []))

        lines = output.getvalue().splitlines()
        self.assertFalse([line for line in lines if line.startswith(("::error", "## y"))])
        self.assertTrue(lines[-1].startswith("::warning file=a%2Cb%3Ac.json,title=Rule changes::"))

    def test_baseline_in_a_subdirectory_with_an_untouched_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            git(root, "init", "-q")
            (root / "web").mkdir()
            (root / "a.ts").write_text("// one\n// two\n", encoding="utf-8")
            for limit in (1, 2):
                (root / "web/comments-baseline.json").write_text(json.dumps({"files": {"a.ts": limit}}), encoding="utf-8")
                git(root, "add", ".")
                git(root, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.hooksPath=/dev/null", "commit", "-qm", "x")

            text = collect(root, "HEAD~1").markdown()

        self.assertIn("web/comments-baseline.json: limit raised: a.ts: `1` → `2` (no new comment text", text)

    def test_silent_when_nothing_is_loosened(self):
        self.assertIn("No rule was loosened", Report([], [], None, [], [], []).markdown())


class BaseRulesTest(unittest.TestCase):
    def change(self, key, kind, before, after):
        return Change("web/knip.json", key, kind, before, after)

    def test_named_dependency_is_reported_without_a_second_scan(self):
        key = ("ignoreDependencies",)
        named = self.change(key, "new exclusion", ["a"], ["wrangler"])
        pattern = self.change(key, "new exclusion", ["a"], ["@scope/*"])

        self.assertTrue(is_named_dependency(named))
        self.assertFalse(is_named_dependency(pattern))

    def test_a_pattern_is_not_a_named_dependency(self):
        for pattern in (".+", "(a|b)", "^x", "@scope/*"):
            self.assertFalse(is_named_dependency(self.change(("ignoreDependencies",), "new exclusion", [], [pattern])))
        self.assertTrue(is_named_dependency(self.change(("ignoreDependencies",), "new exclusion", [], ["@scope/a.b-c"])))

    def test_undo_survives_a_parent_of_another_type(self):
        rules = {"ignoreIssues": "x"}
        undo(rules, self.change(("ignoreIssues", "a.ts"), "no longer listed", ["types"], None))

        self.assertEqual(rules, {"ignoreIssues": {"a.ts": ["types"]}})

    def test_undo_restores_only_the_loosened_keys(self):
        rules = {"rules": {"exports": "off"}, "ignore": ["a", "b"], "ignoreIssues": {"x": ["types"]}, "entry": ["new"]}
        before = {"rules": {"exports": "error"}, "ignore": ["a"], "entry": []}

        for change in compare_rules("knip.json", before, rules):
            undo(rules, change)

        self.assertEqual(rules, {"rules": {"exports": "error"}, "ignore": ["a"], "ignoreIssues": {}, "entry": ["new"]})


class RecheckTest(unittest.TestCase):
    ON, OFF = '{"rules": {"bad": "error"}}', '{"rules": {"bad": "off"}}'
    SCRIPT = """import json, pathlib, sys
on = json.loads(pathlib.Path("knip.json").read_text())["rules"]["bad"] == "error"
found = [f"{p}:1 bad" for p in sorted(pathlib.Path(".").glob("*.txt")) if on and "bad" in p.read_text()]
print(*found, sep="\\n")
sys.exit(bool(found))
"""

    def hidden(self, base_files, head_files):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            git(root, "init", "-q")
            for files in ({"check.py": self.SCRIPT, **base_files}, head_files):
                for name, text in files.items():
                    (root / name).write_text(text, encoding="utf-8")
                git(root, "add", ".")
                git(root, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.hooksPath=/dev/null", "commit", "-qm", "x")
            changes = collect(root, "HEAD~1").changes
            result = recheck(root, "HEAD~1", changes, {"knip.json": "python3 check.py"}, ())
            self.assertEqual(len(git(root, "worktree", "list").splitlines()), 1)
            return result

    def test_error_hidden_by_the_disabled_rule_is_found(self):
        self.assertEqual(self.hidden({"knip.json": self.ON}, {"knip.json": self.OFF, "a.txt": "bad"}), ["a.txt:1 bad"])

    def test_old_findings_do_not_fail_the_loosening(self):
        base = {"knip.json": self.ON, "a.txt": "bad"}

        self.assertEqual(self.hidden(base, {"knip.json": self.OFF}), [])
        self.assertEqual(self.hidden(base, {"knip.json": self.OFF, "b.txt": "bad"}), ["b.txt:1 bad"])

    def test_new_or_deleted_rule_file(self):
        self.assertEqual(self.hidden({"a.txt": "ok"}, {"knip.json": self.OFF, "a.txt": "bad"}), [])

    def test_unchanged_rules_run_nothing(self):
        self.assertEqual(self.hidden({"knip.json": self.ON}, {"knip.json": self.ON + "\n", "a.txt": "bad"}), [])

    def test_line_numbers_do_not_make_a_finding_new(self):
        self.assertEqual(added_lines(["a.ts:3 x", "Found 1"], ["a.ts:9 x", "a.ts:12 x", "Found 2"]), ["a.ts:12 x"])

    def test_times_do_not_make_a_line_new(self):
        self.assertEqual(added_lines(["Finished in 1.02s on 200 files"], ["Finished in 980ms on 201 files"]), [])

    def test_reads_the_recheck_lines(self):
        self.assertEqual(parse_rechecks(["a.json: npm run lint -- x:y\n\n"]), {"a.json": "npm run lint -- x:y"})
        with self.assertRaises(ValueError):
            parse_rechecks(["a.json"])


if __name__ == "__main__":
    unittest.main()
