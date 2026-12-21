# Test behavior, not implementation

Apply when you write, change, or keep a test.

A test is a claim about what the code's users (a caller, an end user, or another service) can observe through the interface they use. That covers return values, errors, state they can read back, and effects on outside systems, such as a request sent, a row written, or a message emitted. Private helpers, internal call order, intermediate data, and which collaborator did the work are implementation. Read state back through the interface when it exposes that state. Query a store directly only when another system reads it there.

Judge each test against two imagined edits:

- **Break the behavior** (a wrong value, a skipped or doubled effect). The test must fail. A quick form of this edit: would the test pass if every function it imports returned `undefined`?
- **Change the internals** and keep every observable result. The test must still pass. If it fails, it is pinned to the implementation.

Keep a test that catches the first edit and survives the second. Rewrite or delete the rest.

These shapes often survive the first edit. Inspect them, then apply the two edits:

- **Weak or no assertion.** No `expect`, or only `toBeDefined`, `toBeTruthy`, `not.toThrow`, `toBeInstanceOf`, `toBeGreaterThan(0)`.
- **Mock or absence only.** Only `toHaveBeenCalled`, `not.toHaveBeenCalled`, `toBeUndefined`, `toEqual([])`, `toHaveLength(0)`, `not.toBe(wrongValue)`.
- **Self-referential.** The expected value comes from the code under test, as in `expect(f(a)).toBe(f(a))`.
- **Constant pin.** The assertion restates a hand-maintained constant, config default, table row, or prompt string, and never runs the code that reads it.
- **Fixture asserts fixture.** The assertion reads data the test built, and the subject never runs in the test body.

The contract decides, not the shape of the assertion. Call the subject in the test body through its public interface with concrete inputs, and derive the expected value from the requirement, as in `expect(slugify("Hello, World!")).toBe("hello-world")`. Assert what the contract promises, no less and no more.

- What a mocked external service receives is behavior, so assert its payload or the state after the call, not only that it was called. A call to an internal helper is implementation.
- Pair "this never happens" with a case in the same test where it does happen, so the test shows that it can see the effect.
- An empty list is the exact answer when no record matches, and a hollow check when the test only needs some result.
- For a constant, test the mechanism that reads it with one input instead of restating the value.
- Assert the error type that callers branch on, not the message.
- When no assertion of that kind exists, delete the test.

Keep a test of a relation across a table's rows (a key present in two tables, a parent that exists), and a compile-time check in a `*.test-d.ts` file. The invariant is the behavior.
