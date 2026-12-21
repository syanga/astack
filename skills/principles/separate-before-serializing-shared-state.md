# Separate before serializing shared state

Apply when concurrent actors might write to the same file, branch, key, or state object.

Identify the shared mutable state, such as files both actors read and write, branches both push to, and APIs both define and consume. Then ask whether the actors need one shared object or are publishing independent facts. Default to giving each actor its own file, key, branch, or state directory, and merge only where the state is read. Two workers writing their own field into one `state.json` is still shared mutation. `indexer-state.json` plus `metrics-state.json` is not.

Only when one shared write target is a real invariant, serialize access structurally (a lockfile, a single writer, sequential phases, compare-and-swap). Instructions and conventions are not concurrency control, and "we need a lock" is a design smell to check first.
