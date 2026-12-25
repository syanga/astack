---
name: revisit-thread
description: Revisit an old thread, branch, or PR to drop and clean it up or rebase and resume. Use when asked to revisit, revive, or drop stale work. For chat or PR recaps, use ketchup.
---

# Revisit a thread

Get the user back into flow on an old thread with minimal cognitive load, or clear the thread out if the work is no longer needed.

A request to revisit an old thread, branch, or PR authorizes closing this thread's own PRs and obsolete issues, posting the teammate handoff comment, rebasing and pushing with `--force-with-lease`, cleaning up task-started resources and eligible worktrees, and settling the thread on Drop. A catch-up request alone does not authorize writes; use [ketchup](../ketchup/SKILL.md) for a read-only recap. Never merge or close a teammate's PR.

For every GitHub comment this skill posts, prefix the body with `[<model name>] on behalf of <first name from git config user.name>` as [posting.md](../ship-pr/posting.md) describes, and apply [unslop](../unslop/SKILL.md). Check the full comment for secrets and private details before posting.

## 1. Check if the work is still needed

Fetch `origin`. Inspect live GitHub state and the target base branch, which is the PR's base branch or the default branch when no PR exists. When a PR exists, use `pr.py status`, `pr.py tests`, and `gh pr view --json body,headRepository,headRepositoryOwner` as [pr-work.md](../ship-pr/pr-work.md) and [test-results.md](../open-pr/test-results.md) describe. Check four questions:

- Was this thread's PR already merged or closed?
- Does the problem still exist on the base branch, rather than being fixed, removed, or replaced by newer architecture?
- Is another merged or further-along open PR already solving it?
- Is the work still significant enough to deserve the user's attention?

Choose **Drop** only when the evidence is clear. Choose **Continue** when the work is still needed or when dropping is a borderline call.

## 2A. Drop

1. **Close.** Close this thread's open PRs and obsolete issues that this thread opened, with a one-line reason. If you close a PR in favor of another open PR, leave the shared bug or feature issue open for that PR to close.
2. **Notify.** If you closed in favor of a teammate's open PR, comment on that PR. Link our closed PR, state that we closed ours in favor of theirs, and ask them to tell the user directly if theirs will not merge.
3. **Clean up and settle.** In T3 Code, call `unwatch_pull_request` on each watched PR that is now merged or closed. If any close or comment failed, report the blocker and leave the thread active. Otherwise, follow [worktree-cleanup](../worktree-cleanup/SKILL.md) to stop task-started resources, retire any eligible worktree, and settle the T3 thread when no cleanup hold keeps it active. For work dropped without a merge, this Drop decision and its reason serve as the abandonment evidence and disposition for the dropped scope. Reply with a brief receipt after cleanup finishes.

## 2B. Continue

1. **Modernize.**
   - Inspect base-branch changes since divergence for conceptual conflicts, such as changed APIs, changed invariants, or deleted or moved paths. A clean rebase does not prove the implementation still fits.
   - If the goal still holds, but the implementation no longer fits, stop before pushing. Note the smallest credible rewrite in the ELI5 summary.
   - Before rewriting a PR branch, verify that the PR's head repository matches the remote you will push to, fetch that remote's branch ref, and record its pre-rebase remote head SHA. If the PR comes from another repository or if the live PR head SHA, the fetched remote ref, and local `HEAD` do not all match, stop before rewriting history and summarize the mismatch in the ELI5 summary.
   - Otherwise, if the branch trails the fetched base branch, rebase onto the fetched base branch with `git rebase --no-update-refs`. If the active checkout has uncommitted user edits, rebase a PR branch from the verified remote ref in a detached disposable worktree with `git worktree add --detach` and leave the active checkout untouched. With no PR yet, rebase only a clean local branch and leave dirty edits untouched.
   - After rebasing, verify intent with `git range-diff` and run focused checks locally for the touched area. If rebase conflicts require a design decision, `git range-diff` shows unintended drift, or focused checks fail, stop before pushing. When you stop, abort any in-progress rebase with `git rebase --abort`, remove any disposable worktree, and report the issue in the ELI5 summary.
   - If a PR exists and checks pass, install the Gitleaks hook as [open-pr](../open-pr/SKILL.md) requires and push to the verified remote with `--force-with-lease=<branch>:<pre-rebase-remote-sha>`. From a detached disposable worktree, push `HEAD:refs/heads/<branch>` with that same `--force-with-lease` option, remove the worktree when done, and note in the ELI5 summary that the active checkout still points at the pre-rebase commit.
   - Keep checks local and do not post review verdict lines or test results during revisit-thread. When a force-push changes a PR head SHA, note in the ELI5 summary any prior review-pr verdict line, merge confirmation, or published test results that the new head invalidated and that need refreshing before merge.
2. **ELI5.** Leave the thread unsettled. Summarize in plain English so the user can scan it in 15 seconds, with no commit logs or diff play-by-play:
   - **What this is.** One sentence on the problem and why it still matters.
   - **Where it stands.** PR or issue link, what is built, rebase or rework status, and live CI and review state.
   - **What is left.** One to three bullets on actual blockers or remaining work.
   - **Next step.** One concrete action or single decision, recommendation first.
