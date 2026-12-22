# Keep a long-running skill moving

`hook.py` is a `Stop` hook for Claude Code, Codex, and Antigravity. It blocks
the end of a turn while a `full-send`, `orchestrate`, `hillclimb`, or
`hillclimb-council` run recorded with `run_state.py` (or a legacy `full-send` store
with `units.tsv`) is active and nothing will wake the session. Runs that do not write
`run-state.json` or a `units.tsv` store are not blocked. The block names the run's
state file, its predicate and progress, and its unfinished units. Then the model
either continues the run or records why it waits. The harness marks the next stop,
with `stop_hook_active` in Claude Code and Codex and `continuationActive` in
Antigravity. The hook lets that stop end the turn.

## Run state

`run_state.py` keeps the state in `<store>/run-state.json`:

```sh
python3 run_state.py init --store <store> --mode hillclimb --predicate "p95 < 200 ms" --budget 20
python3 run_state.py update --next-iteration
python3 run_state.py update --unit attempt-7=running
python3 run_state.py update --status waiting_gate
python3 run_state.py finish
python3 run_state.py status
python3 run_state.py clear
```

`init` and `update` register the state file for the session under
`${ASTACK_CACHE_DIR:-$HOME/.cache/astack}/active-runs/<session_id>.json`. They read
the session ID from `--session-id`, `CLAUDE_CODE_SESSION_ID`, `CODEX_THREAD_ID`, or
`ANTIGRAVITY_CONVERSATION_ID`. Commands without `--state` or `--store` use that
registration. `finish` sets the status to `done` and drops the registration. `clear`
drops the registration and keeps the file.

## When the hook blocks

The hook finds the run through the session's registration. Antigravity runs need
one, because the hook cannot parse Antigravity transcripts. In Claude Code and
Codex, the hook falls back to the newest `run-state.json` path in the assistant's
own messages in the transcript, which survives compaction.
It blocks when all of these hold:

- The status is `active`. `waiting_gate`, `paused`, and `done` let the turn end.
- No unit is `running`. Record a worker, delegate, or other thread that will wake
  the session as a `running` unit.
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
