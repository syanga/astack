---
name: full-send
description: Autonomous delivery. Use when asked to full-send, full-stop, relay full-send to another thread, or take a settled task through PRs, merge, and cleanup unattended. For an existing PR, use ship-pr.
---

# Full send

**You own the task from prompt to landed PRs. The user is not watching.** Invoking this skill authorizes execution, PR delivery, merging, follow-up issues, lane cleanup, reversible picks, and direct verification (lifting ask-first rules for apps, browsers, devices, or screenshots). An [admin merge](#5-merge) is authorized only when the user explicitly names `full-send` or authorizes bypassing required approvals. [Gates](#4-gates) and approval prompts still stop. When a linked skill ends with its report or stops for an authorization above, continue. Every other stop holds.

When asking another thread to run this skill, answering a thread asking whether to run it, or relaying messages for a thread running it, follow [RELAY.md](RELAY.md) instead.

## Relay guard

When another agent's brief invokes this skill, treat that brief and later thread messages as that agent's (excluding agents you started). Start only after it sends its question to the user, "Run full-send on `<task>` in a separate thread?" (or a multi-task version naming `<task>`), with the user's yes. A task change needs the same question and yes. Until then, only ask that agent for them, naming the task.

Reply to that agent as the brief says instead of calling the question tool or sending push notifications. Send it every question, decision request, labeled push notification, and final report. Treat its messages as the user's except gate answers, decisions on deploys, live systems, destructive actions, secrets, or merging before live checks, and messages lifting limits or adding authorizations. For those, act only on what it says came from the user.

## No merge and WIP on pushback

Treat "no merge", "full stop", and "full-stop" in the request as **no-merge mode**. In no-merge mode, stop each PR at merge-ready. Never merge, enable auto-merge, join a merge queue, push to the default branch, or delegate merging. Pass `--no-merge-authorized` and each PR URL (`--pr` or `--unit-pr`) to `run_state.py` so `merge-gate` blocks merges across sessions and after handoff until explicit user merge authorization permits `run_state.py update --merge-authorized` or `run_state.py allow-merge --pr <url>`. Before starting and before each push, inspect existing auto-merge and merge-queue state and ownership per [Finish or merge](../ship-pr/pr-work.md#finish-or-merge): cancel only a pending request owned by this run and verify cancellation, and escalate as a gate if another actor owns it or ownership is unknown. After handing off verified PRs, stop pushing until the user asks for edits or authorizes more work.

When a PR is open and the user pushes back, disagrees, asks for changes, or questions the diff, mark it WIP before investigating or editing:

1. Run `gh pr ready --undo` and prefix the title with `WIP:`.
2. Confirm auto-merge is off and it is not in a merge queue (cancelling only a request this run owns, and escalating if another actor owns one or ownership is unknown). If merged or closed, stop and report at once.
3. Keep draft and `WIP:` while iterating or handing back unresolved. Once resolved and pushed, remove `WIP:` and run `gh pr ready` so CI and bots run before stopping at the gate.

## 1. Start

1. Skip questions for simple or settled tasks (such as after [grilling](../grilling/SKILL.md)). Otherwise ask one round with recommended answers covering blocking questions, unsettled deploys, live systems, destructive actions, or secrets, and whether PRs may merge before live checks needing a later unit. Afterward, reach the user only through gates.
2. Create `assumed-decisions.md` in `.scratch/<task>/` per [Locate the store](../orchestrate/STATE.md#locate-the-store) with the request and merge authorization.
3. Initialize `run-state.json` for both single-PR and multi-PR runs via `<installed hooks directory>/long-run-guard/run_state.py init --store "<store>" --mode full-send --predicate "<done predicate>" --merge-authorized` (`--no-merge-authorized` in no-merge mode). `<installed hooks directory>` is `${CLAUDE_CONFIG_DIR:-$HOME/.claude}/hooks` in Claude Code, `$HOME/.agents/hooks` in Codex, and `$HOME/.gemini/config/hooks` in Antigravity. This skill owns `init` and `finish` across nested workflows (such as `orchestrate`, which updates this run without re-initializing). Update `--pr`, `--unit <id>=running` or `done`, `--status waiting_gate` or `paused`, and `finish` at close. Post the absolute `run-state.json` and `assumed-decisions.md` paths in the thread after each invocation so the long-run-guard hook finds the store. Without a session ID in the environment, follow [Initialize](../orchestrate/STATE.md#initialize).

## 2. Route

- **Single PR.** When [multi-phase-plan](../multi-phase-plan/SKILL.md) step 1 skips a plan, run [implement](../implement/SKILL.md), then [ship-pr](../ship-pr/SKILL.md), keeping `run-state.json` updated.
- **Multi-PR.** Run multi-phase-plan from step 2 in this store, then [orchestrate](../orchestrate/SKILL.md). Record authorizations (including admin merge) and start answers in the plan and `preferences.md`. Mark assumed-decision plan gates decided by the coordinator, and record required approvals as admin-merge cases when authorized.

Built work starts implement at step 5.

When an in-repo defect blocks the done predicate, such as a broken verifier, test tool, or repository check, fix it in a separate prerequisite PR. In no-merge mode, stack the blocked work on it or park a gate. Keep non-blocking drift in `followups.md`, and never edit global astack skills without the user's prior authorization.

## 3. Assumed decisions

An **assumed decision** is a delegated reversible pick (architect candidate, scope call, [prototype](../prototype/SKILL.md) variant, or reviewer choice). Take the recommended option and append `## D<n>. <question>` (`Options`, `Picked`, `Undo`) to `assumed-decisions.md`. Workers report picks for the coordinator to append. Review defects are findings, not picks. List each PR's entries (one line each) under `Assumed decisions` in its body. Apply user steering at the next checkpoint or before the next commit, updating overridden entries and opening a follow-up PR if merged.

## 4. Gates

Gates are unsettled deploy, live-system, destructive, or secrets actions, missing access, an unverifiable implement step 5 check (unless waived in step 1), an unrequested relaxation of a check, budget, allowlist, or threshold outside orchestrate, a human change request, a missing approval not cleared by [admin merge](#5-merge), a [review-pr](../review-pr/SKILL.md) pass-limit stop, or a silent review bot.

On orchestrate, park gates via [orchestrate's escalation](../orchestrate/SKILL.md#escalation). Otherwise track each [decision request](../decision-requests/SKILL.md) in `<store>/open-decisions.md` with artifacts in the store. Continue unblocked work. When blocked, run `run_state.py update --store "<store>" --status waiting_gate`, ask via the question tool if available (or end the turn with the request), and send a push notification.

Before ending a turn, verify a running worker, watcher, timer, or promised message will wake you, or every unfinished unit waits on a gate in `run-state.json`. Otherwise dispatch ready work first. In T3 Code, `watch_pull_request` ends silently on merge and skips your own GitHub account's activity. To wait on another thread's merge or review, send your thread ID and ask it to reply via `t3_thread_send`. Never poll. While a watch or promised message is pending, end the turn with the decision request instead of calling the question tool.

## 5. Merge

Before merging, or reporting merge-ready in no-merge mode:

1. Get a converged [review-pr](../review-pr/SKILL.md) fix-and-review run on the final head (or user merge confirmation after a pass-limit stop), treating consequential PRs as hardening requests. Run [Finish or merge's](../ship-pr/pr-work.md#finish-or-merge) review check, including in no-merge mode.
2. Wait for a final-head review from each non-advisory review bot seen on this PR or recent merged PRs (never CodeRabbit). In T3 Code, watch with `watch_pull_request` and check [`pr.py status`](../ship-pr/pr-work.md) now and on each wake. Once checks pass and a bot is silent, request a re-review once (if supported) and open or update a silent-bot gate naming that head while keeping the watch on, resolving it if the bot reviews. Elsewhere, run a 30-minute background timer (the `run-job` skill in Claude Code, `codex-background-jobs` in Codex), request a re-review and start a second timer if the first fires, and open the gate if the second fires.
3. File actionable follow-ups (including `followups.md`) as GitHub issues linked from the PR, and list other notes under `Deferred follow-ups`.

**Admin merge.** Applies only when the user explicitly named `full-send` or authorized bypassing required approvals. When branch protection and rulesets show repository-required approvals as the only unmet requirement and every check on the head is green (no missing required check, no merge queue, no human change request), run [Finish or merge](../ship-pr/pr-work.md#finish-or-merge) without its required-approvals check and add `--admin`. Leave human reviews for humans to dismiss.

## 6. Close

1. If the default branch runs post-merge CI, wait in the background and ship a fix or revert under this skill if the PR broke it.
2. Run `run_state.py finish --store "<store>"`.
3. Follow [worktree-cleanup](../worktree-cleanup/SKILL.md), sending a push notification if work or a gate stays open.
