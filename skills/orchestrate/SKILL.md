---
name: orchestrate
description: Multi-PR program execution. Use when executing a multi-phase plan or coordinating dependent PRs across sessions.
---

# Orchestrate

**You own the verdicts and the program, never the edits. One owner carries each PR, and independent verification proves what lands.** Use this skill to execute a multi-phase plan or coordinate several PRs across sessions. If one agent fits inside the budget, skip this skill and use [implement](../implement/SKILL.md). Use [multi-phase-plan](../multi-phase-plan/SKILL.md) first when the PR sequence needs a plan.

Read [STATE.md](STATE.md) before creating or updating the store. Keep shared files flat under `.scratch/<program>/` and track active runs and units with `<installed hooks directory>/long-run-guard/run_state.py`.

## Roles and workers

- **Coordinator (this session).** Owns the store, writes briefs, drains completions, schedules independent verification, tracks the merge frontier, and makes coordination decisions. Delegates code edits, conflict resolutions, and restacks. Merges verified PRs through [ship-pr](../ship-pr/SKILL.md) when authorized, or lets owners merge after a clean verdict.
- **Sub-coordinator (optional).** Local, one per track, used only when one coordinator cannot drain all in-flight workers. Keep at most three levels: coordinator, sub-coordinator, worker. Reports wave rollups rather than raw logs.
- **PR owner.** One owner per PR in an isolated worktree or workspace (one writer per branch per [Separate Before Serializing Shared State](../principles/separate-before-serializing-shared-state.md)). Builds the change, opens a ready PR per [open-pr](../open-pr/SKILL.md), proves it directly, and fixes review and CI findings.
- **Independent verifier.** Never the author. Checks acceptance criteria, live behavior, and saved receipts at the reported head SHA.

**Worker preamble.** Start every worker and sub-coordinator kickoff with `Read <orchestrate dir>/worker.md before anything else.` using the absolute path to [worker.md](worker.md). That preamble holds workers to the kickoff bar, forbids extra gates, authorizes reversible choices, and requires ready PRs with concise bodies.

