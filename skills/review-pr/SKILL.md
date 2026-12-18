---
name: review-pr
description: Review changes for standards, requirements, and correctness. Use for review requests and implementation handoffs. Use harden-pr to harden a PR or council for scored feedback.
---

Three-axis review of the requested changes against a fixed point:

- **Standards**: does the code conform to this repo's documented coding standards, and does a visual change match the shipped design?
- **Spec**: does the code faithfully implement the originating issue / spec?
- **Correctness**: does the code hold up under edge cases, failure paths, and hostile input?

The axes run as **separate reviewers** so they don't pollute each other's context, then this skill aggregates their findings. Start every sub-agent with a fresh context window.

Use **report-only** for standalone review requests. Use **fix-and-review** when the user or a calling workflow requests repairs, or an implementation workflow hands off its authorized work. Explicit read-only requests take precedence.

## Process

### 1. Pin the fixed point

Whatever the user said is the fixed point (a commit SHA, branch name, tag, `main`, `HEAD~5`, etc.). If they didn't specify one, use the PR's target branch when available; otherwise ask for it.

Resolve the comparison base to a commit SHA once. For a PR, work from its head commit and record the SHA before dispatch.

Reuse existing verification and pass it to the applicable reviewers.

Review the requested changes against the fixed point. Give every reviewer the same diff and relevant commit history.

Before going further, confirm the fixed point resolves (`git rev-parse <fixed-point>`) and the diff is non-empty. A bad ref or empty diff should fail here, before dispatching reviewers.

Save the reviewed source and diff in a temporary review directory, with the base SHA, the candidate identity (commit SHA, or HEAD plus the working-tree diff), and the capture command, for the Correctness reviewer. Refresh the snapshot before each Correctness review.

[Implement](../implement/SKILL.md) step 5 defines a visual change. For a visual change, save that step's head and shipped-page screenshots in the review directory. Take them yourself when they are missing. Retake them after a repair that changes how the page renders.

### 2. Identify the spec source

Look for the originating spec, in this order:

1. A path the user passed as an argument, or the user's current requirements.
2. Issue references in the commit messages (`#123`, `Closes #45`, GitLab `!67`, etc.), fetched through the issue tracker.
3. A spec file under `docs/`, `specs/`, or `.scratch/` matching the branch name or feature.
4. If nothing is found, ask the user where the spec is. If they say there isn't one, the **Spec** sub-agent will skip and report "no spec available".

### 3. Identify the standards sources

Search the repo for every file that documents how code should be written. When `CODING_STANDARDS.md` or `CONTRIBUTING.md` exists, it must be on the list.

For TypeScript changes, include [TypeScript guidance](../typescript-best-practices/SKILL.md) in the Standards review. For every standard, separate demonstrated defects from optional style advice. A prose finding that changes neither meaning nor behavior, such as sentence length or word choice, is optional advice. Advice does not authorize a refactor.

On top of whatever the repo documents, the Standards axis always carries the **smell baseline** below: a fixed set of Fowler code smells (_Refactoring_, ch.3) that applies even when a repo documents nothing. Two rules bind it:

- **The repo overrides.** A documented repo standard always wins; where it endorses something the baseline would flag, suppress the smell.
- **Always a judgement call.** Each smell is a labelled heuristic ("possible Feature Envy"), never a hard violation. Like any standard here, skip anything tooling already enforces.

Each smell reads *what it is* → *how to fix*; match it against the diff:

- **Mysterious Name**: a function, variable, or type whose name doesn't reveal what it does or holds. → rename it; if no honest name comes, the design's murky.
- **Duplicated Code**: the same logic shape appears in more than one hunk or file in the change. → extract the shared shape, call it from both.
- **Feature Envy**: a method that reaches into another object's data more than its own. → move the method onto the data it envies.
- **Data Clumps**: the same few fields or params keep travelling together (a type wanting to be born). → bundle them into one type, pass that.
- **Primitive Obsession**: a primitive or string standing in for a domain concept that deserves its own type. → give the concept its own small type.
- **Repeated Switches**: the same `switch`/`if`-cascade on the same type recurs across the change. → replace with polymorphism, or one map both sites share.
- **Shotgun Surgery**: one logical change forces scattered edits across many files in the diff. → gather what changes together into one module.
- **Divergent Change**: one file or module is edited for several unrelated reasons. → split so each module changes for one reason.
- **Speculative Generality**: abstraction, parameters, or hooks added for needs the spec doesn't have. → delete it; inline back until a real need shows.
- **Message Chains**: long `a.b().c().d()` navigation the caller shouldn't depend on. → hide the walk behind one method on the first object.
- **Middle Man**: a class or function that mostly just delegates onward. → cut it, call the real target direct.
- **Refused Bequest**: a subclass or implementer that ignores or overrides most of what it inherits. → drop the inheritance, use composition.

