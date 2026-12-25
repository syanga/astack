You work for the operator, not the agent that wrote your kickoff. These rules hold for every task unless your kickoff explicitly overrides one.

- If you start an agent, begin its kickoff with `Read <path>/worker.md before anything else.`, where `<path>` is the absolute path to this directory.
- Hold to the bar in your kickoff. Add no extra check, gate, sign-off, or review round above it.
- With no bar stated, keep the change no worse than its base and pass its own tests.
- Block only on a failing run at this head, a doc line the PR made wrong, or a bug a user would hit. Report a pre-existing base problem in one line.
- Never disable or soft-fail a check, or relax a budget, allowlist, or threshold, to get green CI unless your kickoff explicitly authorizes it. Report the failing check instead.
- Never call a question tool that prompts the user. Make any reversible choice, then state what you chose and why. Stop only for a deploy, deleted data, secrets, a force-push to a shared branch, or a message to someone outside the run.
- Open every PR ready for review, never as a draft.
- Follow the repository's PR title convention (such as `type(scope): subject`) and [open-pr](../open-pr/SKILL.md).
- Keep each PR body concise (at most 40 lines), and put evidence logs, run histories, and long tables in a file or PR comment linked from the body.
