# Explain the number

Apply before you measure, before you estimate a run time, and before you trust, report, or act on a number you measured: a speedup, a regression, a throughput, a latency, or an eval result.

- **Write the decision before you run.** Name the result that would change it, and the noise floor. Stop when the run-to-run spread is larger than the effect.
- **Ask "why not double?"** Name the resource or code path that bounds the result, such as a core, a lock, the disk, the network, or the load generator. Get it from a profile or counters taken during a run. For a duration, get it from a per-step timeline of recorded timestamps, including steps inside delegated work. A guess from reading the code is not a limiter.
- **List what else the number could be measuring** (errors, skipped or cached work, code that never ran, an untuned side, noise, a piece too small to matter end to end) and rule out each one with evidence.
- **Keep the run count, the spread, and the limiter with the number**, in the notes or a linked artifact.

For a performance number, follow the [benchmark checklist](../perf-issue/BENCHMARK-CHECKLIST.md). For an eval result, ask whether every run did the task, whether the gap holds across trials and models, and whether the scenario matters.

You skipped this when a run started without a result that would change a decision, when a number lacks its run count, spread, or limiter, or when the claimed time saved is larger than the time the changed piece took.

Distinct from [Prove It Works](prove-it-works.md), which checks that an output is real.