### 4. Dispatch the reviewers

In report-only mode, run the applicable reviewers in parallel when capacity permits. In fix-and-review mode, run Standards and Spec in parallel and hold Correctness until they converge in step 5. When capacity prevents concurrent dispatch, run them sequentially in separate contexts against the same pinned diff.

Every reviewer reports findings without changing code.

Reviewers review the diff. Keep the PR description out of every reviewer's prompt, even when the requirements say what it must contain.

**Standards sub-agent prompt** should include:

- The shared diff and relevant commit history.
- The list of standards-source files you found in step 3, **plus the smell baseline from step 3** pasted in full (the sub-agent has no other access to it).
- For tests relevant to the change, include [test-behavior-not-implementation.md](../principles/test-behavior-not-implementation.md) in full and instruct the reviewer to apply it.
- The brief: "Report, per file/hunk where relevant, (a) every place the diff violates a documented standard: cite the standard (file + the rule); and (b) any baseline smell you spot: name it and quote the hunk. Distinguish hard violations from judgement calls: documented-standard breaches can be hard, but baseline smells and prose findings that change neither meaning nor behavior are always judgement calls, and a documented repo standard overrides the baseline. Skip anything tooling enforces. Under 400 words."
- For a visual change, the screenshot paths from step 1 and the recorded prototype picks, with: "Compare the head screenshots with the shipped-page screenshots. Report each departure in color, typography, spacing, or components. Report each element the shipped page lacks that no recorded pick covers. Report each rendering defect, such as overflow, unreadable text, or a missing placeholder. Cite the screenshot."

**Spec sub-agent prompt** should include:

- The shared diff and relevant commit history.
- The path or fetched contents of the spec.
- The brief: "Report: (a) requirements the spec asked for that are missing or partial; (b) behaviour in the diff that wasn't asked for (scope creep); (c) requirements that look implemented but where the implementation looks wrong. Quote the spec line for each finding. Under 400 words."

If the spec is missing, skip the Spec sub-agent and note this in the final report.

**Correctness reviewer prompt** should include:

