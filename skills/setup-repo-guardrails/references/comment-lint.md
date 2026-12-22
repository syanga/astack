# Check comments and inline suppressions

Copy [check_comments.py](../scripts/check_comments.py) to `scripts/` in the
target repo. Run it with Python 3.9 or newer from the repo root. It uses the
standard library and Git. It checks Python, Go, JavaScript, and TypeScript,
including JSX and TSX.

For CI, fetch the base branch and enough history to find the merge base.
Run this on the PR checkout to check only lines added or changed by the PR.

```sh
python3 scripts/check_comments.py --diff origin/main
```

Locally, this includes staged edits, unstaged edits, and untracked source
files that Git does not ignore. For pre-commit, pass staged paths after `--`
with unstaged edits hidden. File arguments check whole files. The checker exits 1 on violations
and prints `file:line: reason`. Treat any nonzero result as a failed check.

## Restrict exceptions

Follow the [keep list](../../no-comments/SKILL.md). A URL never excuses a
suppression. Generate the allowlist in CI from approved, unexpired file and
rule pairs in the repository's rule table. Fail on missing approvers or
expired dates. Supply one pair per line with `--allowlist PATH` or repeat
`--allow-suppression FILE:RULE`. The checker consumes the pairs. It does
not verify approval or dates itself.

```text
src/parser.ts:@ts-expect-error
src/view.tsx:no-alert
billing/pay.go:errcheck
tools/load.py:F401
tools/read.py:type: ignore
```

Use each named rule separately, including codes inside `type: ignore[code]`.
For an unqualified directive use its name, such as `noqa`. Keep exceptions
as narrow as the tool permits. Restrict edits to the approval table through
review.

Review links for relevance. The checker recognizes HTTP and HTTPS links,
common license headers, and tool directives. It cannot infer an external
SDK documentation contract. For published API docs or syntax the scanner
cannot distinguish, use the language parser to identify those comments.
An ESLint rule can inspect `sourceCode.getAllComments()` with
`linterOptions.noInlineConfig` enabled. A Go analyzer can inspect
`ast.File.Comments` alongside [nolintlint](go.md). Keep the approval check
independent of the directives it audits.

## Prove the check works

Run on a file with a link to an external issue. Replace the link with
narration and confirm the diagnostic names that line. Restore the link
beside an unapproved suppression and confirm it still fails. Remove the
suppression and rerun the same command.
