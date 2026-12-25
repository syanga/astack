---
name: bug-fix
description: Bug fixes. Use when the user wants wrong behavior fixed, such as a crash, a hang, a failing test, or an agent doing what its instructions should prevent. For a slowdown, use perf-issue.
---

# Bug fix

**You own this task. Plan, review, verify.** Review the findings and diff yourself.

Be scientific. Tie each fix to runtime evidence. When evidence refutes a hypothesis, remove the experimental changes it motivated while preserving unrelated work. Ship the smallest root-cause change the evidence justifies.

0. Read [scale the workflow](../principles/scale-the-workflow.md) before anything else in this skill.
1. Reproduce the user's failure yourself through the affected UI, CLI, or API in an authorized environment. Use [diagnosing-bugs](../diagnosing-bugs/SKILL.md) phases 1 through 4 for the feedback loop, minimization, and cause. This workflow owns implementation and delivery below. Use the available control tools. When an agent does what its instructions should prevent, reproduce that behavior with the before runs in writing-for-agents' [Test a behavior change](../writing-for-agents/SKILL.md#test-a-behavior-change). If access prevents reproduction, state what you tried and the specific missing access or artifact. Continue useful investigation with unverified hypotheses clearly labeled.
2. Narrow the cause with the diagnosis loop. Use [how](../how/SKILL.md) for the affected subsystem, unless you already hold a traced model of it. For a regression, use [why](../why/SKILL.md) for its history. When how and why both run, run them in parallel. Each experiment should distinguish the remaining hypotheses. Confirm the mechanism with runtime evidence before designing a fix.
3. Plan the fix. Read [fix root causes](../principles/fix-root-causes.md) and [redesign from first principles](../principles/redesign-from-first-principles.md) before patching an existing formula, heuristic, or gate, and compare deleting or replacing the flawed mechanism against bounding or guarding it, even within one function. If the fix crosses a function boundary, read [architect](../architect/SKILL.md) first. Before implementation, follow [tdd's bug-fix workflow](../tdd/BUG-FIX.md) to establish failing-before evidence at a practical test boundary, or explain the alternative check. When you delegate the fix, give the worker the scope, confirmed mechanism, reproduction command, and acceptance criteria. Review the diff.
4. Verify on the same UI, CLI, or API. Rerun the original reproduction, the regression check, and relevant adjacent checks. "Inconclusive" or a check of a different interface is not a pass. Apply diagnosing-bugs' cleanup and intermittent-failure criteria.
5. Keep the failing-before and passing-after evidence. Follow [sequence-verifiable-units](../principles/sequence-verifiable-units.md) for ordered commits when the work has several units.
6. End with [review-pr](../review-pr/SKILL.md) in fix-and-review mode against the revision the fix started from. Run it for every fix, however small. Its reviewer is independent of you, so reviewing the diff yourself does not replace it. When the task's delivery scope includes a PR, use [open-pr](../open-pr/SKILL.md) instead, which ends with review-pr. Merging is a separate action.

For a unit in a multi-phase plan, follow [the shared execution-state convention](../orchestrate/STATE.md). Reuse its store. For a session transfer, read [handoff](../handoff/SKILL.md). Include the reproduction command, hypotheses ruled out, current instrumentation, and evidence paths.

**Reply:** what was broken, root cause, fix, and verification. Include redacted failing-before and passing-after output, or state which evidence is unavailable.
