---
name: astack-update
description: Update astack. Use when asked to update, upgrade, or reinstall astack, or to check whether an update is available.
---

# Update astack

Run the update only when the user asks to update, upgrade, or reinstall astack, or accepts the offer in [Check for an update](#check-for-an-update). Either one authorizes the whole update, including a router restart, without another confirmation.

For any other request, install and restart nothing. To answer whether astack is up to date, follow [Check for an update](#check-for-an-update). To answer which targets are installed, read `targets` in the manifest that [Run the update](#run-the-update) names.

## Run the update

Fetch astack's upstream, then fast-forward its `main` worktree to remote main when possible. Leave unrelated untracked files and directories in place. If local edits, unpublished commits, or conflicting paths prevent the fast-forward, install from a separate clean worktree at remote main. Preserve the existing work and task branches.

Run `./install.sh < /dev/null` from the updated checkout even when already current, so the installer asks nothing. The astack manifest is `${XDG_STATE_HOME:-$HOME/.local/state}/astack/manifest.json`. For a `--home` installation, it is that home's `.local/state/astack/manifest.json`. Give every `./install.sh` call the same `--home` and `< /dev/null`. Choose the targets this way:

- When the manifest exists, pass `--target` for each target under its `targets`, except the `marketing/<agent>` entries. Also pass `--target jobgate`, even when `targets` has no `jobgate`.
- Without a manifest, pass no `--target`, so the installer installs its default targets.
- When the user names targets, pass only those, in place of both cases above.

When the manifest exists, its `targets` has no `jobgate`, and the user named no targets, a conflict on a `jobgate` file means that file is not astack's. Rerun without `--target jobgate`, and report the conflicting files. When no `--target` remains, skip the harness install and continue with the marketing and router steps. For other installer conflicts, use the installer's `--force` option to back up conflicting files and complete the upgrade. Report any backup locations, and any `APPEND`, `SKIP PATH`, or `WARN` line, with the result. When the installer prints an `OPTIONAL boat` line, give the user the command on the line after it, to run in their own terminal. boat's installer ends with an interactive sign-in.

When the manifest's `targets` has `marketing/<agent>` entries, choose the ones to update after the harness install succeeds or is skipped:

- When the user named targets, choose only the entries whose `<agent>` is one of those targets.
- When the user named no targets, choose every entry.

When you chose no entry, skip the marketing step. Without a `--component`, `./install.sh` installs the default targets. Otherwise, run `./install.sh < /dev/null` with one `--component marketing/<agent>` per chosen entry. Pass no `--target`, which would also install that agent's target.

When the manifest lists `claude-router` under `components`, update the router after the harness install succeeds or is skipped:

1. Run `python3 scripts/claude_router.py identity --code-only` in the updated checkout. Compare `components/claude-router/accepted.json` with it:
   - `result` is `pass`.
   - `sdk` equals the CLIProxyAPI version in `components/claude-router/go.mod`.
   - `code_sha256` and `helpers_sha256` equal the printed digests.

   When any of these differs, leave the router as it is and report the difference. Over an activated router, the install's check would fail and switch Claude Code to direct.
2. Otherwise run `./install.sh --component claude-router < /dev/null`, without `--force`, with a 600-second timeout. An activated router restarts, which ends requests other routed sessions have in flight.
3. Report any `APPEND`, `SKIP`, or `RESTART` line, the check lines after `CHECK`, or the `astack:` line when it exits 1.

## Check for an update

Run the check with the manifest path from [Run the update](#run-the-update). It compares each installed target's commit with `main` on the recorded remote and changes nothing.

```sh
python3 <this skill's directory>/scripts/check_update.py <manifest>
```

Show the user the line it prints. When the line starts with `update available`, ask whether to update now, and [run the update](#run-the-update) only if they agree.
