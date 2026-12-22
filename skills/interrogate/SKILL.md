---
name: interrogate
description: Adversarial review. Use when asked to stress test a change or design with independent attempts to break it, especially for security or concurrency risks. For one safety claim, use blast-radius.
---

# Interrogate

Adversaries try to break a change or design. Keep a finding only when a run proves it. Report findings without applying fixes.

## Frame

Use the scope the user names. Otherwise, review the branch diff from its merge base with the target branch through the working tree. [Restate the intent](../in-your-own-words/SKILL.md) using the request, commits, and PR description. Ask the user if the intent is unclear.

## Run independent attempts

Follow [arena](../arena/SKILL.md) Phase A steps 3 and 4 and Phase B. Give each adversary an isolated worktree at the same revision. Include all in-scope uncommitted changes, including new files.

- In T3 Code, use `delegate_task` with `isolation: "worktree"`. The worktree starts at the parent thread's commit. Give each adversary the pinned candidate head SHA, the in-scope uncommitted patch, and any in-scope untracked files. Tell each adversary to fetch the commit if needed and check out that SHA first. Then have them apply the patch and copy the untracked files into their worktree.
- Elsewhere, follow [provider execution](../arena/PROVIDERS.md). For read-only runners, apply their proposed probes and run them yourself in their assigned worktrees.

Give each adversary the scope, intent, and this brief in place of arena's task and rationale.

> Break this change. Prove each finding with a failing test, a repro script, or command output that shows the wrong behavior. For a design or plan, run a prototype or probe the current tree. Keep repros in your own worktree. If you have read-only access, return the probe and command for the parent to run. For each run, report a title, the exact command, the output it printed, and the output the intent requires. Omit style, naming, and risks that require a future change. No findings is a valid result.

## Verify and report

Skip arena Phases C through E. In Phase F, inspect each repro and rerun its command against the same change in isolation. Keep every reproducible failure that violates the intent. Merge findings that share a root cause.

- Restate the intent and disclose gaps in coverage.
- For each verified finding, give the command, actual and expected output, impact, and who found it. Say "no verified findings" if none survive.
- For each adversary, count the findings you dropped and explain why.
