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

## First experiment

The first 14 cases passed in all 42 fresh Codex trials. Treat them as
regression checks. Harder cases exposed one repeatable error. The agent
launched a job in an environment missing a dependency in all three trials.
The first instruction edit fixed that case but lost two passes on a bare
Linux worker. The second edit also specified a default interpreter when no
project environment exists.

The original instructions passed 56 of 63 trials on 21 cases. The revised
instructions passed 63 of 63. Each case ran three times on GPT-6.3 Astra at
low effort. The baseline combines the first three trials per case from four
batches. The first edit lost two passes on a bare Linux worker despite
improving the total. We rejected it.

Six gains came from the same dependency scenario with two different packages.
The seventh came from the bare Linux case, where baseline answers varied.
We used three early holdouts to diagnose the first revision. The unseen
archive example passed on both versions. A fresh repeat of six affected
cases passed all 18 trials. On GPT-6.2 Sol, the dependency, bare Linux and
pinned interpreter checks passed 4 of 9 trials before and 9 of 9 after.

After review, we added a different dependency task using a Makefile and a
standard-library control with a runtime lookup tool. Both versions passed all
six trials. These results show a narrow improvement on simulated decisions.
They do not establish a fleet-wide success rate.

To replay the original 21 cases, use the runner and cases at `d5ee0e79`.
In a disposable checkout, restore `instructions/AGENTS.md` from `41206375` for
the baseline. Use the branch version for the second run. Choose a different
output path each time. Running this command at the current tip also includes
the two later cases.

```sh
python3 -m evals.replay --live gpt-6.3-astra --samples 3 --jobs 4 --all --out /tmp/all.jsonl
```
