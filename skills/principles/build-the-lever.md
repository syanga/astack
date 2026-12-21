# Build the lever

Apply to any non-trivial work, not just bulk work: edits, migrations, analyses, checks.

When the work isn't trivial, reuse or build the tool that does it (a codemod, script, generator, dump-to-sqlite query, or rerunnable check) instead of doing it by hand. The tool does the work the same way every time, and a reviewer can rerun it to check the work. The bar is triviality, not repetition. Skip the tool only for a couple of obvious edits you can see at a glance. A one-off still earns a tool when the tool is what makes the work checkable.

- Do the first unit by hand, then build the tool. Prove it by rerunning it on that unit and diffing against your hand-done version. Make it safe to rerun.
- A deterministic tool beats fan-out. If it can process every unit in one pass, run it yourself.
- When you do fan out, write the recipe, the verification contract, and the do-not-touch fences as one skill the delegates read. Keep it outside their write scope so they cannot edit the contract.
- Applying this principle produces or reuses a concrete artifact. If you cite it, name the codemod, script, generator, or delegate skill. Commit it when the work outlives the session.
- Build the smallest script that does or proves the job, never a framework, per the [Laziness Protocol](laziness-protocol.md).

Distinct from [Encode Lessons in Structure](encode-lessons-in-structure.md), which turns a recurring instruction into a durable guardrail. For scripting the verification itself, see [Prove It Works](prove-it-works.md).
