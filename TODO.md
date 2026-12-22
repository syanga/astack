# TODO

## Enforce Codex background-job routing with a hook

Codex follows `instructions/CODEX.md` to route background jobs, watchers, and
long-lived processes through `codex-background-jobs`, but nothing enforces it.
Codex 0.179.0 runs `PreToolUse` hooks, but no exec call parameter marks a call as
background. A hook cannot tell a background job from a foreground command.
When Codex adds that marker, add a hook like
[claude-background-jobs](hooks/claude-background-jobs/README.md) to
[settings/codex-hooks.json](settings/codex-hooks.json) that denies background
calls that skip `codex-background-jobs`.
