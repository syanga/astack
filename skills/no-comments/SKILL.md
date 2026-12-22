---
name: no-comments
description: Code comments judged against a keep list. Use when adding or changing code comments, or when asked to remove comments.
---

# Delete the comments

During other work, check only the comment text you write against the [keep list](#keep-list). Leave every existing comment the request does not name as it is, even one this skill would delete or your new comment makes redundant. Mention such a comment in your reply instead. When the user asks to remove comments, or a workflow tells you to apply this skill, run the whole procedure below.

Delete every comment in scope that is not on the keep list. Flag the code that needed a comment to be understood, then fix what the flags name. A flag is one line in the report naming a symbol that needed a comment. Every flag names code inside the scope and tells the truth.

## Scope

Use the files or diff the caller names. With no caller scope, use the current diff against the base branch, `main` by default, including the working tree.

## Keep list

Keep only these comments.

- A legal or license header, such as an SPDX identifier, copyright notice, or MIT license.
- An external `http://` or `https://` link to an issue, RFC, spec, vendor document, or upstream tracker that explains a constraint the code cannot express.
- A public API doc comment required by the documentation contract of an SDK or library this repo publishes to external users.
- A tool directive, such as a first-line shebang, `// prettier-ignore`, `//go:build`, `// +build`, `//go:embed`, `//go:generate`, or a Python encoding declaration such as `# coding: utf-8`.

Check the rule table in `AGENTS.md` or, if absent, `CLAUDE.md` for every type, lint, or coverage suppression. This includes `# type: ignore`, `# noqa`, `//nolint`, `eslint-disable`, `@ts-ignore`, `@ts-nocheck`, and `@ts-expect-error`. Keep a suppression only if the row names that file and rule, an approver, and an expiry date that has not passed. A URL never grants approval. Delete unchecked suppressions and flag the symbol.

When unsure, delete the comment. To enforce URL-only comments and suppression approvals in CI, use [setup-repo-guardrails](../setup-repo-guardrails/SKILL.md).

## Delete these

Delete the whole comment rather than shortening it.

- Narration, banners, commented-out code, and workaround justifications without a qualifying URL. In a test or verify script the assertion message documents the step.
- A claim comment, such as `IMPORTANT`, `too risky`, or `fine for now`, and any long justification. A claim is not proof. Read the nearby code, run `git log -L <start>,<end>:<file>` on the lines, and read the PR that introduced the comment. The history decides whether the claim is still true on a live path. A claim that is still true and matches a keep-list entry stays. Anything else goes.
- A constraint comment, such as `do not remove`, `do not change wording`, or `talk to X before changing`. First apply the keep-list test above. When the constraint concerns something we can change, offer the cheapest in-scope type, runtime check, test, or lint, local or CI, that encodes it, and wait for the user's approval. Unattended, treat it as not approved. If approved, encode the constraint, then delete the comment. Otherwise delete the comment, report the constraint open, and sketch the encoding.

## Fix what the flags name

Delete the dead path, drop the unused parameter, or call the real API. When two or more flags need the same fix, sketch the new structure once, over the flagged code and its surroundings, before writing code. Make the smallest root-cause fix in scope and remove every named workaround. [`fix-root-causes.md`](../principles/fix-root-causes.md) and [`redesign-from-first-principles.md`](../principles/redesign-from-first-principles.md) guide the intent. Both stay inside the scope. Neither allows fixes in other files. An out-of-scope root cause gets the smallest in-scope fix and a note.

## Report

Report these:

- the files touched
- the number of comments deleted
- each comment kept, with its keep-list entry
- each flag, in one line
- each fix made, and each flag left open with its note
- the sketch, if there was one
- the encodings offered and made
- the constraints left open
- other open work

Done when every comment in scope is deleted or matched to a keep-list entry, every flag is fixed or reported open, and the report carries each item above.
