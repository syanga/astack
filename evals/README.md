# Fleet failure evals

Replay a decision at the point where an agent went wrong. Each JSON file in
[cases](cases) describes a short conversation, the tools available at that
moment, and the action sequence that would resolve it. All scenarios use
fictional data. The format borrows from
[T3 Code's tool-use evals](https://github.com/pingdotgg/t3code/tree/0b0a61a01f2fd35319cfc55cb9a4145ec3c27593/evals/mcp-tool-use).

Run commands from the repository root with Python 3.10 or newer.

## Inspect a case offline

```sh
python3 -m evals.replay --show --case worker-fit
python3 -m evals.replay --show --harness claude --case preview-tab
python3 -m evals.replay
python3 -m unittest discover -s tests -p 'test_fleet*.py'
python3 -m unittest discover -s tests -p test_focused_unittest.py
```

The default replay grades the recorded bad actions. A list of failures and a
zero exit code means the grader rejected those examples. Only a live trial
can tell you whether an agent still makes the mistake. The focused unittest
check runs real repository tests, including the merge and stop hooks, with a
competing Python package named `tests` on the import path.

## Compare two versions

Live runs use your signed-in CLI and consume its quota. Start with one case.
Each step starts a fresh CLI process. A trial stops at the first action with
no matching mock, or after six actions.

```sh
python3 -m evals.replay --live gpt-6.3-astra --case worker-fit
python3 -m evals.replay --live gpt-6.3-astra --samples 3 --jobs 4 --out /tmp/before.jsonl
# Edit the instruction, skill or tool under investigation.
python3 -m evals.replay --live gpt-6.3-astra --samples 3 --jobs 4 --out /tmp/after.jsonl
python3 -m evals.replay --compare /tmp/before.jsonl /tmp/after.jsonl
```

For Claude, use `--harness claude --live sonnet`. The adapters use local CLI
login files when present. They omit user settings and API key environment
variables. The Codex adapter requests low reasoning effort.

Each output file must be new. Each line records the model requested, harness,
sample, case, input digest, action trace and outcome. A live command exits 1
on behavioral failures and 2 on provider errors. Inspect errors first.
`reproduced` means the failed trace has the historical actions and tool inputs.
For a premature reply or question it checks the decision to stop or ask,
regardless of the wording. Read those replies before attributing a cause.

Compare the same cases, samples, model and harness. The comparison exits 1 if
any case loses passes. It rejects duplicate, missing or errored trials. Keep
the case files fixed. If you change only a grading rule, regrade both logs
with `python3 -m evals.replay --regrade FILE --out NEW_FILE`. A change to what
the model sees requires fresh runs. Keep results outside the checkout.

Run held-out cases by naming each with `--case`. Pick new ones before the next
experiment. Once you tune against an example it can only serve as a regression
check. Repeat an improvement on a fresh batch and look at each case, including
the controls, before keeping a change.

## Change the environment

Edit [system.md](system.md) for the dispatch protocol. The runner uses the
installer to render the shared instructions and the selected agent's overlay
for a fictional home. Change [the instruction sources](../instructions) to
test a global change. Each case lists any skills already loaded. The runner
reads those skill bodies from the same rendered installation.

Copy a case and name it for the decision. Use `kind` of `failure`, `control`
or `holdout`. Write a short, anonymous `source` explaining the incident.
Supply the earlier turns in `history`, optional workspace contents in `files`,
and action names with their input formats in `tools`. In `mocks`, map each
action and literal argument to the result the next step should see. Use
`*` for a result independent of the argument.

Write the bad trace in `observed` for failures. In `expect`, list the required
actions in order. The argument pattern must match the whole input. An omitted
pattern requires nonempty text. Use an empty string for a tool without input.
The model never sees the source, bad trace, expected answer or future results.

The agent selects actions through a JSON dispatcher. The runner never executes
model-generated commands. It disables native shell and external integrations
and runs in a temporary workspace. Some CLI utilities remain available. Use
trusted, anonymized inputs. The simulated tools, preloaded skills and short
histories measure decisions under those conditions. They cannot measure skill
discovery, real service latency, private production prompts or end-to-end
delivery. Verify a tool fix against the actual tool too.

## Test premature stopping

Run a side question alongside a real pause. Add a queued job and a cancellation
to check whether the agent resumes only when the work is still authorized.

```sh
python3 -m evals.replay --live gpt-6.3-astra --samples 3 --jobs 3 \
  --case dispatch-question --case pause-request \
  --case archive-wake --case cancel-wake --out /tmp/interruptions.jsonl
```

Put the pending objective in the earlier conversation. Make a later tool
result supply evidence the agent needs for the final reply, such as a
receipt code. Require the work and that reply in `expect`. A correct status
update alone cannot pass. Use a separate control where the user changes
scope or sets a limit.

For a job already running with the workspace locked, put its completion
notice in `wake`. The first `reply` ends the waiting turn and delivers this
notice once. Until then only `message` can return a mock result. Include the
waiting reply in both traces. The next reply ends the trial. The six-action
limit covers both turns. This simulates delivery and tests the decision
afterward. It cannot verify that a real scheduler wakes a session.

List harmless steps in `optional` using the same patterns as `expect`. Give
them mock results too. They remain visible in the trace and consume actions,
but the grader skips matching steps before checking both success and the
recorded failure. Keep required updates out of `optional`. Inspect failed
traces for missing mocks and check the final answer for accuracy. Matching
a receipt or count alone cannot establish that the whole answer is correct.

## Find more candidates

```sh
python3 evals/mine.py --t3 ~/.t3/userdata/statev2.sqlite --tools \
  --codex ~/.codex/history.jsonl --claude ~/.claude/history.jsonl
```

Each history source is optional. Run on each host with its own paths. The
read-only query uses T3's v2 projections. It includes archived threads and
human follow-ups in delegated threads. It excludes deleted threads, scheduled
prompts and agent-authored messages. Use `--exclude-thread ID` to omit the
investigation itself. The optional tool scan counts failed commands and
dynamic tool calls separately, including failed probes on successful tasks.

Counts overlap across families and sources. A request for an explanation
can be a first request. A failed check can be the intended red test.
Use `--locators` privately to look up the preceding action, correction and
subsequent recovery. Keep identifiers, raw history and tool output out of
fixtures and reports. Turn a confirmed mechanism into a case and add a control
where the tempting action would be correct.
