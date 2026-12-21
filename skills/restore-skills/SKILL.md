---
name: restore-skills
description: Skill-restore hook docs for Claude Code and Codex. Use only when asked how restore-skills restores skill text after compaction or resume.
---

# Restore user-invoked skills after compaction or resume

`scripts/hook.py` is a `SessionStart` hook for the `resume` and `compact` sources
in Claude Code and Codex. It reads the session transcript and finds each skill the
user invoked: a `/name` command in Claude Code, or a `$name` mention in Codex. For
each one whose text is no longer in context, it adds the skill's current
`SKILL.md` text and the invocation's arguments. In Codex, the arguments are the
user message that named the skill. When the file is gone, the hook uses the text
recorded at invocation. It skips skills the model loaded itself, because the
model can load those again.

## Claude Code

The hook skips invocations on branches abandoned by a rewind. When the first entry
after a rewind has a parent missing from the transcript, the hook cannot tell the
abandoned branch from lost entries. It can then restore that branch's skills.

After a compaction, Claude Code sometimes attaches its own copy of a skill, cut at
20,000 characters. It attaches that copy after the hook runs, so the skill arrives
twice. On a later resume, the hook skips a skill whose copy in context is
complete.

## Codex

Codex compaction keeps the user's messages but drops each skill's text. On
`compact`, the hook restores every skill the user invoked. On `resume`, it
restores the skills invoked before the last compaction, unless an earlier
restoration is still in context.

## Output size

The hook splits its output into parts. The comment on `PARTS` in
`scripts/hook.py` says why. When the skills do not fit in all parts together, the
hook leaves out the oldest skills until the rest fit and lists their files and
arguments. If the newest skill alone does not fit, the hook cuts it and points to
its file.
