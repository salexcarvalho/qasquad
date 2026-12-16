# 0003. The extension lives in this repository

Status: Accepted (recommended default, revisable)

## Context

The recorder extension and the qa-squad plugin share the session format, the CLI and the release
process. A separate repository would allow independent release cadence but would split the schema,
the CI and the issue tracker.

## Decision

Keep the extension in this repository under `extension/` at the root, outside `plugins/` (which is
what Claude Code installs). One release, one CI and one session schema cover both. The extension
manifest version follows the package version. `package.json` `files` will include `extension` when
Phase 1 ships it; `spikes/` and `docs/` are never shipped.

## Consequences

- A single PR can change the schema, the CLI and the extension together.
- The npm package grows by the size of the extension (small: plain JS, no dependencies).
- CI gains `node --test extension/tests/`.
- If the extension ever needs an independent cadence (for example a Web Store release), it can be
  split with history preserved; a new record would supersede this one.
