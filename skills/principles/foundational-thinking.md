# Foundational thinking

Apply before writing logic, when choosing core types and data structures, sequencing setup and feature work, or deciding what concurrent actors share.

Structural decisions protect option value. Code-level decisions protect simplicity.

Get the data shape right before writing logic. Define core types early, trace every access pattern, and choose structures that match the dominant paths. DRY the structure, not every line. Types and data models should converge, but three similar statements still beat a premature abstraction. Prefer explicit over clever. Test behavior and edge cases, not line counts.

Before sharing state between actors, ask what happens if another actor modifies it concurrently. If the answer is not "nothing", isolate.

Remove dead code first, then scaffold. Whatever helps every later phase goes first, such as CI, linting, test infrastructure, and shared types. Put setup before features and tests before fixes. Keep commits small and single-purpose. Each increment lands a coherent abstraction or deepens one that exists, instead of spreading a new capability across callers as special-case coordination.
