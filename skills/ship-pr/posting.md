# Post on a PR

## Attribution

`pr.py` prefixes thread replies, stop reports, and test results with `[<model name>] on behalf of <first name from git config user.name>`. Pass `--model` the human-readable name of the model that wrote the text, as the harness, runtime info, or model catalog reports it, such as `Claude Opus 5.5`. Treat a model name the harness reports as public. Keep it even when it is newer than your training cutoff or unfamiliar. Use the harness name alone only when the harness exposes no model identity, and never substitute another model's name.

Run the helper from the PR's repository so repository-specific Git identity applies. An unset or invalid name stops posting.

Give every other GitHub comment you post for the user the same first line. Before posting, check the whole comment, including quotes and attachments, for secrets and private details. Lead with the conclusion, cite the code, check, or reproduction, and separate verified facts from judgment. After posting, confirm that GitHub returned the comment's URL. Resolve a thread only after its reply posted.

## Review results

review-pr reports its findings in the conversation. Its findings never become signed GitHub reviews. Publish test results under [Publish the result](../open-pr/test-results.md#publish-the-result).

When a fix-and-review run converges on a PR, add its verdict line to the PR description, above the model attribution. Add it only when the run's base is the PR's merge base with its target, or a commit that an earlier verdict line on this PR names, so the line covers every commit in the PR:

```markdown
Reviewed with review-pr at <head SHA>: <n> passes with <reviewer model name>. Verdict: approved.
```

Replace an earlier verdict line rather than adding a second one. When the reviewer was a native fallback, write `native fallback (<reason>)` after the model name.

## Unconverged alert

When a review-pr run ends in an unconverged stop on a PR, put this alert at the top of the PR description, followed by a blank line:

```markdown
> [!CAUTION]
> Not converged after <n> review-pr passes (<stop signal>). Do not merge. The open findings and the direction assessment are in the review report.
```

Post the run's report as a PR comment with `pr.py post-stop --pr <n> --report-file <file> --model <model name>`, and add `> Review: <comment url>` after the alert's text. When the helper refuses the report, correct what it names and post again. If posting still fails, omit that line. When a later run ends in an unconverged stop, replace the alert.

A later run covers the stopped run when its diff includes everything the stopped run reviewed. A run against the PR's target branch covers it. Keep the alert until a later review-pr run converges, covers the stopped run, and meets the coverage rule for a verdict line above. Then read the PR description with `gh pr view <n> --json body`, remove the alert from the top, and write or replace the verdict line above the model attribution as [Review results](#review-results) describes.
