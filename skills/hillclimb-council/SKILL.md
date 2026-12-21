---
name: hillclimb-council
description: Judged-quality hillclimbing. Use for iterative improvement of a non-measurable quality, such as UI or writing, scored by a model council.
---

# Hillclimb council

Follow [hillclimb](../hillclimb/SKILL.md) with a blind council vote as its metric. The sections below replace the hillclimb steps they name. Use `python3 "<this skill's directory>/scripts/ballot.py"` for ballots, quote checks, keep and trim decisions, baseline-scale re-anchoring, and score tables.

Run-state ownership replaces hillclimb's `init`, `--next-iteration`, and `finish` calls. Unless an outer workflow (such as [full-send](../full-send/SKILL.md)) already initialized `<store>/run-state.json`, call `../long-run-guard/scripts/run_state.py init --store "<store>" --mode hillclimb-council --predicate "<target>" --budget <N>` (defaults: target `9.0`, budget `10`) and call `finish` at stop. Mark every started judge and implementer `--unit <id>=running`, immediately mark every finished or canceled worker (including canceled confirm judges) `--unit <id>=done` or `abandoned`, call `update --next-iteration` once per completed round, and set `--status waiting_gate` or `paused` when waiting on the user.

## Set up the vote

Replaces hillclimb steps 1 and 2.

1. **Brief and approval.** State what judges assess, list fixed constraints only from the user, project instructions, and test setup (not to count as flaws), define major flaws (hurting understanding, next action, or trust) vs minor flaws, and anchor scores `4`, `6`, `8`, `9`, and `10`. Ask the user via the question tool to approve the brief and any visual screen list (or record delegated picks), then freeze them with any user references.
2. **Inputs and checks.** For text, judges read files. For visual work, build a deterministic capture script (such as via [t3-preview](../t3-preview/SKILL.md)) with frozen clock, frozen animations, and seeded data. Verify concurrent captures match byte for byte, add a screen filter for checking fixes (full capture for votes and checks), save visible screen text outside the ballot without hidden text, and add a scripted layout check across all pages and widths.
3. **Baseline vote.** Vote on `start` and references alone, then run `ballot.py check-quotes`. Save baseline start anchors to `<store>/anchors.json`. Check absent quotes manually, fixing saved text if present or adjusting the quote prompt if all flaws from a member fail. If a judge times out or its projected round time (two more subdirectories) exceeds 15 minutes, shrink the input format instead of retrying. Fix broken commands keeping model and effort. Allow at most two baseline reruns (only the last counts), asking the user if still failing or if content must change. Freeze input format, judge commands, and capture script, then seed round 1 from verified flaws.

## Vote each round

Replaces hillclimb steps 4 and 5, plus the measurement and noise rules in steps 6 and 8 (a bundle of up to 3 flaws is hillclimb's one change).

1. **Prepare versions.** Fix broken inputs and visible regressions first. For visual work, capture `new`, `best`, and `start` together against the same backend and seed, or copy an earlier full capture when source files, frozen script, seed, backend commit, and browser version match (re-capturing all together if an untouched screen differs).
2. **Create blind ballots.** Run `ballot.py create-ballot --map <outside-map.json> --version new=<path> --version best=<path> [--version start=<path>] [--version ref=<path>] [--confirm]`. Pass `--confirm` on normal, trim, and moved-base recheck votes, never on confirm or simplification votes. It creates randomized directories outside Git, neutralizes single-file names while preserving extensions, deduplicates identical versions, and writes the external label map before judges start.
3. **Run fresh blind CLI judges.** Even in T3 Code, invoke each [council member](../council/SKILL.md#members) through its read-only CLI in [provider execution](../arena/PROVIDERS.md) inside the ballot directory (`--skip-git-repo-check` for Codex). Start primary and confirm judges together. Give only the brief (no repo paths, target, history, round, or labels) and request a 1-decimal score out of 10 plus up to 8 ranked flaws (major first) per subdirectory, each naming its file, quoting one unbroken text span at or near the flaw, and giving the fix. Allow 30 minutes (10 minutes max silence for streaming CLIs) and retry up to twice at 60 minutes on failure, timeout, missing scores, or cross-version quoting. Verify quotes with `ballot.py check-quotes --flaws <flaws.json> --map <map.json> [--text new=<saved-text> --text best=<saved-text> ...] [--limit-file] [--visual]` (pass `--text` for visual work so screenshot-only directories are checked against saved screen text). Discard a member for that vote if its final attempt still quotes another version.
4. **Evaluate, trim, or revert.** Run `ballot.py evaluate --scores <scores.json> --members <m1,m2> --map <map.json> --baseline <anchors.json> --anchors-out <anchors.json> --parts <n> [--confirm-scores <confirm.json>] [--kind normal|trim|simplification|recheck]`. Keep when every gain is at least `0.5`, or when a smaller favoring vote is confirmed by the confirm ballot (cancel unused confirm judges immediately and mark them `abandoned`). Simplifications reject on a drop over `0.3`. When `trim_eligible` is true, run `ballot.py trim-plan --flaws <flaws.json> --map <map.json> --best <best-text> --new <new-text> --part p1=<p1-text> --part p2=<p2-text> ... [--other-version start=<start-text> ...]` (passing `--other-version` for any other text-bearing ballot version; for visual work, capture all part states together, retrying once on capture failure or `final_part_mismatch`, and revert if either repeats or any part fails to build). If `trim-plan` returns `remove_part`, rebuild without that part without editing its content, confirm it differs from `best` and passes checks with no regression, and run a `--kind trim` vote. Otherwise revert.
5. **Queue and bundle.** Rebuild the queue from `best`'s verified flaws, bundle up to 3 flaws (unattempted first, then below-target member flaws once any member hits target, then major, then multi-judge), and build independent fixes as separate parts in separate worktrees from `best`, applying in order. After a rejected round, pivot to other flaws or a restructure. After an inconclusive round, keep nothing, mark only a trimmed part's flaws attempted, skip the pivot, and count the round against budget.

## Stop

Replaces hillclimb step 7. Stop at the first match:

- **Member missing twice.** Same member lacks a score in two consecutive votes (counting confirm and trim votes), even before minimum rounds.
- **Empty flaw queue.** Verified queue is empty after baseline or keep (even before minimum rounds). Rerun outside budget, stopping if conclusive and empty or asking the user if inconclusive.
- **Target reached (after minimum rounds).** Every member's baseline-scale score reaches target and every member scores `best` above every reference. Rerun outside budget (while building the next bundle in separate worktrees) and stop if confirmed. Beats budget on the same round.
- **Budget spent (after minimum rounds).** Ask whether to extend the budget before closing.

At stop, the last conclusive vote replaces hillclimb step 8's frozen measurement (rerun checks only). On a moved base, run a fresh recheck vote of rebased `best` (`new`) vs new base (`best`), plus `start` and references, with `ballot.py evaluate --kind recheck` as step 8's noise test (no keep, revert, or trim), asking the user if inconclusive. Later rounds adopt the new base as `start`, setting each member's baseline anchor to `new_base_anchors` from the recheck's first vote.

## Report

Add to [council's PR section](../council/SKILL.md#review): the brief, the table from `ballot.py format-table --input <history.json>`, judge failures (including unused confirm votes), and before and after screenshots for visual work. In hillclimb's reply, report recheck and baseline-scale scores (marking identical versions `same as <version>`) plus any dropped changes.
