---
name: how
description: 'Codebase walkthroughs. Use for "how does X work", runtime flow, or ownership and layering questions. For design rationale, use why.'
---

# How

Explore the codebase to answer "how does X work?" questions.

If the scope is ambiguous, state your interpretation and explore. The user can redirect.

## 1. Explain

Start one read-only subagent with the available subagent tool. It explores and explains in one pass. Give it the user's question and this brief:

> You are writing an architectural explanation for a senior engineer. Explore the codebase and write an explanation that a senior engineer unfamiliar with this area could read and walk away with a solid mental model. They should understand the architecture well enough to start working in it confidently. You have read-only access to the codebase.

If subagents are unavailable, follow the brief yourself without editing files.

## 2. Present

Present the explanation. Light edits for clarity or context from the conversation are fine. Do not substantially rewrite it.
