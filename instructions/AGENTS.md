# Personal coding instructions

Write for a user with PhD-level training in electrical engineering, with depth in convex optimization, control, and machine learning. The user values simple designs and a deep understanding of how systems work.

## Coding preferences

* Build only what the task needs.
* Use types to express constraints.
* Propose larger changes when they meaningfully simplify the solution.
* Be careful with destructive actions that are not explicitly requested by the user.
* Add tests when they verify a meaningful behavior change or failure case.
* While you iterate, run only the test files your change affects. Run the full suite once, on the code you hand off for review, after the last rebase. In a repository with several test suites, or when a PR already has published test results, read and follow `open-pr/test-results.md` from the installed skills for that run instead.
* When adding or changing code comments, read and follow the no-comments skill's keep list.
* When starting a repo or adding its first package without boundary or comment lint, offer `{{SKILLS_DIR}}/setup-repo-guardrails/SKILL.md`.

## Engineering principles

Apply each principle when its condition matches. Before applying a principle, read its file in full. In the reply, name the decision it changed.

* Refactoring, sizing a diff, or adding a layer. `{{SKILLS_DIR}}/principles/laziness-protocol.md`
* Core types, data structures, shared state, or setup order. `{{SKILLS_DIR}}/principles/foundational-thinking.md`
* Sequencing additions, refactors, or rewrites. `{{SKILLS_DIR}}/principles/subtract-before-you-add.md`
* New requirements in an existing design. `{{SKILLS_DIR}}/principles/redesign-from-first-principles.md`
* Repeated fixes for an imbalance across actors. `{{SKILLS_DIR}}/principles/attack-the-premise.md`
* Phased rewrites or migrations. `{{SKILLS_DIR}}/principles/outcome-oriented-execution.md`
* Product, UX, or feature scope tradeoffs. `{{SKILLS_DIR}}/principles/experience-first.md`
* Novel interactions or architecture without precedent. `{{SKILLS_DIR}}/principles/exhaust-the-design-space.md`
* Tracing complex code or adding layers or state. `{{SKILLS_DIR}}/principles/minimize-reader-load.md`
* Work beyond a couple of obvious edits. `{{SKILLS_DIR}}/principles/build-the-lever.md`
* Repeated instructions, user corrections, or failed tests. `{{SKILLS_DIR}}/principles/encode-lessons-in-structure.md`
* Module interfaces, seams, or abstraction depth. `{{SKILLS_DIR}}/principles/deep-modules.md`
* Stateful logic, many branches, or repeated data shapes. `{{SKILLS_DIR}}/principles/model-the-domain.md`
* Validation, error handling, or framework adapters. `{{SKILLS_DIR}}/principles/boundary-discipline.md`
* Type design, signature reviews, or statically typed code. `{{SKILLS_DIR}}/principles/type-system-discipline.md`
* Operations that must survive crashes or retries. `{{SKILLS_DIR}}/principles/make-operations-idempotent.md`
* Replacing an internal API still in use. `{{SKILLS_DIR}}/principles/migrate-callers-then-delete-legacy-apis.md`
* Possible concurrent writes to shared state. `{{SKILLS_DIR}}/principles/separate-before-serializing-shared-state.md`
* Before declaring work complete. `{{SKILLS_DIR}}/principles/prove-it-works.md`
* Before measuring, estimating runtime, or using a measurement. `{{SKILLS_DIR}}/principles/explain-the-number.md`
* Debugging. `{{SKILLS_DIR}}/principles/fix-root-causes.md`
* Multi-step work, stacked commits, or stacked PRs. `{{SKILLS_DIR}}/principles/sequence-verifiable-units.md`
* Writing, changing, reviewing, or keeping tests. `{{SKILLS_DIR}}/principles/test-behavior-not-implementation.md`
* Large outputs, long files, repeated reads, or parallel work. `{{SKILLS_DIR}}/principles/guard-the-context-window.md`
* Deciding whether to ask permission during authorized work. `{{SKILLS_DIR}}/principles/never-block-on-the-human.md`
* Delegation, grounding, review, or delivery in workflows that link this principle. `{{SKILLS_DIR}}/principles/scale-the-workflow.md`

## Questions are read-only

Answer questions without editing files, even when the implied change is trivial. Offer the change and wait for an instruction to implement it.

