---
name: sharpen
description: Sharpen a prompt. Use when the user asks to deepen or improve a task prompt without expanding its scope.
---

# Sharpen a prompt

Keep the task's scope. Before rewriting the prompt, answer four questions.

1. What would an expert in this field do here that the user hasn't asked for?
2. Which original sources or raw data would they start with?
3. Which specific methods and tools would they use?
4. What independent evidence would show the result is right?

Rewrite the prompt to ask for exactly that. For each choice an experiment can settle, ask the agent to [prototype](../prototype/SKILL.md) the options and recommend one based on what it observes. Leave product and preference choices that no experiment can settle to the user.

Return the rewritten prompt and stop without running the task.
