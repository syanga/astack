# Maintain shared execution state

Use this flat store for every multi-phase plan, whether [implement](../implement/SKILL.md) runs units sequentially or [orchestrate](SKILL.md) coordinates several owners. Keep one store when switching execution skills. The current execution owner writes the shared files. Workers return reports instead of editing shared files. A sub-coordinator may keep a track store and send rollups upward.

## Locate the store

Use the plan's directory, `<project repo>/.scratch/<program>/` by default, resolved from the checkout hosting the plan. Reuse an existing store if the effort already has one. Keep the store out of commits. From the checkout, run `git check-ignore -q <store>`. On exit 1, append the path relative to the checkout root (such as `/.scratch/<program>/`) to the file printed by `git rev-parse --git-path info/exclude`. If Git already tracks files there, leave them and report it. Record the absolute store and plan paths in the plan and every handoff. Keep the store outside disposable worker worktrees. Whole-program teardown follows [program closeout](../worktree-cleanup/PROGRAM.md).

## Initialize

Create `<store>/` and `<store>/reports/`, plus `<store>/briefs/` when workers need saved briefs. Create `overview.md` with the owner's session identity, repository, plan path, execution authorization, merge authorization, and done predicate. Create `preferences.md` for numbered standing orders, `gates.md` for human decisions, and `followups.md` for out-of-scope findings. Open `<store>/decisions.tsv` through [show-me-your-work](../show-me-your-work/SKILL.md).

Register the run and seed each planned unit in `run-state.json` through `<installed hooks directory>/long-run-guard/run_state.py`. `<installed hooks directory>` is `${CLAUDE_CONFIG_DIR:-$HOME/.claude}/hooks` in Claude Code, `$HOME/.agents/hooks` in Codex, and `$HOME/.gemini/config/hooks` in Antigravity. If an outer workflow (such as [full-send](../full-send/SKILL.md)) already initialized `<store>/run-state.json`, update that run with `run_state.py update --store "<store>" --unit ...` instead of calling `init`, keeping the outer mode and merge authorization, and let that outer workflow call `finish`.

```bash
python3 "<installed hooks directory>/long-run-guard/run_state.py" init \
  --store "<store>" --mode orchestrate --predicate "<done predicate>" \
  --merge-authorized --unit U1=pending --unit U2=pending
```

Pass `--no-merge-authorized` when merging is not authorized.

`init` registers the run under the session ID in the environment, and the long-run-guard hook finds the run through that registration. When `init` prints that no session ID is available:

- In Claude Code and Codex, post the absolute path of `<store>/run-state.json` in the thread. The hook then finds the run in the transcript.
- In Antigravity, the hook cannot parse the transcript. Register the run with `run_state.py update --store "<store>" --session-id <conversation ID>`. If you cannot get the conversation ID, tell the user that the hook will not keep this run going.

Unit states in `run-state.json` are `pending`, `running`, `blocked`, `needs-verify`, `merge-ready`, `done`, `failed`, `abandoned`, and `zombie-reconciled`. Use `done` only when acceptance criteria, required reviews, and the authorized delivery step are complete. A PR awaiting merge stays `merge-ready`. Record abandonment and its remaining gap in `overview.md`.

## Accept verification

Save each verification receipt under `<store>/reports/` (for example `reports/<unit>-<sha>.md`) naming the unit, PR, exact head SHA, verifier identity, verdict, commands, and links to saved files holding raw output, exit status, and any screenshots or artifacts. A CI result needs only its run URL. CI alone does not establish a verdict.

Verdicts are `live-ui-verified`, `unit-test-verified`, `type-check-only`, `verifier-blocked`, and `verifier-failed`. An independent verifier's receipt for a PR and SHA supersedes a worker's self-claim. Behavioral work needs more than `type-check-only`. Neither `verifier-blocked` nor `verifier-failed` satisfies acceptance.

To relax a check, budget, allowlist, or threshold, get an independent verifier's receipt from a run against the original one. Then the coordinator logs a new countersign for that relaxation in `decisions.tsv`.