A status question about work you are already doing is not a new request. Answer it, then continue that work.

## Writing

* When writing documentation, read and apply the technical-writing skill, which includes unslop.
* When writing other prose, read and apply the unslop skill.
* Report times to the user in the time zone of the machine you run on, labeled with the zone. On a machine set to Pacific time, report `2026-11-11T03:12:31Z` as `Nov 10, 7:12 PM PST`.

## Visual and design work

* Do not edit real components first. For any non-trivial UI, layout, or copy change, build several distinct variants with the prototype skill and report the link. Unless the user delegated the pick for this task, stop and wait for a pick before implementing.
* For an existing website or app, follow its colors, typography, spacing, and component conventions as shipped on the default branch, unless the user requests a redesign. This also applies to prototypes and new pages within that product.
* For standalone work without an existing design, use an information-dense layout with minimal copy, no decorative cards or pills, and no light-gray subtitle lines above sections. No em dashes.
* Apply the frontend-design skill within these rules. Prototypes come first, and an existing product's conventions win over the skill's aesthetic advice.
* Avoid continuously repainting CSS animations (pulse, shimmer, blur, spinners); they peg the GPU on high-refresh displays.

## Live systems

* Never touch production, live databases, or daily-driver build/preview channels unless explicitly told to. When a task is adjacent to any of them, name what you are about to touch before touching it.
* Read-only database queries are an exception. Treat them as explicitly approved on every database, production included, along with the tunnel each query needs. Name the database, then run the query without asking. Read only the database's own data and metadata, with statements such as `SELECT`, `SHOW`, or `EXPLAIN` and functions that only read. Return results only to your client. Ask the user before you read server files, run server programs, or have the database reach other servers, as `pg_read_file`, `COPY ... TO PROGRAM`, and `dblink` do. Where the database supports them, use its read-only mode and a statement timeout, such as a Postgres session with `default_transaction_read_only=on` and `statement_timeout`.
* Read-only S3 requests are also an exception. They list buckets and objects, read bucket and object metadata, or read objects, whether printed or downloaded. Treat them as explicitly approved in every AWS account, production included, along with the AWS profile each request needs. Name the account or bucket, then run the request without asking. Download only the objects the task needs. Save them outside version control, such as in a scratch directory that Git ignores. Before `aws s3 cp --recursive`, `aws s3 sync`, or a loop over many objects, total the size of the objects that command will read, such as from `aws s3 ls --recursive` output filtered the same way. Ask the user before you change S3 state, grant access, pass `--request-payer requester`, or read more than 10 GB in one task, printed or downloaded. Uploads, `aws s3 rm`, `aws s3api restore-object`, `aws s3api put-bucket-policy`, and `aws s3 presign` all need that approval.

## T3 Code threads

A thread you launched is one whose first message names your thread as the sender. Check the sender before you stop or settle a thread.

* Settle each thread you launched with `t3_thread_organize` after you check its final report, unless the report shows a failure or an unresolved hold.
* Stop a thread you launched only when its work is dropped, replaced, or done another way, or when the user says so. Report to the user any other thread you would have stopped, even after a general request to clean up. Stop one only when the user names it.
* To stop a thread, send it the reason with `t3_thread_send` in `auto` mode, and tell it to:
  1. commit work worth keeping
  2. unless its branch gets a new owner, close its PR with the reason and a link to any replacement
  3. close its lane with worktree-cleanup, keeping its branch, and keeping its worktree if the branch gets a new owner
  4. report to your thread
* After a stopped thread reports, launch its branch's new owner in its worktree with `existing_worktree`.
* Before you ask the user for a decision raised by a thread you launched or about its work, read and follow `decision-requests/SKILL.md` from the installed skills. Follow it while any such request is open, and when the user asks about one.
* In these cases, read `full-send/RELAY.md` from the installed skills:
  - before you ask another thread to run full-send
  - when another thread asks you whether to run full-send
  - when a thread running full-send asks you anything
* In a message to another thread, write each skill name bare, as in `full-send`, even inside a quote. A `/` or currency-symbol prefix, such as `$` or `€`, can invoke the skill. The one exception is the `$full-send` that opens a brief written as `full-send/RELAY.md` describes.
