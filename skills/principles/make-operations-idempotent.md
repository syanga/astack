# Make operations idempotent

Apply when designing commands, lifecycle steps, or processing loops that run amid crashes, restarts, and retries.

Design every state-changing operation to converge to the correct state however many times it runs and wherever the previous run stopped.

Derive each step from the state that exists, not from what the previous run meant to do. Read the current state, compare it to the goal, and apply only the difference.

Anything a run leaves behind (a lock, a temporary file, a half-written record, a claimed job) must be recognizable as stale by the next run. Judge staleness by evidence that holds wherever the previous run could have stopped, not only in the common case.

These patterns apply the principle:

- **Convergent startup.** Scan for existing state, clean stale artifacts, and adopt live sessions.
- **Content-based cleanup.** Compare by content, not by creation order.
- **Atomic writes.** Write to a temporary path and rename it into place.
- **Self-healing locks.** Create the lock exclusively, for example by linking a fully written temporary file into place. Record the holder's PID, process start time, and boot ID, because a PID alone can be reused after a crash or reboot.
- **Idempotent scheduling.** Failed work respawns cleanly, and fresh input is regenerated after each cycle.

The test: what happens if this runs twice? What if the previous run crashed at every possible point? If the answer depends on what was left behind, add a reconciliation step.
