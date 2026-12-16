# 0006. Editing UI served by the local daemon

Status: Accepted (recommended default, revisable)

## Context

Phase 3 needs a step editor, manual cases and a suite dashboard. It could live in the extension side
panel or be a local web page served by the daemon.

## Decision

Serve the UI from the daemon at `http://127.0.0.1:PORT/ui` as a static, dependency-free single-page
app. The token is passed in the opening URL and then replaced by a `SameSite=Strict` cookie. The
extension keeps only recording controls (popup or side panel).

## Consequences

- Sessions imported from a ZIP can be edited without Chrome.
- The UI inherits the daemon security controls and tests.
- The daemon becomes mandatory for editing (not for recording, which keeps the ZIP fallback).