A new head SHA needs a new receipt. When the diff from a verified SHA touches nothing a check exercises, a new receipt may carry that check forward by saving the diff from the verified SHA and linking the earlier receipt. For published suites, follow [Reuse a published result](../open-pr/test-results.md#reuse-a-published-result). Record a carry-forward as an independent verifier receipt only when an independent verifier checked the diff and the earlier receipt was independent. A trunk failure reproduced by a saved run at a named trunk SHA in the plan's Regression lane, outside what the PR changes or claims to fix, is recorded against trunk in the receipt and does not fail the verdict.

## Checkpoint progress

Update shared state after a unit changes state, verification completes, a PR head or base changes, or a gate opens or resolves. Save partial progress before ending a session.

1. Save any new receipt under `reports/` with the raw output and exit status required by [Accept verification](#accept-verification).
2. Update `run-state.json` with `run_state.py update --store "<store>" --unit <id>=<state>` (pass `--worker <id> --stuck-after <duration>` when the state is `running`, `--unit-pr <url>` once the unit has a PR, or `--pr <url>` for single-PR focus). Set `--status waiting_gate` when nothing can move without a user decision, and `--status active` once work resumes.
3. Log decisions and checkpoints in `decisions.tsv` through show-me-your-work.
4. Check plan boxes only when their linked evidence exists.
5. Append a dated `## Handoff <date/time>` section to `overview.md` with each active unit, its worktree, branch, PR, head SHA, uncommitted changes, blockers, active worker IDs, and the exact next action. Use explicit `none` entries when a field is empty. Keep earlier handoffs. The latest handoff is the resume entry point.

Link the plan and store in your last message to the user. Session termination alone never marks a unit done.

## Pause and resume

Keep standing orders in `preferences.md` consecutively numbered. To pause dispatch, append `<n>. Dispatch paused: <reason>`, stating whether in-flight workers may finish and what releases the hold, and run `run_state.py update --store "<store>" --status paused`. Append `<n+1>. Dispatch resumed: <evidence>` and run `run_state.py update --store "<store>" --status active` only when the release condition holds and resumption is authorized. An operator hold requires the operator's release unless the order states another condition. A session change alone does not release a hold.

## Resume

Read the plan, `run-state.json`, the latest handoff in `overview.md`, `preferences.md`, `gates.md`, `open-decisions.md`, and `decisions.tsv`. Confirm the prior execution owner is inactive or handed off before writing shared state. Honor any active pause order in `preferences.md`.

Reconcile recorded worktrees, uncommitted changes, branches, live PR state via [`pr.py status`](../ship-pr/pr-work.md), and saved receipts. Preserve partial work and probe surviving workers read-only before reassigning scope. Reconcile worker checkouts per [account for worker checkouts](../worktree-cleanup/PROGRAM.md#account-for-worker-checkouts). Update stale unit states in `run-state.json` and plan checkboxes against live facts. Reuse receipts only when they cover the current SHA (directly or via a valid carry-forward diff) and unchanged acceptance criteria.

If an active hold blocks all execution, register the store with `run_state.py update --store "<store>" --status paused` (or initialize it paused for a legacy store lacking `run-state.json`) and report the saved resume point and release condition. Otherwise register the run for this session with `run_state.py update --store "<store>" --status active` (or `run_state.py init --store "<store>" --mode orchestrate ...` from the reconciled units when resuming a legacy store lacking `run-state.json`), select ready units whose dependencies and gates are met, and continue with implement or orchestrate.

## Close

Audit `decisions.tsv` through show-me-your-work and include its Attention findings in the final report. If this skill owns `run-state.json` (no outer workflow initialized it), run `run_state.py finish --store "<store>"` once the done predicate holds or the program is explicitly abandoned. When cleanup is authorized, follow [program closeout](../worktree-cleanup/PROGRAM.md). Otherwise keep the store and receipts intact.
