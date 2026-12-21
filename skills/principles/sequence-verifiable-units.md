# Sequence work into verifiable units

Apply to multi-step work (sweeps, migrations, runs of similar edits) and to how you stack commits and PRs.

Order work as small units that each end in a state you can check, and do not advance until the current one is green.

In a sweep, migration, or run of similar edits, each unit is a bracket: known-good state, one change, run the check, proceed. Rebase onto clean trunk first so every check measures against the real baseline. Run the per-unit check even when a tool does the edits.

For feature work, each slice cuts a narrow but complete path through every necessary layer (schema, API, UI, tests) and is demoable or verifiable on its own. State which earlier slices must finish before each slice can start.

Deliver in the order that proves the work. The failing test comes first, then the fix, and the two form one verifiable unit. Other orders put the subtraction before the reshape, the baseline before the treatment, and the scaffold before the feature. Each unit lands with its checks passing, so the stack reads as an argument to a reviewer.

The sequencing complement to [Prove It Works](prove-it-works.md), which keeps each check real, and [Build the Lever](build-the-lever.md), which makes the per-unit check cheap.
