---
name: tdd
description: Feature work, test first. Use when adding or changing a feature, doing red-green-refactor, or writing regression tests. Use bug-fix for bugs and implement for specs or tickets.
---

# Test-Driven Development

TDD is the red → green loop. This skill is the reference that makes that loop produce tests worth keeping: what a good test is, where tests go, the anti-patterns, and the rules of the loop. Every section applies on every cycle: consult them before and during the loop, not after.

When exploring the codebase, if the project has a domain glossary (located per [GLOSSARY-FORMAT.md](../domain-modeling/GLOSSARY-FORMAT.md)), read it so test names and interface vocabulary match the project's domain language, and respect ADRs in the area you're touching.

For bug fixes, follow [BUG-FIX.md](BUG-FIX.md) for the focused regression workflow and its practical fallback. The test-quality references below apply to both features and fixes.

## What a good test is

Tests verify behavior through public interfaces, not implementation details. Code can change entirely; tests shouldn't. A good test reads like a specification: "user can checkout with valid cart" tells you exactly what capability exists, and it survives refactors because it doesn't care about internal structure.

Read [Test Behavior, Not Implementation](../principles/test-behavior-not-implementation.md) before writing or changing tests. See [tests.md](tests.md) for examples and [mocking.md](mocking.md) for mocking guidelines.

## Seams: where tests go

A **seam** is the public boundary you test at: the interface where you observe behavior without reaching inside. Tests live at seams, never against internals.

**Reuse agreed seams.** Use the testing boundaries already established in the spec or conversation. Otherwise name the existing public interface that reaches the behavior and state your choice. Give each proposed seam a one-line note on what it catches and what it misses. Confirm with the user only when unresolved requirements or a new boundary would change the design. Testing effort belongs on the critical paths and complex logic.

When the shape of that interface is itself in question (how deep the module is, where the seam belongs, what the interface should expose), read [Deep Modules](../principles/deep-modules.md) for the vocabulary. It is the shared source of the module, interface, depth, seam, adapter, leverage and locality terms, and it is a reference to consult, not a session to run.

## Anti-patterns

- **Implementation-coupled**: mocks internal collaborators, tests private methods, or verifies through a side channel (querying the database instead of using the interface). The tell: the test breaks when you refactor but behavior hasn't changed.
- **Tautological**: the assertion recomputes the expected value the way the code does (`expect(add(a, b)).toBe(a + b)`, a snapshot derived by hand the same way, a constant asserted equal to itself), so it passes by construction and can never disagree with the code. Expected values must come from an independent source of truth: a known-good literal, a worked example, the spec.
- **Mock drift**: a boundary mock returns, raises, or writes something the real dependency never would, so the test passes against behavior that doesn't exist. Take the mock's behavior from an independent source of truth too: a recorded response, the dependency's docs or types, a contract test.
- **Horizontal slicing**: writing all tests first, then all implementation. Bulk tests verify _imagined_ behavior: you test the _shape_ of things rather than user-facing behavior, the tests go insensitive to real changes, and you commit to test structure before understanding the implementation. Work in **vertical slices** instead: one test → one implementation → repeat, each test a **tracer bullet** that responds to what the last cycle taught you.

## Rules of the loop

- **Red before green.** Write the failing test first, then only enough code to pass it. Don't anticipate future tests or add speculative features.
- **One slice at a time.** One seam, one test, one minimal implementation per cycle.
- **Refactor after green.** When the passing code reveals a concrete simplification, keep behavior fixed and rerun the affected checks. Broader review belongs to [review-pr](../review-pr/SKILL.md).
