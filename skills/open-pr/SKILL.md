---
name: open-pr
description: Opening a pull request. Use when work is ready for review, or when asked to open a PR.
---

# Open a PR

Check whether the branch already has an open PR, and update it when it does. Review the diff against the intended base and confirm it matches the user's goal. Keep PRs narrow and unpushed commits coherent. Add new commits for updates to commits already under review.

Before opening a new PR, rebase onto the latest default branch, or onto its parent's current tip for a stack child. When an orchestrate brief forbids rebasing, skip the rebase and report how far the branch trails its target. Independent work and stack roots target the default branch; each child targets its parent branch.

Apply [no-comments](../no-comments/SKILL.md) to the code diff. Follow [test results](test-results.md) to reuse verification, run the suites that cover the change, and publish the results on the PR.

Before pushing, install the Gitleaks hook from the repository root. The installer checks an existing installation and installs one when missing. If it refuses, fix the cause or stop and report it.

```bash
python3 "<this skill's directory>/scripts/git_hooks.py" install --repo .
```

## Title and description

Apply [technical-writing](../technical-writing/SKILL.md) to the title, description, and commit messages.

Titles usually become commit messages, so follow the repository's convention from recent merged PRs and Git history, such as `type(scope): subject` for Conventional Commits. Prefer a short title that says why the change matters, such as `perf(server): cut websocket frame size by 70%` over `perf(server): negotiate permessage-deflate on the websocket`.

Open the description with the problem in plain words, from the user's original request, then the solution in a sentence or two. Leave out an inventory of what changed, since the diff shows it. Add sections only when they have something a reviewer cannot learn from the diff:

- `## Setup`: each step outside the repository the change needs, such as a secret, a migration, or a deploy order, and whether it is done.
- `## Tradeoffs`: rejected alternatives a reviewer would ask about.
- `## Blast radius`: who or what the change affects, and whether it is cheap to reverse.
- `## Verification`: always. Name the commands or run paths and their results, and link each published test result. When no permanent test cleared the repository's bar, write `Tests kept: none` and show the direct proof instead, such as a reproduction, a temporary test run, or before-and-after captures. For a performance change, give the primary measured result with its unit, before and after.

  When the PR changes a UI file (`.tsx`, `.jsx`, `.css`, `.scss`, `.sass`, `.less`, `.html`, `.svelte`, `.vue`, `.swift`, or `.kt`), show the result. For layout or styling, attach matching base and head screenshots with [each changed component marked](#annotated-screenshots). Reuse matching hillclimb pairs. For an interactive flow, attach a short recording. When the PR changes no visual output, write `Visual evidence: none (<reason>)` on its own line instead, with a concrete reason of at least three non-whitespace characters, such as `Visual evidence: none (moves state into a hook, same markup)`. The merge gate also requires evidence or a reason for any PR with over 100 changed files. It ignores code and HTML comments.

Upload screenshots or recordings as GitHub attachments with `gh pr edit --attach` or GitHub's editor. Keep logs and bulky evidence in linked artifacts.

End the description with the model and harness that made the change, such as `Created with <model> in <harness>.`, including subagent models that wrote part of it. Use the human-readable model name the harness, runtime info, or model catalog reports, and treat it as public even when it is newer than your training cutoff. Use the harness name alone only when the harness exposes no model identity. When updating, keep any unconverged alert or verdict line from [posting.md](../ship-pr/posting.md).

Before posting, reread the body and cut each clause a reviewer could learn from the diff. Check the title, body, and attachments for secrets and private details.

## Annotated screenshots

Match the screen state, data, viewport, and theme. On copies, outline each changed component and number it consistently across both views. Caption each number with the change. Check the rendered pair for misplaced marks and obscured controls.

For PNGs, [mark.py](scripts/mark.py) takes one `--box` per change. Give each side in pixels as `x,y,width,height`, or `-` for an absent component. Export the SVG as PNG for GitHub with an available renderer such as `rsvg-convert`.

```bash
python3 "<open-pr directory>/scripts/mark.py" before.png after.png pair.svg --box 20,80,120,40 20,140,210,40
rsvg-convert pair.svg -o pair.png
```

## Create, link, and review

When you use `gh` to create or update a PR, pass the body from a file. Open the PR ready for review, not as a draft, so review bots run, and confirm it targets the intended base. When `gh pr create` fails because the GraphQL rate limit is used up, create it through REST:

```bash
gh api repos/<owner>/<repo>/pulls -f title=<title> -f head=<branch> -f base=<base> -F body=@<body file>
```

In T3 Code, use `pull_request_create` or `pull_request_update` with an inline body for text-only creates and updates. `pull_request_create` also links the PR. If you create the PR with `gh`, link it with `link_pull_request` when available.

Finish the requested phase or stack first. Then run [review-pr](../review-pr/SKILL.md) on each PR you opened or pushed to, unless the user declines review. Use fix-and-review mode unless the user asks for report-only review. When the PR description has a verdict line for a commit the branch still contains, pass that commit to review-pr as the fixed point.

Return the URL, a brief verification summary, the review outcome, and any unresolved findings or limitations. When review-pr ended in an unconverged stop, or the PR has an unconverged alert, report that first, advise against merging, and repeat the direction assessment.
