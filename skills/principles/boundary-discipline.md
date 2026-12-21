# Boundary discipline

Apply when wiring validation, error handling, or framework adapters.

Validate, narrow types, and handle errors where data crosses a system boundary (CLI args, config files, external APIs, network). Inside, trust the types. Parse raw data into domain types at the boundary. Expose domain concepts across it, not transport, storage, framework, or wire types. Keep general-purpose mechanism inside and special-purpose policy at the edge.

Business logic lives in pure functions with no framework dependencies, such as a parser from raw bytes to typed state, a prompt builder from structured state to a string, or a scorer from state to results. The shell that calls them does the input and output and stays thin.

Two tests. Does this check repeat a guarantee the boundary or the types already established, such as a nil check deep in a call chain? If yes, it is redundant. Can this be a pure function the shell just calls? If yes, extract it.
