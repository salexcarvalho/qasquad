# 0004. No build step, no runtime dependencies

Status: Accepted (recommended default, revisable)

## Context

The repository already guarantees zero runtime dependencies: the CLI is Python standard library,
the installer is dependency-free Node, and the package is shipped as plain files. The extension,
daemon and MCP server must not weaken this. Bundlers, frameworks and schema libraries would add
supply-chain surface and maintenance cost for a one-person project.

## Decision

- Extension: plain JavaScript with ES modules, hand-written HTML, no bundler, no transpiler, no npm
  runtime dependencies. Unit tests use `node --test`.
- Daemon and MCP server: Python standard library only (`http.server`, JSON-RPC over stdio), Python
  3.9 compatible.
- Schema validation: a small validator over the fixed keyword subset documented in the session
  format spec (no `jsonschema`).
- Development-only tools are allowed only if optional and never required by CI.

## Consequences

- The shipped extension is exactly the source, which makes review and the `SHA256SUMS` of the
  release simple.
- No type checking or bundling conveniences; JSDoc and tests carry that load.
- Features that normally pull a library (rrweb in Phase 4, Faker in generated tests) must be
  vendored or kept in the target project, and need their own record.
