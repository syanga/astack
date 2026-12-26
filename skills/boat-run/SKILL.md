---
name: boat-run
description: Run repeated CPU experiments on Boat, reuse a sandbox from a snapshot, or fetch results, check status, stop, or delete a research lane. Use jobgate for disposable repository checks.
---

# Run CPU experiments on Boat

Use [boat_run.py](scripts/boat_run.py) when the user authorizes remote work on
Boat. For local work, keep the files and compute on the local machine.

1. Check `boat limits --all` and `boat snapshots --json`. Choose a trusted
   snapshot with Python 3 and the tools the command needs. Check the remaining
   hours, start limits, and cost of the next start against the user's budget.
   Stay within included credits unless the user authorizes extra charges.
2. From the local project root, choose a unique project name and a lane for
   one series of runs. Check `status` first. Use the same pair across runs.
   Give concurrent experiments different lanes, including across machines.
3. Name each input file, including any ignored file the user wants to send.
   Check that the selection contains no credentials. Use relative paths to
   regular files. The runner copies only those inputs and leaves other files
   in the lane intact. Omit unchanged inputs on later runs.
4. Run the command after `--`. Choose a lifetime in seconds that covers
   startup, transfers, and computation. Start with the small machine.
   Use a larger one only if the workload needs it and the budget permits it.

Replace the runner path with the installed script's path. For example, run
two trials with the same cache and retrieve the second report.

```sh
runner=/path/to/boat-run/scripts/boat_run.py
python3 "$runner" status --project solver --lane tuning
python3 "$runner" exec --project solver --lane tuning --snapshot solver-v2 \
  --ttl 3600 --input train.py --input data/tiny.csv -- python3 train.py --seed 1
python3 "$runner" exec --project solver --lane tuning --snapshot solver-v2 \
  --ttl 3600 --pull out/report.json -- python3 train.py --seed 2
```

The command runs in `/home/user/astack-work`. Use the interpreter's full
path if the snapshot has a virtual environment. The runner streams output
and tries to fetch the requested files even if the command fails. Check the
exit code and inspect the file. A previous run's output can persist on disk.
Use distinct output paths when you need to distinguish trials.

## Manage a lane

Run one of these commands with the same project and lane.

```sh
python3 "$runner" status --project solver --lane tuning
python3 "$runner" pull --project solver --lane tuning out/report.json
python3 "$runner" stop --project solver --lane tuning
```

Pull from a running lane before you stop it. Downloads replace local files
at the requested paths. Stop an idle lane to save credits. Check Boat's
retention period before relying on the stopped disk. The next `exec`
resumes it. Choose a new lane for a different snapshot or machine size.

If a connection drops, inspect the sandbox with `boat ps` and `boat history`
before you repeat the command. If a resume fails, preserve the disk and
report the error.

Only when the user authorizes permanent removal, confirm the project and
lane with `status`, save any results they need, then run
`python3 "$runner" delete --project solver --lane tuning --yes`.
Check `status` again to confirm removal.
