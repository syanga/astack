# Skill mechanics

The skill-specific branch of [`writing-for-agents`](SKILL.md). It covers what changes when the document is a skill: frontmatter, invocation, and router skills. Everything else about writing it is the universal reference in `SKILL.md`.

## Invocation

Every skill is **model-invoked**. Omit `disable-model-invocation` from `SKILL.md` frontmatter and omit `allow_implicit_invocation: false` from any `agents/openai.yaml`.

A model-invoked skill keeps its `description` in the catalog, so the agent can invoke it autonomously, other skills can reach it, and a user can still invoke it by name. Model-invocation always includes user reach. A model-invoked skill whose content is all reference is also one home for shared reference.

Do not restrict skills with `disable-model-invocation: true` or `allow_implicit_invocation: false`. User-invoked skills can fail to load when one message names more than one skill or command, and slash-command expansion duplicates context in harnesses that treat all text after the skill invocation as separate input.

Because every skill stays in the catalog, write each `description` as a sharp context pointer under the rules in `SKILL.md`:

- **Separate overlapping siblings.** When two skills cover adjacent tasks, state the boundary where tasks overlap (for example, `tdd` sends bugs to `bug-fix` and specs or ticket sets to `implement`, while `implement` sends small feature changes to `tdd`; `review-pr` sends deep adversarial hardening to `harden-pr` and scored multi-model feedback to `council`, while both send standard reviews back to `review-pr`; `perf-issue` sends sustained multi-iteration work to `hillclimb`, while `hillclimb` sends one-off speedups back to `perf-issue`).
- **Scope heavy, side-effecting, or interview workflows clearly.** For skills that start external writes, multi-model fan-out, paid API calls, or autonomous loops, name the specific task or user request in the trigger clause so routine prompts do not fire them. A skill whose procedure is an interview, waiting for the user's answers each round, triggers only when the user asks for it, because a headless run or a delegated worker cannot answer.
- **Scope hook-reference skills narrowly.** A skill that documents a harness hook stays model-invoked with a trigger limited to questions about how that hook works or why it blocked an action, and points task requests to the workflow skill.

Skills install as sibling directories under one `skills/` folder in every harness, so any skill can also read another's supporting files by relative path, for example `../orchestrate/STATE.md`.

## Splitting by invocation

This is the invocation cut of splitting. The sequence cut lives in `SKILL.md`. Split off a skill when you have a distinct leading word that should trigger it on its own (a trigger word you actually use in your prompts), or another skill must reach it. Every skill is model-invoked, so its always-loaded description adds context load, and that independent reach has to be worth it.

## Router skills

When a skill suite grows past what a human can remember, a **router skill** cures that cognitive load. It inspects the installed skills' frontmatter and recommends the smallest useful set for a task, so the human has one skill to ask when choosing among many.

## Harnesses

Claude Code and Antigravity spell user-only restriction as `disable-model-invocation: true` in frontmatter, and Codex spells it as `policy.allow_implicit_invocation: false` in `agents/openai.yaml`. Keep both unset so skills stay stackable across harnesses.

| Harness | Catalog cost |
| --- | --- |
| Claude Code | description truncated at 1536 characters |
| Codex | As of 0.166, about 2% of the model's context, or 8000 characters when the window is unknown. Over that, Codex cuts the longest descriptions to a shared length. When names alone exceed the budget, it removes descriptions and drops later entries. |
| Antigravity | Skills share a customization budget with workflows, subagents, and MCP tools, separate from the 20,000-token rules budget. |

## Done when

Before finishing, check that the frontmatter `name` matches its directory, `disable-model-invocation` is omitted, any `agents/openai.yaml` omits `allow_implicit_invocation: false`, the description reads as a clear trigger with clean boundaries against overlapping skills, every file it links to exists, and the prose has been through the unslop checklist.

For a [behavior change](SKILL.md#test-a-behavior-change), confirm that a before run showed the behavior and that the before and after runs cover each changed branch. For new callers or supported uses, trace a representative case through existing eligibility filters and completion instructions. Check behavior as well as packaging, and report any branches that remain untested.
