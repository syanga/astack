# Fix root causes

Apply when debugging.

Fix the fault, not the place where it surfaced. The root cause is the first place the system did something it should not do, or failed to handle a state it should handle.

- Reproduce first. Ask "why" until the answer is a wrong decision in the code. When stuck, instrument and read the actual state and error instead of guessing.
- Ask whether the state that triggered the symptom is legitimate. If it is, handle it where the code broke. If it should never exist, a check there hides the bug, so find what produced it. Guards, retries, swallowed errors, clamped values, and discarded state are the usual ways to hide a bug. Validation belongs at the boundary, per [boundary discipline](boundary-discipline.md).
- If a workaround in code we control needs a paragraph-long comment to justify it, fix the code. For comments that explain constraints from external dependencies, follow [no-comments](../no-comments/SKILL.md).
- Fix the pattern, not the instance. Search for the same fault, fix every instance inside the change's scope, and note the rest.
- If the deciding fact took a deep dig, propose the cheap, always-on signal that would have shown it at first look.
- When something fails after a restart, suspect stale persistent state first, such as config files, caches, lock files, and serialized state. If clearing a state file restores behavior, make state validation the fix.
