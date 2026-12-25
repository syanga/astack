# Deny forbidden merges and unverified heads

`hook.py` is a `PreToolUse` hook for shell commands in Claude Code, Codex, and
Antigravity. It allows a pull request merge only as a lone command:

```sh
gh pr merge [<number> | <url> | <branch>] [--repo <owner>/<repo>] --match-head-commit <sha> [flags]
```

The command must be one line of letters, digits, spaces, and `. _ : / = @ + , % -`,
so the shell passes every word through unchanged. Each flag must be a separate,
literal `gh pr merge` flag. The hook reads the PR and its reviews with `gh` in
the session's working directory. `--disable-auto`, `--help`, and `-h` pass
before any check.

## No-merge runs

The hook checks the [run state](../long-run-guard/README.md) for the event's
session or Antigravity conversation. If the registered run has
`merge_authorized: false` and its status is not `done`, the hook denies every
merge, even before the run records a PR. A missing or unreadable registration
or run skips only this check. Because each session holds one registration, a
second `init` for another store replaces it and `clear` removes it.

The hook also looks up the URL from `gh pr view` in
`${ASTACK_CACHE_DIR:-$HOME/.cache/astack}/no-merge-prs.json`. Locks apply
across sessions and survive handoff. The key is `https://host/owner/repo/pull/number`
with lowercase host, owner, and repository. Any path suffix, query, or fragment
after the PR number does not affect the key. Each write prunes locks older than
30 days. A missing index means no URL locks. An unreadable or malformed index
blocks merges until repaired.

Only after explicit user authorization, use `run_state.py update --merge-authorized`
for the run or `run_state.py allow-merge --pr <url>` for a single PR after
handoff. Neither command bypasses verification.

## Head verification

The hook allows the merge when all of these hold:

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
evidence is an image or video attached to GitHub, at one of these URLs:

- `https://github.com/user-attachments/assets/<id>`
- `https://user-images.githubusercontent.com/<path>`, where the path ends in
  `.png`, `.jpg`, `.jpeg`, `.gif`, `.webp`, `.svg`, `.bmp`, `.mp4`, `.mov`, or
  `.webm`

The body must show it as a bare URL with only whitespace around it, an
angle-bracket autolink (`<https://...>`), a Markdown image or link (with or
without angle brackets around the URL), a reference image or link such as
`![after][1]` whose definition names the URL, or the `src` of an `<img>` tag, a
`<video>` tag, or a `<source>` tag inside a video. An attachment URL inside
another URL, a link title, another HTML attribute, or a reference definition that
nothing uses does not count. A PR that changes no visual output needs this line
instead, with nothing else on it:

```text
Visual evidence: none (<reason>)
```

The reason needs at least three non-whitespace characters. A placeholder in angle
brackets, such as the literal `<reason>`, does not count. The hook ignores
evidence and exemption lines in code and HTML comments. It also skips a standalone
`<pre>`, `<script>`, `<style>`, or `<textarea>` block through its closing tag.

GitHub does not render Markdown in an HTML block, such as one that `<details>`
starts, until a blank line ends the block. The hook reads only the media tags
there. Put a blank line before a Markdown image:

```md
<details>
<summary>After</summary>

![after](https://github.com/user-attachments/assets/<id>)
</details>
```

`gh pr view` lists only a PR's first 100 files. When the PR's `changedFiles` count
is higher than the number of files listed and no listed file is a UI file, the hook
cannot rule out a UI change. It then requires visual evidence or the exemption
line, even if the PR changes no UI file.

## Command handling

The hook denies every other shell command that mentions a PR merge: `pr merge`
(also with flags between the words), a `pulls/.../merge` endpoint,
`mergePullRequest`, `enablePullRequestAutoMerge`, or `enqueuePullRequest`. That
includes chains, pipes, redirects, `sh -c`, heredocs, and quoted text such as a
commit message that mentions `gh pr merge`. Its deny message asks for the lone
form and says how to write or search for text that mentions a PR merge.

Once the hook checks a merge, it fails closed. It denies the merge when `gh`
fails, times out, or returns an unusable file list, file count, or PR body. If the
event is malformed, or the script or `python3` is missing, the hook exits with
code 1, and the harness reports the hook error and runs the command.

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
checks that visual evidence exists, not that it shows the change.
