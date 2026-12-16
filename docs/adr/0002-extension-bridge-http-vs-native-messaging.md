# 0002. Extension bridge: loopback HTTP daemon with token (see ADR 0008 for the signing amendment)

Status: Accepted (recommended default, revisable). The authentication part is amended by
[ADR 0008](0008-signed-requests-to-the-daemon.md): signed requests replace the Bearer token.

## Context

The extension must hand recorded sessions (including large video chunks) to the local machine so
that `qa-cli` and the MCP server can read them. Options:

- HTTP daemon on 127.0.0.1 with a token: trivial to install, works on any OS, needs a running
  process and a local TCP port that web pages could try to reach.
- Chrome Native Messaging: no TCP port, but requires a per-OS host manifest, a fixed extension ID,
  and has message size limits (1 MB host to extension).
- File export only (ZIP): no runtime component, but a manual step.

## Decision

Use an HTTP daemon bound to 127.0.0.1 only, with a random 256-bit Bearer token, `Origin` and `Host`
checks, restricted CORS, size limits and confined paths (Phase 2). In Phase 1 there is no daemon:
the extension exports a ZIP. ZIP stays as the automatic fallback when the daemon is down. Native
Messaging is re-evaluated before any Chrome Web Store submission.

## Consequences

- Installation stays simple: `qa-cli daemon start` and a pairing code.
- The daemon is a security surface; the negative tests listed in the roadmap (no token, wrong
  Origin, wrong Host, traversal, oversize body, non-loopback bind) are mandatory acceptance
  criteria.
- A stable extension ID (manifest `key`) is needed to check the `Origin`.
- Switching to Native Messaging later affects only the transport; the session format is unchanged.
