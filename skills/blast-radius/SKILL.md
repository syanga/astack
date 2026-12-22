---
name: blast-radius
description: Trace what a change could break beyond the diff. Use when asked about downstream risks or when a shared change depends on one safety claim that needs a real test.
---

# Blast radius

[How](../how/SKILL.md) explains what the code does. [Why](../why/SKILL.md) explains how it got that way. Find what the change could break elsewhere, including effects a caller search misses.

## How strong is the evidence?

For each safety claim, go as far as practical and report the highest level you reached. Test the key claim at level 4 or higher.

1. You asserted it.
2. You cited a specific `file:line` in the project or library.
3. You traced the failure step by step and showed why it can't happen.
4. You ran a script or test against the real code that fails if you're wrong.
5. You reproduced the behavior in the running app.

## Check the change

1. Read the diff and the PR's commits when available. Identify the symbols the change adds, modifies, or removes. Trace what now behaves differently.
2. Find the one fact that would rule out most of the risk. For example, "this call only drops already-dead cache entries and does nothing else."
3. Check the library's source at the pinned version and any local patches. Trace timing through microtasks, unmount, and teardown. Follow data through API responses, database columns, wire formats, feature flags, and consumers in other languages.
4. Separate confirmed risks from cases you ruled out. Cite the code and estimate each risk's likelihood and cost. A search that finds nothing is still an answer. Never make up a caller or an API.
5. Prove the key fact by running real code. One small script can import the library the app ships and call the exact function in question. If you can't run it or the result is inconclusive, mark the fact unproven.
6. For a broad change, use [arena](../arena/SKILL.md) to ask independent models the same question and combine their evidence.

## Report

- Explain what changed, including indirect effects.
- State the key fact, its evidence level, the command, and the actual output. Say whether the run proved or disproved it, or left it unproven.
- For each risk, give the failure, `file:line`, likelihood, impact, and how to check it. List cleared cases separately with the evidence that ruled them out.
- Include the smallest test or repro that would catch the failure before merge.

Apply [unslop](../unslop/SKILL.md) and remove private details before sharing evidence publicly.
