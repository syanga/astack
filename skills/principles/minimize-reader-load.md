# Minimize reader load

Apply when reviewing or shaping code that's hard to trace.

Reader load is the work a reader must do to understand code. It has two independent axes: layers to trace between the question and the answer, and hidden or mutable state to hold in their head. A flat file with 50 globals can be as hard to follow as a 6-layer adapter stack, so guard both. This is the human analog of [Guard the Context Window](guard-the-context-window.md).

- Collapse layers that cost more than they save: wrappers with one caller, adapters with no second implementation, and pass-through layers that repeat the same methods and arguments. Inline them.
- Prefer boundaries that hide meaningful decisions. A broad interface that hides little makes readers learn both the surface and the implementation. For module design, read [Deep Modules](deep-modules.md).
- Shrink state scope. Prefer returns over mutations, locals over fields, fields over module state, and module state over globals. Derive instead of sync.
- Name an invariant once at the boundary, not in every consumer.
- Before adding a layer or a piece of state, ask whether it cuts reader load elsewhere by at least as much.

The test: can a new reader answer "where does X come from?" and "what can change X?" in under 30 seconds? If not, cut layers or cut state.
