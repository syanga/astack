# Redesign from first principles

Apply when integrating a new requirement into an existing design, or when fixing a flawed mechanism, formula, heuristic, or gate.

Build from the underlying problem rather than bolting a patch onto a broken design.

- Read all affected files and check the record with [why](../why/SKILL.md) before treating an existing mechanism as a fixed constraint.
- Name the premise the mechanism assumes and any concerns it conflates. Ask what you would build from scratch, and what you could delete, knowing this requirement or failure.
- Prefer deleting or replacing a flawed mechanism over bounding, clamping, guarding, or working around its output while its premise stays intact, per [fix root causes](fix-root-causes.md) and [subtract before you add](subtract-before-you-add.md).
- Propagate the change through every reference: types, docs, examples, and rationale sections.
- Design the whole change first, then deliver it incrementally.
