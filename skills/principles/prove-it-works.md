# Prove it works

Apply after completing a task, before declaring done.

Verify every output by checking the real thing directly. Run the feature, read the actual value, and inspect the diff. Proxies such as file mtimes, output freshness, self-reports, cached screenshots, and "it compiles" do not count. When a check fails, suspect the observation method before the system.

- Check process liveness directly, not through derived state.
- For code, a build is necessary but not sufficient. Run the actual feature path, check that data flows from input to output, and test each integration end to end over its full communication path.
- For delegated work, inspect the output artifact (the diff, the file contents, the runtime behavior), not the delegate's summary.

Script the check when you can. A deterministic script that reruns the comparison beats a one-time look. Keep its output visible for the human. Commit it only for large or complex work, such as a big port or migration, where the trail must be auditable later.
