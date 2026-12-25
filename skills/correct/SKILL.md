---
name: correct
description: Prevent a specific mistake from happening again or audit a repo for recurring agent mistakes. For a session retrospective, use reflect.
---

# Correct

## Diagnose the mistake

- **Specific finding.** Start with the evidence the user or calling skill supplied. Inspect the affected path and its checks. Before preserving or patching an existing mechanism, heuristic, or gate, check its history with [why](../why/SKILL.md) so its rationale comes from the record rather than assumptions. A targeted diagnosis needs no second occurrence.
- **Repository audit.** Group mistakes from recent commits, reverts, review comments, agent instructions, and workarounds by cause. For each class, cite two distinct incidents or one observed violation of a preexisting unenforced rule. Repeated instructions and missing checks alone count as zero incidents. Exclude classes without this evidence before proposing changes. Prioritize the most frequent classes still possible.

Read [encode lessons in structure](../principles/encode-lessons-in-structure.md) and apply its prevention hierarchy to each finding. Before proposing a clamp, guard, counter reset, or local patch, read [redesign from first principles](../principles/redesign-from-first-principles.md) and [fix root causes](../principles/fix-root-causes.md) to compare deleting or replacing the flawed mechanism against patching it. Assume the next agent will copy the nearest example. Look for an existing check that failed to run before adding one.

Report the cause, proposed change, and whether it is worth doing first. Put the evidence, destination, cost, verification plan, and why stronger options do not fit below. Cite the record or run data rather than assumed constraints. For diagnosis only, including the initial request from reflect, stop here without edits, commits, or external writes.

## Fix and prove

Fix only the findings in scope. Keep one reviewable diff per class, one commit each when authorized. For a design change, [migrate callers and delete obsolete internal paths](../principles/migrate-callers-then-delete-legacy-apis.md). Preserve paths external users still need and report the migration. Show how the original mistake is now impossible.

For a regression, follow [the bug fix test workflow](../tdd/BUG-FIX.md). Show the failure before the fix and the passing result after it. For a reverted mistake, replay the bad change in isolation. Repair or remove tests that miss broken behavior or fail on internal changes alone.

If the repo lacks Tier 0 module boundaries or URL-only comment checks, use [setup-repo-guardrails](../setup-repo-guardrails/SKILL.md) for the missing check that prevents the repeated mistake.

Prove each new check fails on the original mistake and passes on valid code. If violations are common, reject only new ones. Run the same command locally and in CI. Without CI, use the repo's check command or a tracked pre-commit hook that setup installs. If the check cannot run automatically, mark that gap in the rule table and report it.

## Keep the rule table

Keep the table in `AGENTS.md`, or `CLAUDE.md` if the repo lacks `AGENTS.md`. Track only remaining agent instructions, gaps in automation, and approved exceptions. Never add a row for behavior that code or tests fully enforce. Once you verify enforcement, drop the redundant instruction and its row. For exceptions, get the operator's approval and put only the suppression on the offending line. Record the file, rule, reason, expiry date, and actual approver in a separate row. At expiry, fix the code and remove the suppression or renew approval before changing the row.

Report what changed, the proof, and any gaps. Use [open-pr](../open-pr/SKILL.md) only when the delivery scope includes a PR.
