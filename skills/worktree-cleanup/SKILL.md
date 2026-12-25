---
name: worktree-cleanup
description: Worktree cleanup. Use for cleanup, resource audits, close this lane, or close out.
---

# Worktree cleanup

First, check the lane's conversation, notes, and linked PRs for unfinished work or unrecorded follow-ups. For explicitly abandoned work, check the recorded disposition of remaining requirements. If anything needs handling or recording before closeout, report it and stop before auditing resources or making changes. Stop on missing completion or abandonment evidence too.

"Close this lane" means the current T3 thread unless specified otherwise. Resource questions are read-only.

For authorized cleanup, process [queued retirements](RETIREMENTS.md) before the current lane's resources.

Run `python3 <worktree-cleanup>/scripts/worktree_audit.py` for a read-only inventory of worktrees, Git state, PRs, and queued retirements; it reports facts and hold reasons, never disposal permission. Inventory associated resources too, including leftovers outside deleted worktrees. Establish ownership from thread and launch records. Retain unknown targets and resources shared outside the cleanup scope. Retain active, pinned, or data-bearing targets whose disposal is undecided. Current-thread tools cannot establish other threads' inactivity.

For artifacts from orchestrate or multi-phase-plan, follow [program closeout](PROGRAM.md) before removing their stores or workspaces. A worker lane's cleanup does not authorize disposal of its shared program store.

Stop disposable resources before removing their worktrees:

- Processes: match PID, start time, and command. Account for supervisors and children.
- Previews: use the [cleanup record](../t3-preview/cleanup.md) or original launch evidence. HTML-only previews have no processes. Stop preview quick tunnels before their servers. Preserve T3's access tunnel and retained deliverables.
- Docker: verify the daemon and container ownership. Compose names can span worktrees. Inspect volume consumers, including stopped containers. Avoid global pruning.
- Test databases: derive the exact target from test setup. Stop clients before scoped teardown. Preserve shared servers and data.

Remove only merged or explicitly abandoned worktrees. Judge merged against the PR's base branch, not a literal `origin/main`. Check ignored and untracked files and post-squash commits. Review tracked files marked `assume-unchanged` or `skip-worktree`. Git status can hide their local edits. Retain detached commits through a branch. Keep main, locked, active, and open-PR worktrees. Preserve branch refs unless deletion was requested.

Recheck before `git worktree remove`. Force removal requires explicit disposal authorization for the affected files. Verify teardown before deleting recovery records.

Report removed, queued, and held targets separately, including owners, reasons, retired links, and failures.

After the lane's work and resource checks pass, durably queue any otherwise eligible current checkout for [post-exit retirement](RETIREMENTS.md). Then settle this T3 thread with `t3_thread_organize` without asking. Leave it active after an early stop, a failed action this lane took, a decision that needs the user's answer, or a hold on this lane's own work or resources, including worker checkouts it coordinates. Targets retained for other or unknown owners, including other owners' held retirements, do not keep it active: report them and settle. Settlement closes execution. Queued resources remain until a later pass verifies removal.

Expand to simulators or caches only when requested. Editor backups may contain otherwise unrecorded work.
