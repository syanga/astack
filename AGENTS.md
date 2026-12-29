# astack repository instructions

Edit global instructions in `instructions/`. Root `AGENTS.md` and `CLAUDE.md`
apply only to this repository.

## Skills

Before creating, importing, or modifying a skill, follow the repository-local
[author-skill workflow](.agents/skills/author-skill/SKILL.md).

Marketing skills live in `components/marketing/skills/` and install only with
`--component marketing`. Hooks live in `hooks/<name>/` with a `README.md`. For each
agent, `harnesses.json` lists the hooks it gets and the skills it does not get.

Put reusable lessons in the applicable skill or principle, and change history in
the PR. Keep adaptation records in the manifest and PR instead of separate
adaptation reports. Discover skills through installed metadata; do not maintain
skill inventories in the README or other overview documents.

## Verification

Run `python3 tests/run_tests.py` for the full suite in parallel (or
`python3 -m unittest discover -s tests -v` sequentially). Keep tests offline and confined
to temporary directories. Use Python 3.10+, the standard library, and Git for
scripts, with support for macOS and Linux.

`skills/show-me-your-work/scripts/log.sh` retains Bash as an upstream import
exception to the Python script convention. The scripts in `hooks/`,
`skills/run-job/`, `skills/codex-background-jobs/`, and `skills/hillclimb/` also run
on Python 3.9. Agents and their hooks run them with the system `python3`, which is
3.9 on stock macOS.
`scripts/jobgate.py` and the vendored `scripts/_vendor/tomllib` also run on
Python 3.9, because repositories' commands run jobgate with the `python3` on
`PATH`. `scripts/memory_guard.py` also runs on Python 3.9, because the README
tells users to run it with `python3`. The Python suite also tests the imported
decision-log helper.

## After merging

After merging a PR into `main`, update the local `astack` installation using
[astack-update](skills/astack-update/SKILL.md#run-the-update) before closing
out, unless the user asks to leave the local installation unchanged.