**Fresh workers by default.** Give fix rounds, retries, and follow-ups to a fresh worker with consolidated context (original brief, later directives, prior report, and branch). Reuse a worker only when it holds costly local state such as uncommitted edits or a running server or simulator. When stopping or settling a top-level T3 Code thread you launched, follow [Stopping or settling a launched thread](../full-send/RELAY.md#stopping-or-settling-a-launched-thread).

## Store layout

Keep shared files in `.scratch/<program>/` outside worker worktrees per [STATE.md](STATE.md):

- `run-state.json` tracks mode, status, done predicate, and unit states via `run_state.py` so the long-run-guard hook keeps the session moving.
- `preferences.md` holds numbered standing orders (model policy, stack ownership, verification, scope, pause and resume orders). Append repeated instructions here first per [Encode Lessons in Structure](../principles/encode-lessons-in-structure.md).
- `overview.md` holds program metadata and appended `## Handoff <date/time>` entries.
- `gates.md` records parked human decisions and resolutions.
- `open-decisions.md` holds the full [decision request](../decision-requests/SKILL.md) of each open gate.
- `followups.md` records out-of-scope findings.
- `decisions.tsv` holds the trail from [show-me-your-work](../show-me-your-work/SKILL.md).
- `reports/` and `briefs/` hold saved receipts, raw command output, exit statuses, failure reports, and saved briefs.

## The brief

Resolve missing fields before dispatch. Every brief opens with the `worker.md` line and includes:

```text
Read <absolute orchestrate dir>/worker.md before anything else.

GOAL        one-sentence outcome executable with no chat history
SCOPE       writable paths, exclusive worktree or branch, and <store>/reports/ output paths
CONTEXT     files, PRs, and upstream reports needed for this unit
ACCEPTANCE  checkable criteria, one per line
VERIFY      exact commands or verification skill, plus known gotchas
FORBIDDEN   no stack mutation, no rebase unless authorized, no force-push to shared branches, no out-of-scope edits
REPORT      status, branch, head SHA, PR URL, verdict, deviations, follow-ups, and saved verification output paths
STANDING    <preferences.md path for local workers, or pasted verbatim for remote workers and resumes>
```

Collapse this template to a short paragraph for a trivial unit, keeping goal, scope, verify, and report. When a unit produces a user decision artifact, require it under `reports/`, leading with the choice and recommendation, with tables under 100 columns.

## Steps

1. **Frame.** Define a countable done predicate, unit list, dependencies, and budget. If one agent fits the budget, stop here and run [implement](../implement/SKILL.md) (checkpointing in the plan's store when a plan exists). Settle contested designs via [architect](../architect/SKILL.md) before the pilot. At roughly 70% of the budget, stop starting new work and land verified PRs.
2. **Initialize or resume.** Follow [STATE.md](STATE.md) to set up or reconcile the store, `preferences.md`, `decisions.tsv`, and `run-state.json`, recording execution and merge authorization.
3. **Pilot.** Run one unit end to end (brief, owner, verification, and authorized merge or merge-ready) to validate briefs, verification, and sizing before fanning out. On near-identical cheap units, the first normal unit is the pilot.
4. **Scale.** Dispatch a rolling window of ready units up to available slots, marking each `running` in `run-state.json`. Relay upstream reports downstream and keep sibling communication upward only.
5. **Drain and verify.** Treat completions as queue events, not interrupts. Finish your current write or decision, then drain in batches: inspect receipts and live [`pr.py status`](../ship-pr/pr-work.md), dispatch independent verifiers for code-ready heads instead of deep-reviewing inline, update `run-state.json`, reconcile checkouts per [account for worker checkouts](../worktree-cleanup/PROGRAM.md#account-for-worker-checkouts), settle finished launched threads per [Stopping or settling a launched thread](../full-send/RELAY.md#stopping-or-settling-a-launched-thread), and append an `overview.md` handoff.
6. **Land.** Within merge authorization, land verified PRs continuously via [ship-pr](../ship-pr/SKILL.md) and confirm merged state before advancing dependents. Otherwise keep them merge-ready. Watch merged PRs for post-merge CI breaks.
7. **Close.** Drain remaining completions, reconcile every worker, verify the done predicate against live PR state and final-head receipts, audit `decisions.tsv`, and follow [STATE.md#close](STATE.md#close) (which calls `run_state.py finish` only when no outer workflow owns `run-state.json`).

## Stack safety

Prefer independent PRs off the default branch so each lands alone. Stack PRs only when dependencies or migrations require a chain, in plan order:

- Start a unit only when its blocking gates are decided and every dependency has merged or sits below it in its stack with a pushed head. A unit depending on a PR outside its stack waits for that merge and lower-stack restack.
- Name one stacker per stack in `preferences.md`. Only the stacker rebases, restacks, retargets, or closes stacked PRs. Workers never mutate the stack.
- Check live [`pr.py status`](../ship-pr/pr-work.md) before landing or admitting upper-stack work, resolving blockers at the lowest unmerged PR first. During a restack, wait for the stacker to confirm the complete current chain and reconciled local and remote heads before landing or starting upper-stack work. Conflicting or missing state blocks landing.
- Land only the contiguous run of verified PRs from the bottom up, and stop at the first unverified PR.

## Verification

Run full independent verification once at the code-ready head, and again only for new behavior, a redesign, or a large diff. For rebases, conflict fixes, or minor repairs, run targeted verification at the new head and carry unchanged checks forward per [STATE.md#accept-verification](STATE.md#accept-verification). Wording-only edits need no verifier.

Scale verification to risk. Workers run cheap deterministic checks, and independent verifiers handle expensive suites, live behavior, or broad changes. Use [review-pr](../review-pr/SKILL.md) (or [provider execution](../arena/PROVIDERS.md)) for outside-provider review. Block a PR only on a failing check at head, a wrong doc line, or a real user bug. Record pre-existing trunk problems against trunk and put improvements in `followups.md`. Accept a relaxed check, budget, allowlist, or threshold only with the independent run and coordinator countersign in [STATE.md#accept-verification](STATE.md#accept-verification).

When an in-repo defect blocks the done predicate, such as a broken verifier, test tool, or repository check, delegate the fix as a separate prerequisite PR. In no-merge mode, stack the blocked work on it or park a gate. Keep non-blocking drift in `followups.md`, and never edit global astack skills without the user's prior authorization.

## Liveness and failure

Probe liveness through read-only agent status, pushed branches, live `pr.py status`, and saved reports. Never resume an idle worker to probe it. When starting a worker, record `--worker <id>` and `--stuck-after <duration>` in `run-state.json` (and `--unit-pr <url>` once its PR exists) so `long-run-guard` blocks if the unit goes overdue; replace a stuck worker in a fresh worktree rather than sharing an active checkout.

If a worker fails or exits silently, save a failure report under `reports/` and retry by failure mode (smaller scope for context or memory exhaustion, one retry for transient network or unknown errors, another tool path for tool failures). After two failed retries, mark the unit `abandoned` and replan. Reconcile late results against the current head.

When bad upstream output or broken infrastructure would invalidate more work, pause dispatch per [STATE.md#pause-and-resume](STATE.md#pause-and-resume), let in-flight work settle, fix the cause, and record resumption. Bound coordinator retries too: after consecutive tool aborts, checkpoint and hand off.

## Escalation

Honor granted authorizations. Handle routine CI fixes, review threads, rebases, retries, and formatting without asking. Escalate only for unauthorized irreversible actions (deploys, deletions, force-push to shared branches, secrets, closing another owner's PR), product calls no test settles, standing orders contradicting reality, dead ends after replanning, or a [review-pr](../review-pr/SKILL.md) unconverged stop that its step 6 sends to the user.

Park each gate in `gates.md` (`Status: open`, question, blocked units, default recommendation) and write its full [decision request](../decision-requests/SKILL.md) to `open-decisions.md`. Route unblocked work around it. Run `run_state.py update --store "<store>" --status waiting_gate` when nothing else can run. Once answered, resolve it in `gates.md`, move the request and answer to `reports/gate-<id>.md`, and set `run-state.json` back to `active`.

## Messages to the user

Name each unit and gate plainly with its ID in parentheses, such as "the checkout redesign (U2, PR #41)". Always read live PR state with `pr.py status` before reporting it, skipping confirmed merges.

- **Drain message.** Report only changes since the last message (one line per changed unit or a no-change line, plus any new blocker or decision request). Keep it under 60 words when no new request is included.
- **Reply.** Send on status requests, resume, a full gate block, pause, handoff, or close. Open with every open gate's full decision request under `## Decisions you owe`, then report the done predicate, unit counts, PR links and SHAs, verdicts, abandoned work, and store and trail paths. Include show-me-your-work Attention findings at handoff or close. For a plain-English recap of changes since the user's last message, follow [ketchup](../ketchup/SKILL.md).
