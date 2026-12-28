---
name: ship-pr
description: Shipping a PR. Use when asked to ship, merge, watch, or babysit a PR or stack, or to address its review comments or CI.
---

# Ship PRs

Follow [PR follow-through](pr-work.md) to take an existing PR or stack through review comments, CI, and the base branch to an authorized merge. [posting.md](posting.md) covers attribution and what review results go on the PR. `scripts/pr.py` reads PR state, earlier reviews, and published test results, and posts thread replies and test results.

- Wait with one PR watcher, never your own polling loop: `watch_pull_request` in T3 Code, `pr.py wait` elsewhere.
- Verify each bot finding against the code. Fix real bugs, dismiss the rest with a reason, and never hold a merge on CodeRabbit.
- Prove each fix directly. Keep a permanent test only when it clears the repository's testing bar. Stop and check with the user when fixes for review comments grow the PR meaningfully, unless review-pr step 6 decides.
- Fetch and check the base before calling a PR ready or merging, because the PR watcher does not report a PR that is behind its base.
- Merge only when the user or a calling workflow authorized it. Otherwise report that the PR is ready.

For a standalone shipping request, finish required post-merge verification and
follow [worktree-cleanup](../worktree-cleanup/SKILL.md) when all requested PRs
are merged. When another workflow owns further work, return the merge result to
that owner for closeout after its remaining steps.
