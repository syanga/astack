---
name: author-skill
description: Create, import, or modify skills in the astack repository. Use for changes to skill instructions, invocation, supporting resources, or callers.
---

# Author an astack skill

1. Identify the requested behavior and the smallest change that achieves it.
   Read the existing skill and its callers before adding another skill.
   Put shared skills in `skills/` and repository-local skills in `.agents/skills/`.
   For upstream material, follow [upstream imports](#upstream-imports).
2. Read [writing-for-agents](../../../skills/writing-for-agents/SKILL.md) and its
   skill-mechanics guidance.
3. For a behavior change, take the before runs that writing-for-agents'
   [Test a behavior change](../../../skills/writing-for-agents/SKILL.md#test-a-behavior-change)
   describes. Follow its agent selection rule. For Codex or Claude Code, use
   [run_case.py](scripts/run_case.py) with `--agent codex` or `--agent claude`.
   For another coding agent, save equivalent prompts and transcripts.
   Edit only after a run shows the behavior the request wants changed.
   If none does, or no eligible agent can run the cases, report the results
   and stop. To compare two skill versions, follow
   [the eval procedure](../../../skills/no-prose/EVAL.md).
4. Edit the source, reusing existing guidance through pointers. When moving
   guidance, update its callers and preserve the decisions it controls.
   Apply [technical-writing](../../../skills/technical-writing/SKILL.md) and
   [unslop](../../../skills/unslop/SKILL.md) to the diff. For a behavior change,
   take the after runs. Revise until the edit works as Test a behavior change
   defines. If no revision works, report the runs to the user and stop.
5. After writing or modifying the skill, run one independent Behavior review in
   a subagent. Give it the request, diff, repository rules, referenced files,
   and each case's prompts and transcripts, without suggested conclusions. It
   checks:

   - the request against the skill and its callers, tracing changed invocation,
     stopping conditions, invalidated acceptance results, and external writes
     through linked workflows.
   - that the runs are valid: each prompt follows Test a behavior change, the
     scoring matches the transcripts, and the runs loaded the final text.
   - that the before and after runs cover the changed branches.

   The reviewer may repeat cases with the same agent and edits no files. A finding is
   **demonstrated** when a run shows it, or, for a wrong fact, a broken link, or
   invalid frontmatter, when the file shows it. Fix demonstrated findings and
   rerun the cases each fix affects. Leave the text unchanged for a predicted
   behavior that no run shows, and list it as untested. review-pr's reviewer
   checks the writing against the standards. If subagents are unavailable, perform the review
   yourself and report that it was not independent.
6. For approved changes, follow [open-pr](../../../skills/open-pr/SKILL.md) to
   submit a PR unless the request is limited to a proposal or local edits.
   Explain the behavior change, the before and after run counts on the final
   text, and untested branches. Keep private transcript details out of the PR.
   Report publication blockers with the local diff. Merge only when authorized.
   If the PR merges into `main`, update the local `astack` installation using
   [astack-update](../../../skills/astack-update/SKILL.md#run-the-update)
   before closing out, unless the user asks to leave the local installation
   unchanged.

## Upstream imports

Start upstream imports from the original. Preserve clear wording, structure,
and examples. Make targeted changes for compatibility or a specific demonstrated
problem, and compare each change against the original for clarity and meaning.
For imported examples that claim to exclude invalid states, check a counterexample
under the stated compiler or runtime assumptions.

When adapting an upstream skill, record its repository, path, commit, and any
source-to-destination mappings in `upstream/manifest.json`. Keep its license in
the skill directory. Limit manifest notes to rationale the diff cannot explain.
To review upstream changes, clone the source and diff from the pinned commit.
