# Rule changes

A composite action that shows where a pull request loosens its own static analysis rules.

- It lists raised limits, rules turned off or downgraded, new exclusions and new inline suppressions, compared with the merge base. The list goes to the job summary and to warnings on the changed files. It does not fail the job.
- For `comments-baseline.json`, it separates new comment text from comments that only moved or were reclassified.
- When a rule file is loosened, it runs the matching check again under the rules of the base. Findings the base does not have fail the job, so a rule cannot be turned off in the same change that breaks it. To change a rule on purpose, open a separate pull request for the rule first.

It reads `.oxlintrc.json`, `knip.json`, `qlty.toml`, `ruff.toml` and `comments-baseline.json`, in any directory. It needs Python 3.11 or later and only the standard library.

```yaml
- uses: actions/checkout@v7
  with:
    fetch-depth: 2
- uses: pedrosatin/.github/rule-changes@<sha> # v1.0.0
  with:
    base: HEAD^1
    checker: |
      .github/workflows/static-analysis.yml
    recheck: |
      .oxlintrc.json: npm run lint:pr -- "$BASE"
      knip.json: npm run lint:dead-code
```

`$BASE` holds the merge base inside a recheck command. `node_modules` directories are linked into the temporary checkout. List any other untracked directory under `link`.

## Limits

- The pull request can edit the workflow that calls the action, so this helps a reviewer and does not protect the repository.
- New entry files in `knip.json` are not reported.
- A dependency named in `ignoreDependencies` or `ignoreBinaries` is reported without a second run, because Knip rejects an ignored dependency that is not installed yet.
