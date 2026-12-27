# Keep a long-running skill moving

`hook.py` is a `Stop` hook for Claude Code, Codex, and Antigravity. It blocks
the end of a turn while a `full-send`, `orchestrate`, `hillclimb`, or
`hillclimb-council` run recorded with `run_state.py` (or a legacy `full-send` store
with `units.tsv`) is active and nothing will wake the session. It also blocks
when a running unit in an active run is overdue. Without either store, the hook
lets the turn end. After a block, the model continues the run or records why
it waits. The agent marks the next stop
with `stop_hook_active` in Claude Code and Codex and `continuationActive` in
Antigravity. The hook lets that stop end the turn.

## Run state

`run_state.py` keeps the state in `<store>/run-state.json`:

```sh
python3 run_state.py init --store <store> --mode hillclimb --predicate "p95 < 200 ms" --budget 20
python3 run_state.py update --next-iteration
python3 run_state.py update --unit attempt-7=running --worker thread-7 --stuck-after 30m
python3 run_state.py update --status waiting_gate
python3 run_state.py status
python3 run_state.py finish
python3 run_state.py clear
```

`init` and `update` register the state file for the session under
`${ASTACK_CACHE_DIR:-$HOME/.cache/astack}/active-runs/<session_id>.json`. They read
the session ID from `--session-id`, `CLAUDE_CODE_SESSION_ID`, `CODEX_THREAD_ID`, or
`ANTIGRAVITY_CONVERSATION_ID`. Commands without `--state` or `--store` use that
registration. `finish` sets the status to `done` and drops the registration. `clear`
drops the registration and keeps the file.

On `init` or `update`, pass `--worker <id>` or `--unit-pr <url>` with exactly one
`--unit`. The deadline from `--stuck-after` applies to every unit marked `running`
in that command. Use seconds, minutes, or hours from now (`90s`, `30m`, `1h`),
or a UTC timestamp such as `2026-12-24T12:00:00Z`. Entering `running` sets `started_at`. Passing a worker or deadline while running
resets the start time; changing an already-recorded worker without `--stuck-after`
clears the prior deadline. Leaving `running` clears `stuck_after`.

Time in `waiting_gate` or `paused` does not count toward a deadline. Each `update`
to a waiting run moves its deadlines, including UTC timestamps, later by the time
since the state's `updated_at`. A unit added during the wait keeps its full
duration, and a unit that was overdue before the wait stays overdue. A deadline
that the command itself sets is stored as given.

## Merge authorization

`init` leaves `merge_authorized` unset (`null`) unless you pass
`--merge-authorized` or `--no-merge-authorized`. The latter sets it to `false`.
The [merge gate](../merge-gate/README.md) then blocks merges in the registered
session until the run is done, including while paused.

Use full GitHub PR URLs for `--pr` and `--unit-pr`. When merging is forbidden,
`init` and `update` lock those URLs across sessions. The locks survive `finish`
and `clear`, and `finish` does not re-lock a PR already unlocked with
`allow-merge`. A later `update` on an open no-merge run locks its recorded PRs
again. Only after the user explicitly authorizes merging, run
`python3 run_state.py update --merge-authorized` for the run and all locks this
store created. After handoff, `python3 run_state.py allow-merge --pr <url>`
unlocks one PR without a registration. It leaves the run's policy unchanged.

## When the hook blocks

The hook finds the run through the session's registration. Antigravity runs need
one, because the hook cannot parse Antigravity transcripts. In Claude Code and
Codex, the hook falls back to the newest `run-state.json` path in the assistant's
own messages in the transcript, which survives compaction.

In an active run, a running unit at or past its deadline blocks the first stop
even if other workers, background tasks, or scheduled wakeups remain. Audit the
overdue units before extending their deadlines or replacing workers. A second
stop and Antigravity errors, limits, and cancellations still end the turn.

Otherwise, the hook blocks when all of these hold:

- The status is `active`. `waiting_gate`, `paused`, and `done` let the turn end.
- No unit is `running`. A running unit without a deadline still lets the turn end.
- Claude Code reports no background task or scheduled wakeup, and Antigravity
  reports `fullyIdle`. Codex reports neither.
- In Antigravity, `terminationReason` is `NO_TOOL_CALL`, so a stop after an error,
  a limit, or a user cancel ends the turn.

A unit is finished when it is `done`, `abandoned`, or `zombie-reconciled`.

## Legacy full-send stores

Without a run state, the hook falls back to a full-send store that has a
`units.tsv`. It acts when the session's history holds the user's `/full-send`
command in Claude Code or `$full-send` in Codex, and not when the model loaded
the skill itself. It reads the store from the first `assumed-decisions.md` path in
the assistant's own text after that command. It blocks when no unit is `running`,
some unit is unfinished, and the latest order in `preferences.md` is not
`Dispatch paused`. While a gate in `gates.md` is open, `blocked` units count as
finished.

When the hook cannot read the transcript or the state, it lets the turn end.
