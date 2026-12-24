# Encode lessons in structure

Apply on repeated mistakes, multi-pass review churn, repeated instructions, user corrections, or failed tests.

Ask what let the mistake happen. Check whether an existing safeguard already catches it. If the safeguard failed or never ran, fix that gap first.

One demonstrated failure can justify a cheap, reliable check. Investigate a design flaw even on its first occurrence. Before proposing a redesign, trace how the design permits the failure and which callers would change. Give priority to repeated failures, especially when an explicit instruction failed. Drop isolated incidents with no lasting cause.

Choose the first option that addresses the cause at a cost the evidence justifies.

1. Remove the wrong path. Give state one owner, derive synchronized lists from one source, or provide one canonical helper.
2. Use types to make invalid states impossible to express.
3. Reject misuse with a lint or CI check. Name the replacement in the error.
4. Validate external input at the boundary.
5. Test the [observable behavior](test-behavior-not-implementation.md) that escaped the existing checks.
6. Give the agent the missing tool, access to evidence, or an automatic verification step.
7. When the decision needs judgment, improve the relevant guidance. Show the failure with an example.

Once you verify enforcement, remove the instruction it replaces within the approved scope. Keep any judgment the mechanism cannot enforce. Use [correct](../correct/SKILL.md) to harden the repository against recurring mistakes. Fix a cheap safeguard inside the current task when it stays in scope. When repeated mistakes or multi-pass review churn point to broader lint, type, or architectural work during an unrelated feature or fix, keep the current PR narrow and propose running [correct](../correct/SKILL.md) in the reply or PR follow-ups, naming the mistake class and candidate structural fix. Otherwise apply the fix within your authority or propose a concrete next step.
