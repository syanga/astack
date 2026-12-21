---
name: arena
description: Competing parallel attempts. Use when asked to try multiple independent approaches, compare them, and synthesize the best result.
---

# Arena

Fan out N parallel attempts at the same task, pick the strongest as the base, graft the best parts of the others into it, and verify the result.

When another workflow calls arena, return the synthesized artifact and evidence to it. The caller owns implementation and delivery beyond that artifact. A design request produces sketches, not production edits.

Open a todolist with one entry per phase (Frame, Fan out, Cross-judge, Pick, Graft, Verify) before launching anything.

## Phase A: Frame

Every candidate gets the same prompt, so the prompt is the contract.

1. State the artifact each candidate is producing.
2. Derive the rubric, 3-6 concrete gradeable criteria for what success looks like on *this* task. It is the picker's tool in Phase D. Candidates see the task, constraints, and acceptance requirements, not the rubric.
3. Pick the runners and a time or attempt budget. Honor the caller's candidate count and design criteria. Prefer fresh candidates from different available providers (Claude, Codex, or Antigravity), following [provider execution](PROVIDERS.md). If a provider is unavailable, use separate native contexts and disclose the reduced diversity. Same-model attempts are valid but are not cross-provider coverage.
4. Pin the source revision and give every candidate the same grounding snapshot, including relevant uncommitted work. Give each candidate its own output location, an isolated worktree for code or a temporary directory for sketches, per [separate-before-serializing-shared-state](../principles/separate-before-serializing-shared-state.md). Read-only runners return text for the parent to save.

## Phase B: Fan out

Dispatch the candidates within the concurrency limit, queuing the rest. Give each the task, the shared grounding, its own output path, and instructions to produce the artifact and a short rationale naming the alternatives it considered and what it rejected. Keep candidates independent until their outputs are complete.

If a candidate produces no output, note the dropout and replace it within the budget. Comparison needs at least two usable candidates. If that is impossible, return the available work as an incomplete comparison. Without delegation, develop distinct alternatives yourself and disclose that they were not independently produced.

## Phase C: Cross-judge

After every candidate has finished or failed, run one fresh read-only judge through [provider execution](PROVIDERS.md), from a different provider than the parent when one is available. The judge sees the rubric and the frozen candidates under neutral labels, without provider identities or the parent's preference. While you read in Phase D, it scores each criterion and recommends a base. If no independent judge is available, do the rubric comparison yourself and report that limitation.

## Phase D: Pick a base

Read every candidate end to end before picking. Score each against the rubric criterion by criterion, not on holistic feel, and compare with the judge. Agreement supports the pick but does not prove it. For disagreement, inspect the evidence, tradeoffs, and rubric before deciding.

Pick the base a future maintainer can extend most easily without breaking invariants. When two feel tied, prefer the cleaner boundary or smaller API, per the [Laziness Protocol](../principles/laziness-protocol.md).

## Phase E: Graft

Walk each losing candidate once more for what is worth porting into the base, usually one or two things per candidate, not most of it. Fold each graft in by hand, per [redesign-from-first-principles](../principles/redesign-from-first-principles.md), so the result stays coherent under one mental model. Don't paste mechanically.

If the candidates converge on one shape, record the agreement and verify that shape. No graft is needed. Divergence can expose valid alternatives or missing constraints. Compare the tradeoffs first, and reframe and re-run only when unresolved requirements block a sound choice, within the remaining budget.

## Phase F: Verify

Verify the synthesized artifact like any other output, per [prove-it-works](../principles/prove-it-works.md), even when its source candidates passed. For a defect, revisit the requirement, candidate, or graft behind it and repeat the affected checks. If the budget ends first, return the unresolved failure. For UI choices, follow [prototype](../prototype/SKILL.md) and preserve the user's selection before production work.

## Outputs

One synthesized artifact, with a short synthesis note alongside. The note names the base and why, the judge's verdict or why no judge ran, each graft with its source candidate, what was rejected and why, the provider, model, and reasoning effort of each runner when known, dropouts, coverage limits, and the verification result. Reuse the caller's rationale or task record. For an existing decision trail, reference the synthesis through [show-me-your-work](../show-me-your-work/SKILL.md).

Before ending, reconcile every runner to completed, stopped, or still owned with an explicit handoff. For a session transfer, follow [handoff](../handoff/SKILL.md), keeping the candidate paths, the source snapshot, any pending judgment, and workspace cleanup information.
