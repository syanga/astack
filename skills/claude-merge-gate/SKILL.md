---
name: claude-merge-gate
description: Claude Code merge-gate hook docs. Use only when asked how claude-merge-gate works or why it denied a merge. Use ship-pr to merge PRs.
---

# Deny merges of unverified heads

`scripts/hook.py` is a `PreToolUse` hook for the Bash tool. It allows a pull
request merge only as a lone command:

```sh
gh pr merge [<number> | <url> | <branch>] [--repo <owner>/<repo>] --match-head-commit <sha> [flags]
```

The command must be one line of letters, digits, spaces, and `. _ : / = @ + , % -`,
so the shell passes every word through unchanged. Each flag must be a separate,
literal `gh pr merge` flag. The hook reads the PR and its reviews with `gh` in
the session's working directory and allows the merge when all of these hold:

- `--match-head-commit` names the PR's head commit.
- At least one check run or commit status on that commit passed, such as CI or
  an `astack/tests/<suite>` status from [`pr.py post-tests`](../open-pr/test-results.md).
- No check run or commit status on that commit failed or is still pending.
  Skipped and neutral checks count as neither.
- No human reviewer's latest approval, change request, or dismissal is a change
  request. Change requests from bot accounts do not block.

`--disable-auto`, `--help`, and `-h` pass without a check.

The hook denies every other Bash command that mentions a PR merge: `pr merge`
(also with flags between the words), a `pulls/.../merge` endpoint,
`mergePullRequest`, `enablePullRequestAutoMerge`, or `enqueuePullRequest`. That
includes chains, pipes, redirects, `sh -c`, heredocs, and quoted text such as a
commit message that mentions `gh pr merge`. Its deny message asks for the lone
form and says how to write or search for text that mentions a PR merge.

Once the hook checks a merge, it fails closed. It denies the merge when `gh`
fails or times out. If the event is malformed, or the script
or `python3` is missing, the hook exits with code 1, and the harness reports the
hook error and runs the command.

Claude Code gets a denial as `hookSpecificOutput` JSON with
`permissionDecision: "deny"`. Codex gets it as exit code 2 with the reason on
stderr. The hook answers in the Codex form when it runs with `--codex` or when
the event carries Codex's `turn_id` field. It reads the command from
`tool_input.command`, as a string or as an argument list such as
`["bash", "-lc", "<script>"]`.

The hook has no override. It misses merges in the GitHub web interface, in
non-Bash tools, through `gh` or shell aliases, in scripts that run the merge
themselves, in text built to hide the words, and pushes straight to the base
branch. It checks that the head is verified, not that anyone reviewed it.
