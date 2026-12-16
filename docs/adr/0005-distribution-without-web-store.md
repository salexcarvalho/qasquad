# 0005. Distribute without the Chrome Web Store until Phase 3 is stable

Status: Accepted (recommended default, revisable)

## Context

The Chrome Web Store reviews slowly and may reject extensions with broad permissions; it also
requires a privacy policy and "Limited Use" declarations. A hosted SaaS would contradict the
local-first differentiator of the project.

## Decision

Until Phase 3 is stable, distribute the extension as a ZIP attached to GitHub Releases (with
`SHA256SUMS`) and through `qasquad install-extension`, which prints the path for "Load unpacked".
Do not publish to the Web Store and do not build a hosted SaaS. Revisit after Phase 3 and only with
an explicit maintainer decision; Native Messaging is re-evaluated at that point (ADR 0002).

## Consequences

- Users must enable developer mode and load the extension manually.
- No store review blocks releases.
- Permissions stay minimal anyway (`optional_*` for sensitive ones), which eases a later submission.
