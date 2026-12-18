---
name: council
description: Multi-model council review. Use when asked for scored feedback from a council of strong models until they agree. For standard reviews, use review-pr.
---

# Council

Before an audit, address outstanding PR comments, fix known issues, and run
relevant checks. Give council the updated implementation; do not defer known
fixes until reviews return. If the user wants to discard the implementation
and explore new ideas, skip fixes to code being replaced.

## Members

Bring in delegates to help with the user's request, usually for review or
feedback. If the user's instructions name council members, use those.
Otherwise use Claude Opus 5.5 and GPT-6.1 Sol at xhigh reasoning effort, and
Gemini 4 Neon at high reasoning effort.

In T3 Code, use `orchestrator_capabilities` to resolve the models, then
`delegate_task` to start one delegate per model in parallel. Elsewhere, follow
[provider execution](../arena/PROVIDERS.md) and pass each member's model and
effort to its CLI. If a member is unavailable, report it instead of
substituting.

## Review

Give each delegate the request and relevant context. For review or feedback,
keep their work read-only. Collect their responses and summarize the useful
findings, disagreements, and recommended next steps.

For a code review, ask each delegate for a score out of 10.
Count each full review pass as one round.
A fresh review after fixes starts a new round.

If the work ends in a pull request, put the results in the PR description.
Put this section before the model and harness line at the end:

```markdown
## Council review

Rounds: 2

| Delegate | Round 1 | Round 2 |
| --- | --- | --- |
| Claude Opus | 7/10 | 9/10 |
| GPT Sol | 8/10 | 10/10 |
| Gemini 4 Neon | 8/10 | 9/10 |
```

If a delegate gives no score, write `no score`. Do not invent one.
If the PR is open, edit the description. Do not post a comment for this.
If there is no PR, put the same results in the final reply only.

If you agree with their recommendations, make the changes and request a fresh
review after. Continue until every delegate is satisfied, or you decline each
remaining request as out of scope or mistaken. Report each declined request
with your reason.

Do not let repeated reviews result in scope creep. It is your job to fight to
keep scope limited.
