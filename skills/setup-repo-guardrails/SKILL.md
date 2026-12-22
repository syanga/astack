---
name: setup-repo-guardrails
description: Set up repository checks when bootstrapping a repo or enforcing TypeScript deep modules, Go package boundaries, URL-only comments, suppression approvals, or pre-push secret scanning.
---

# Set up repository checks

1. Inspect tracked source files, manifests, lockfiles, lint configs, Git hooks,
   and CI. Identify the command contributors run before a push. For a new repo,
   use its planned languages. Preserve existing checks and local changes.
2. Install the missing Tier 0 checks in scope. For a request about one check,
   limit changes to that check. For a bootstrap, follow every applicable guide.
   - [TypeScript](references/typescript.md) for entry points and strict type checks.
   - [Go](references/go.md) for package boundaries.
   - [Comment lint](references/comment-lint.md) for Python, TypeScript, JavaScript,
     and Go comments and inline suppressions.
   - [Gitleaks](references/gitleaks.md) for the Git pre-push hook.
3. Run each new check on clean code, introduce a temporary violation, and verify
   that the intended rule rejects it. Undo only your probe and rerun the check.
   Report each command and result, what CI runs, and any gaps. For an existing
   backlog, check new violations first and list the remaining migration work.
