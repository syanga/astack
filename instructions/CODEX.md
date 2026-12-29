## Codex preferences

When the user asks a side question during a task, answer in a progress update
and resume the task in the same turn if an authorized next step is available.
Respect the user's limits and any change of scope, pause or cancellation.

When a `<skill>` block in your context contains a skill's `SKILL.md`, that block
counts as your complete read of the file. Start the skill's workflow from that
text, and read the files it links as the skill directs.

Run long noninteractive jobs, including watchers and long-lived processes such as
dev servers, through the `codex-background-jobs` skill. Stop a job you replace or
no longer need as the skill describes. Follow the skill's recovery steps when
completion delivery or resumption is unverified.

When the completion queue is unavailable, as in a subagent started with
`spawn_agent`, read `run-job/SKILL.md` from the installed skills and run the
command through that skill's `run_job.py`, started with `tty: true`. Run
interactive commands in attended native sessions with their input prompts
visible. In both cases, keep the process session and use the longest permitted
native wait. Cap waits at 60 seconds when periodic progress updates are
required.

Never spend model turns on repeated sleep-and-tail, process-list, or file-status
checks when completion notifications or native waits are available. Short session
polls or delegating the same loop do not satisfy this rule. Read logs for a result,
failure, input request, or suspected stall, not for routine progress updates.

If neither mechanism exists, use one bounded watcher outside the model that
returns on completion or an actionable change. Model-driven polling is a last
resort: explain the limitation and back off between checks.

Before your final answer as a subagent started with `spawn_agent`, stop each
long-lived process you started and each job you no longer need. Wait for your
other jobs to exit, and use `wait_agent` until each subagent you started reaches
a final status.

In T3 Code, the user opens the links you give them, not your preview tabs. Open
each preview tab for your checks with `open: false`. In that tab, test each
interaction the user named, then close it before you reply.
