# Protect Go package boundaries

1. Read each `go.mod` and the package tree. Put private code under the
   narrowest shared parent, for example `billing/internal/ledger`. Go restricts
   imports to the tree rooted at `billing`. Expose the operations callers need
   through `billing`. Exercise them from `package billing_test`.
2. Use [golangci-lint v2](https://golangci-lint.run/docs/linters/configuration/#depguard)
   for dependencies that Go permits but the project forbids. Merge these settings
   into `.golangci.yml` for a module whose domain code must go through a storage
   interface. Substitute the module path and actual directories.

```yaml
version: "2"
run:
  relative-path-mode: gomod
linters:
  enable: [depguard, nolintlint]
  settings:
    depguard:
      rules:
        domain:
          files: ["**/domain/**/*.go"]
          deny:
            - pkg: "example.org/app/storage"
              desc: "Use the domain storage interface."
    nolintlint:
      require-specific: true
      allow-unused: false
```

3. Run `golangci-lint config verify`, `go test ./...`, and `golangci-lint run ./...`
   in the module. Add the last two to CI. Pair `nolintlint` with
   [comment lint](comment-lint.md) to check approval for each named rule.
4. In a temporary domain file, blank-import the public storage package.
   Confirm `depguard` rejects it. Separately import the internal ledger from
   outside billing and confirm Go rejects it. Try an unapproved
   `//nolint:errcheck` and confirm comment lint fails. Remove each probe and
   verify all checks pass again.