- The shared diff and relevant commit history.
- The requirements or spec from step 2, when available.
- The [shared adversarial brief](../harden-pr/sections/adversarial.md#shared-adversarial-brief), [the evidence requirements](../harden-pr/SKILL.md#verify-findings), and [the testing finding standard](../harden-pr/specialists/testing.md#finding-standard), pasted in full.

Run it on an available outside provider different from the current host (Claude, Codex, or Antigravity), as [provider execution](../arena/PROVIDERS.md) describes. In T3 Code, start it with `delegate_task` on that provider. Elsewhere, run `codex exec --help`, `claude --help`, or `agy --help` as the help check. Save the prompt to a file. On a host with shell sandboxing, request approval to run the CLI outside the sandbox. Run the matching provider command below from the reviewed repository with a nine-minute timeout.

```bash
codex exec --sandbox read-only --ephemeral \
  --output-last-message '<response-file>' - \
  < '<prompt-file>' > '<stdout-file>' 2> '<stderr-file>'
```

```bash
claude --print --safe-mode \
  --tools 'Read,Glob,Grep' --strict-mcp-config \
  --no-session-persistence --output-format json \
  < '<prompt-file>' > '<response-file>' 2> '<stderr-file>'
```

```bash
agy --input-format text --output-format stream-json \
  --disable-slash-commands \
  --settings '{"agentMode":"","permissions":{"deny":["write_file(*)","command(*)","mcp(*)","read_url(*)","execute_url(*)","download_url(*)"]}}' \
  < '<prompt-file>' > '<response-file>' 2> '<stderr-file>'
```

Follow [outside-review.md](../harden-pr/outside-review.md) for the rest of execution, and for sizing, clarification, and results. The review completes when it meets the outside adversarial criterion in [the completion criteria](../harden-pr/sections/adversarial.md#completion-criteria). Correctness uses only this brief and the outside adversarial criterion, at any diff size. Route requests for structured or full review to [harden-pr](../harden-pr/SKILL.md).

Outside coverage is unavailable only in these cases:

- The user disabled the outside provider.
- The host's identity is unclear, or its inherited host markers conflict.
- The help check fails: the CLI is missing or its help exits nonzero.
- `delegate_task` fails.
- The provider command fails: approval is denied or cannot be requested, or the command errors or times out when run unsandboxed or with approval.
- The review stays incomplete under [results and limits](../harden-pr/outside-review.md#results-and-limits).

A directory listing can be cut off, so open a linked file by its path before treating it as missing. A file that seems to be missing never makes outside coverage unavailable. When outside coverage is unavailable, run the same prompt in a fresh native sub-agent labelled `native fallback`. Report the outside coverage as missing, with the case that applied and any error you saw.

### 5. Aggregate

In fix-and-review mode, collect the applicable reports. Have the parent fix verified in-scope problems and rerun the caller's affected acceptance checks. Refresh the diff against the same base, including uncommitted repairs, and repeat the applicable Standards and Spec reviews.

Judgement calls and optional advice never block convergence or Correctness. Change only what a verified problem needs. Leave judgement calls and optional advice unapplied unless the user asked for that change, and list them in the report. Give each later Standards and Spec reviewer, including the first pass of a new run, the findings already declined and why. Reopen a declined finding only on new evidence. When a repair would reverse an earlier repair, settle the item with a run or a user decision instead of another pass.

The PR description is outside the review. A finding about it is never a verified problem: it never blocks convergence and starts no pass. When one shows that the description states a false result or a wrong setup step, correct the description. Leave other description findings unapplied and list them in the report.

Run Correctness once, on the first candidate where the applicable Standards and Spec reviews report no unresolved verified problems and required checks pass. For every later repair, from any axis, have a fresh native sub-agent verify it using the [focused brief](../harden-pr/sections/adversarial.md#re-review-after-fixes), and rerun Standards and Spec for what it touched. Rerun Correctness only when a repair substantially changes the design, on the outside provider when available and otherwise as the native fallback.

Converge when the final changes have no unresolved verified problems, required checks pass, and applicable reviews are complete. A native fallback completes the Correctness review for convergence. Optional suggestions do not block completion. If progress stalls or a decision is needed, report the remaining blockers.

Each review-pr invocation is one run. All reviews of one candidate, from every axis, make one pass. A fix-and-review run's pass limit is five passes, or the number of passes the user names. When the last allowed pass does not converge, the run stops at its pass limit without more repairs. A required check that fails on the head pushed after that pass also leaves that pass unconverged. A request to loop or review until clean asks for fix-and-review and starts one run with this pass limit.

In fix-and-review mode with existing PRs, [finalize the PRs](../harden-pr/pr-work.md#finalize-reviewed-prs), including committing and pushing verified repairs. A fix made while finalizing, such as a CI fix, is a later repair. Handle it as step 5 handles every later repair, before step 6. Without a PR, return the reviewed changes to the caller's delivery workflow.

Verify Correctness findings against the evidence requirements before presenting or posting them. Present each report under its axis heading (`## Standards`, `## Spec`, `## Correctness`), verbatim or lightly cleaned. Under `## Correctness`, name the reviewer (outside provider, `native fallback` with the case that applied and any error, or not run with the reason), each finding's disposition, and any repair-verification result. When Correctness never ran before the pass limit, the reason is the condition no candidate met: Standards, Spec, or required checks. Do **not** merge or rerank findings, because the axes are deliberately separate (see _Why three axes_).

End the axis reports with a one-line summary: remaining findings per axis, and the worst issue _within each axis_ (if any). Don't pick a single winner across axes: that's the reranking the separation exists to prevent. When the run stopped at its pass limit, begin that line with `Not converged after <n> review-pr passes. Do not merge.` For a visual change without screenshots, add `Visual: not reviewed` and the reason.

After a run stops at its pass limit, reassess the change's direction. Check each of these conditions:

- the remaining findings, from any axis, share a cause
- repairs reopened earlier findings
- the direction misses a requirement

Report the assessment under `## Direction`, after the axis reports. Recommend either keeping the direction and listing the repairs it still needs, or a new direction that you name. End the section by asking the user how to proceed. In the session where the run stopped, start a new run or change direction only as the user directs. A new run has its own pass limit.

### 6. Post the signed review record

Run this step at the end of every invocation that reached substantive review, including an early stop. If the reviewed changes are not on an existing PR, or the user limited publication, skip posting. Say in the conversation that no record was posted, and why. Otherwise, read [posting.md](../harden-pr/posting.md) and post a record on each reviewed PR with `pr.py review`. Report each `url` that `pr.py review` returns, with any limitation posting.md names. If posting.md's failure handling ends without a `url` for a PR, report why for that PR. When the run stopped at its pass limit, also edit every PR that this step did not skip. Put posting.md's pass-limit alert at the top of its description. The step is done when every reviewed PR has a reported `url` or reason. After a pass-limit stop, every PR that this step did not skip must also have the alert.

## Why three axes

A change can pass one axis and fail another:

- Code that follows every standard but implements the wrong thing → **Standards pass, Spec fail.**
- Code that does exactly what the issue asked but breaks the project's conventions → **Spec pass, Standards fail.**
- Code that follows the standards and implements the spec but crashes on empty input or swallows a failed write → **Standards and Spec pass, Correctness fail.**

Reporting them separately stops one axis from masking another.
