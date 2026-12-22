---
name: council
description: Multi-model council review. Use when asked for scored feedback from a council of strong models until they agree. For standard reviews, use review-pr.
---

# Council

Council is Tier 3 of the [review tiers](../review-pr/SKILL.md#review-tiers).
Use it when the user asks several models to score code, design, architecture,
UI, or prose. For a standard review, use [review-pr](../review-pr/SKILL.md).
For Tier 2 evidence on high-risk changes, use [interrogate](../interrogate/SKILL.md)
to reproduce failures or [blast-radius](../blast-radius/SKILL.md) to test downstream safety.

Before an audit, address outstanding PR comments, fix known issues, and run
relevant checks, so council reviews the updated implementation. Skip fixes to
code the user wants to discard and replace.

To improve a judged quality, such as UI or writing, over many scored rounds, use
[hillclimb](../hillclimb/SKILL.md) instead. Its council mode votes with the
members below.

## Members

Bring in delegates to help with the user's request, usually for review or
feedback. If the user's instructions name council members, use those.
Otherwise use the newest flagship model from each of Claude, Codex, and
Gemini: as of this writing, Claude Opus 5.5 and GPT-6.3 Astra at xhigh
reasoning effort, and Gemini 4 Neon at high reasoning effort.

In T3 Code, use `orchestrator_capabilities` to resolve the models, then
`delegate_task` to start one delegate per model in parallel. Elsewhere, follow
[provider execution](../arena/PROVIDERS.md) and pass each member's model and
effort to its CLI. If a member is unavailable, report it instead of
substituting.

## Review

Give each delegate the request and relevant context. For review or feedback,
keep their work read-only. For a code review or `council N`, ask each delegate
for a score out of 10. Tell them to flag low-value or redundant new tests in
the diff, and not to deduct points for a missing permanent test on a narrow
fix, UI polish, or an exotic edge when the author provides verification proof.

When a result arrives, check its findings against the code at once and decide
what to fix while the other delegates run. Edit files only after every delegate
finishes the round. If the user's instructions mark a delegate as non-blocking,
start it on its own checkout, such as `isolation: "worktree"` in T3 Code, and
leave it out of the round: do not wait for it, treat a late result as feedback,
and do not record its score. Summarize the useful findings, disagreements, and
recommended next steps.

Count each full review pass as one round. If you agree with a recommendation,
make the change, then start a fresh round. Continue until every delegate
reaches `N/10` (when `N` was given) or is satisfied, or you decline each
remaining request as out of scope or mistaken. Report each declined request
with your reason.

Keep scope limited. Once real bugs are fixed, add no tests or helpers just to
satisfy optional nits or raise a score. Before the first round, record
`git diff --shortstat <base>` and the untracked files in `git status --short`.
After each round's fixes, rerun checks and both commands. If review changes
grew the diff meaningfully, stop and check with the user before doing more.

If the work ends in a pull request, put the results in the PR description,
before the model and harness line at the end. If the PR is open, edit the
description instead of posting a comment. If there is no PR, put the results in
the final reply only.

```markdown
## Council review

Rounds: 2

| Delegate | Round 1 | Round 2 |
| --- | --- | --- |
| Claude Opus | 7/10 | 9/10 |
| GPT Astra | 8/10 | 10/10 |
| Gemini 4 Neon | 8/10 | 9/10 |
```

If a delegate gives no score, write `no score`. Do not invent one.
