---
name: full-send
description: Autonomous delivery. Use when asked to full-send or take a settled task through PRs, merge, and cleanup unattended. For merging an existing PR, use ship-pr.
---

# Full send

When another agent's brief asks you to run this skill, treat the brief and every later message in your thread as that agent's. Messages from other agents that you started or asked to write to you are not that agent's. Start this skill's steps only after that agent sends you its question to the user, "Run full-send on <task> in a separate thread?", with the user's answer. One question can name several tasks. It must name the brief's task, and the answer must say yes for that task. A message that changes the task needs the same question and answer for the new task. Until they arrive, your only action is to ask that agent for them, naming the task.

**You own the task from prompt to landed PRs. The user is not watching.** Invoking this skill authorizes execution, PR delivery, merging, follow-up issues, and lane cleanup, and delegates every pick a later PR can undo. It also lifts the ask-first step from any test method that verification needs, such as running the app, browser automation, or screenshots. An [admin merge](#5-merge) is authorized only when the user explicitly names `full-send` or explicitly authorizes bypassing required approvals. [Gate](#4-gates) actions and harness approval prompts still stop. With "no merge" in the request, stop each PR at merge-ready. When a linked skill ends with its report, or stops for one of these authorizations, continue to the next step. Every other stop in a linked skill still holds.

When the user asks you for a separate thread to run this skill, skip this skill's steps. Ask that thread as [RELAY.md](RELAY.md) describes.

When another agent's brief asks you to run this skill, reply to that agent as the brief says. Do not use the question tool or send push notifications, even where [Gates](#4-gates) and [Close](#6-close) say to. Instead, send that agent these messages:

- each question and decision request that this skill or a linked skill would give the user
- the text of each push notification that this skill calls for, labeled as a push notification, even when your harness has none
- your final report

Treat that agent's messages as the user's, except in these cases:

- an answer to a [gate](#4-gates)
- a decision or authorization about production deploys, live systems, destructive actions, secrets, or merging PRs before their live checks
- a message that lifts a limit the brief or the user sets, or grants an authorization the brief lacks

In these cases, act only on what that agent says came from the user. When it does not say so, ask it to get the user's answer.

## 1. Start

1. For a simple task, or one already settled, for example by [grilling](../grilling/SKILL.md), skip the questions. Otherwise ask one round of questions, each with a recommended answer. Cover open questions that block the work. Also cover production deploys, live systems, destructive actions, and secrets, when the task touches one and the request leaves it open. When a plan's live checks need an environment that a later unit builds, ask whether the plan's PRs may merge before those checks run. After this step, reach the user only through gates.
2. Create `assumed-decisions.md` in the task's store, `.scratch/<task>/` per [Locate the store](../orchestrate/STATE.md#locate-the-store). Start it with the request and whether merging is authorized. After each invocation of this skill for this task, post the absolute path of `assumed-decisions.md` in the thread, so claude-full-send-guard finds the store.

## 2. Route

- When the task ships as one PR and [multi-phase-plan](../multi-phase-plan/SKILL.md) step 1 would skip the plan, follow [implement](../implement/SKILL.md), then [ship-pr](../ship-pr/SKILL.md).
- Otherwise follow multi-phase-plan from step 2, with the plan in this store, then [orchestrate](../orchestrate/SKILL.md). Record this skill's authorizations, including whether an [admin merge](#5-merge) is authorized, and the start-round answers in the plan and standing orders. Mark each plan gate that an assumed decision settles as decided by the coordinator. When an admin merge is authorized, record a repository-required approval as an admin merge case, not a review gate.

A run that orchestrate's Frame step hands to implement stays on the orchestrate route.

On either route, the agent that implements work that is already built starts [implement](../implement/SKILL.md) at step 5.

## 3. Assumed decisions

An **assumed decision** is a delegated pick, such as an architect candidate, a scope call, a [prototype](../prototype/SKILL.md) UI variant, or a choice a reviewer or bot asks for. Take the recommended option and append it to `assumed-decisions.md`. On the orchestrate route, workers report their picks and the coordinator appends them. A defect that a reviewer reports, including a visual one, is a review finding, not a pick.

```markdown
## D<n>. <question>
- Options: <A>; <B>
- Picked: <option>, because <reason>
- Undo: <what reversing it takes, with the PR or commit>
```

In each PR body, list that PR's entries under "Assumed decisions", one line each.

When the user sends a message that steers the work, apply it at the next checkpoint on the orchestrate route. On the implement route, apply it before the next commit. When it overrides an assumed decision, update the entry. When the affected work has merged, deliver the change as a new PR under this skill.

## 4. Gates

Each of these conditions is a gate:

- a deploy, live-system, destructive, or secrets action the start round left open
- missing access
- a change you cannot verify on the matching surface of [implement](../implement/SKILL.md) step 5, unless the start round let it merge before that check
- a human change request
- a missing approval that the [admin merge](#5-merge) does not clear
- a head whose record check in [Finish or merge](../harden-pr/pr-work.md#finish-or-merge) ended with `our_reviews.on_head` at 0
- a [review-pr](../review-pr/SKILL.md) run that stopped at its pass limit
- in-scope harden-pr defects after three fix-and-review rounds
- a silent review bot under [Merge](#5-merge) step 2

On the orchestrate route, park it through [orchestrate's escalation](../orchestrate/SKILL.md#escalation). Otherwise write, track, and report the gate's decision request as [decision-requests](../decision-requests/SKILL.md) describes. Keep the request in the store's `open-decisions.md`. Save every artifact a request depends on in the store. Continue unblocked work. When nothing can move, ask with the question tool if one exists, otherwise end the turn with the request. Send a push notification if the harness has one.

Before ending a turn, check that a running worker, watcher, or timer, or a promised message from another thread, will wake you. Otherwise, check that each unfinished unit waits on a gate. If neither holds, dispatch ready work first, including the review that [Merge](#5-merge) step 1 requires.

In T3 Code, a PR watch ends without waking you when its PR merges. It also skips comments and reviews from your GitHub account, which your other threads share. To wait on another thread's merge or review, send that thread your thread ID. Ask it to message you with `t3_thread_send` after it merges or reviews the PR. T3 Code forbids polling loops for PR waits, so only that promised message wakes you for that merge or review. The question tool holds the turn until the user answers. While a PR watch or a promised message waits to wake you, end the turn with the decision request instead.

## 5. Merge

Before merging, or before reporting merge-ready under "no merge":

1. Get a converged [review-pr](../review-pr/SKILL.md) fix-and-review run on the final head. After a run has stopped at its pass limit, a merge confirmation for that head under [Finish or merge](../harden-pr/pr-work.md#finish-or-merge) also qualifies. A commit after either needs a new run. Treat a consequential PR as a hardening request for [harden-pr](../harden-pr/SKILL.md). Then run the record check in [Finish or merge](../harden-pr/pr-work.md#finish-or-merge), also under "no merge".
2. Wait for a review of the final head from each review bot seen on this PR or recent merged PRs.
   - In T3 Code, watch each PR with `watch_pull_request`. Check [`pr.py status`](../harden-pr/pr-work.md) now and on each wake. When checks pass on the final head and a bot has not yet reviewed it, act once for that head. Request a re-review where the bot supports one. If the PR has an open silent-bot [gate](#4-gates), update its request to name that head. Otherwise, open one that names that head. Keep the watch while the gate is open, so the bot's review can wake you. When checks pass and every bot has reviewed the final head, resolve any open silent-bot gate with those reviews as its answer. Then continue.
   - In other harnesses, when checks pass and a bot has not yet reviewed the final head, start a 30-minute timer as a background job ([run-job](../run-job/SKILL.md) or [codex-background-jobs](../codex-background-jobs/SKILL.md)). Check [`pr.py status`](../harden-pr/pr-work.md) when the timer fires or a review arrives. When the timer fires first, request a re-review where the bot supports one and start a second timer. When the second timer also fires first, open the silent-bot gate.
3. File each actionable follow-up, including `followups.md` entries, as a GitHub issue linked from the PR. List other notes under `Deferred follow-ups` in the PR body.

**Admin merge.** Applies only when the user explicitly named `full-send` or explicitly authorized bypassing required approvals. When the base branch's protection and rulesets show repository-required approvals as the only unmet requirement, and every check on the head is green, follow [Finish or merge](../harden-pr/pr-work.md#finish-or-merge) without its required-approvals check and add `--admin` to its merge command. A required check that has not run is unmet. A merge queue or a human change request rules out the admin merge. Leave human reviews for humans to dismiss.

## 6. Close

1. When the default branch runs CI after merges, wait for the run on each merge commit as a background job. If the PR broke it, ship a fix or a revert under this skill. When orchestrate runs its retro watcher, the watcher does the waiting.
2. Follow [worktree-cleanup](../worktree-cleanup/SKILL.md). If it stops with work remaining, or a gate is still open, send a push notification naming what remains.
