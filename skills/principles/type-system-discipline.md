# Type system discipline

Apply when designing types, reviewing a function signature, or writing code in any statically-typed language.

Make the compiler reject impossible states, mismatched primitives, and unhandled variants. Prefer defining errors and special cases out of existence over adding handlers.

- **Make illegal states unrepresentable.** Model variants as sum types, not as a bag of optional fields. `{ completed: boolean; completedAt?: Date }` admits a completed task with no date. Use `{ kind: 'open' } | { kind: 'done'; at: Date }`, or derive the boolean from one source.
- **Build a type up from the values you want** instead of carving it out of a looser type with checks. A non-empty list is a head plus a rest. A valid time range is a start plus a nonnegative duration.
- **Brand semantic primitives.** If two arguments share a primitive type but mean different things, give each its own type. Validate once at creation.
- **External data is untyped until parsed.** JSON, RPC payloads, CLI args, config, environment variables, and database rows go through a parse function at the boundary that returns the typed model, per [boundary discipline](boundary-discipline.md).
- **Don't lie to the type system.** A cast, an unsafe coercion, or an assertion function that bypasses the compiler is a latent crash. Prove the fact by validating or narrowing, or accept the cast as a hazard.
- **Make matches exhaustive**, so that a new variant fails compilation until every match handles it.
- **Derive types from authoritative schemas.** When a schema file owns a shape, derive the type from it instead of hand-rolling a parallel one, per [encode lessons in structure](encode-lessons-in-structure.md).
- **Strengthen a type only where partiality appears.** A runtime assertion or a "should never happen" throw marks a type that is too weak. Push the check into the type, then stop. Prefer total functions. `sum` takes a plain list, and `head` takes a non-empty one.

For TypeScript syntax, read [typescript-best-practices](../typescript-best-practices/SKILL.md).
