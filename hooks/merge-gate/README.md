# Deny merges of unverified heads

`hook.py` is a `PreToolUse` hook for shell commands in Claude Code, Codex, and
Antigravity. It allows a pull request merge only as a lone command:

```sh
gh pr merge [<number> | <url> | <branch>] [--repo <owner>/<repo>] --match-head-commit <sha> [flags]
```

The command must be one line of letters, digits, spaces, and `. _ : / = @ + , % -`,
so the shell passes every word through unchanged. Each flag must be a separate,
literal `gh pr merge` flag. The hook reads the PR and its reviews with `gh` in
the session's working directory and allows the merge when all of these hold:

- `--match-head-commit` names the PR's head commit.
- At least one check run or commit status on that commit passed, such as CI or
  an `astack/tests/<suite>` status from the ship-pr skill's `pr.py post-tests`.
- No check run or commit status on that commit failed or is still pending.
  Skipped and neutral checks count as neither.
- No human reviewer's latest approval, change request, or dismissal is a change
  request. Change requests from bot accounts do not block.
- When the PR changes a UI file, its body has visual evidence or says why there
  is none.

A UI file is one whose name ends, in any case, in `.tsx`, `.jsx`, `.css`,
`.scss`, `.sass`, `.less`, `.html`, `.svelte`, `.vue`, `.swift`, or `.kt`. Visual
evidence is an image or video URL that starts with
`https://github.com/user-attachments/assets/` or
`https://user-images.githubusercontent.com/`. A PR that changes no visual output
needs this line instead, with nothing else on it and at least three characters
of reason:

```text
Visual evidence: none (<reason>)
```

`--disable-auto`, `--help`, and `-h` pass without a check.

The hook denies every other shell command that mentions a PR merge: `pr merge`
(also with flags between the words), a `pulls/.../merge` endpoint,
`mergePullRequest`, `enablePullRequestAutoMerge`, or `enqueuePullRequest`. That
includes chains, pipes, redirects, `sh -c`, heredocs, and quoted text such as a
commit message that mentions `gh pr merge`. Its deny message asks for the lone
form and says how to write or search for text that mentions a PR merge.

Once the hook checks a merge, it fails closed. It denies the merge when `gh`
fails, times out, or returns no usable file list. If the event is malformed, or
the script or `python3` is missing, the hook exits with code 1, and the harness
reports the hook error and runs the command.

Claude Code gets a denial as `hookSpecificOutput` JSON with
`permissionDecision: "deny"`. Codex gets it as exit code 2 with the reason on
stderr. The hook answers in the Codex form when it runs with `--codex` or when
the event carries Codex's `turn_id` field. It reads the command from
`tool_input.command`, as a string or as an argument list such as
`["bash", "-lc", "<script>"]`.

With `--antigravity`, the hook reads Antigravity's `toolCall` event. It checks
`run_command` calls, and runs `gh` in the call's `Cwd` or else in the event's
`cwd`. It prints `{"decision": "deny", "reason": "..."}` for a denial and `{}`
otherwise.

The hook has no override. It misses merges in the GitHub web interface, in
tools other than the shell tool, through `gh` or shell aliases, in scripts that run the merge
themselves, in text built to hide the words, and pushes straight to the base
branch. It checks that the head is verified, not that anyone reviewed it. It
checks that visual evidence exists, not that it shows the change. `gh pr view`
lists only a PR's first 100 files, so the hook misses a UI file after those.
