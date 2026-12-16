# 0001. Network and console capture: MAIN-world wrapper by default, debugger opt-in

Status: Accepted. The default was confirmed by the maintainer on 2026-12-15. Spike measurements on
three apps are still pending and will be appended to this record.

## Context

The recorder must capture console output and network traffic of the page the user is testing,
correlated with recorded steps. Two mechanisms exist in Chrome MV3:

- A script injected in the page MAIN world that wraps `window.fetch`, `XMLHttpRequest` and
  `console.*`, and listens for `error` and `unhandledrejection`. It shows no browser warning. It
  cannot see static resources, WebSocket frames or requests made before it is installed, and an
  application can replace `fetch` after the wrapper.
- `chrome.debugger` (Chrome DevTools Protocol). It gives full coverage including response bodies,
  WebSocket and cookies, but Chrome shows a persistent "is debugging this browser" bar and the
  attachment conflicts with an open DevTools window.

## Decision

Use the MAIN-world wrapper as the default capture mode. `chrome.debugger` is an explicit, per-tab,
opt-in "deep mode" planned for Phase 4. The session records which mode was used
(`meta.capture.network` is `wrapper` or `cdp`). Optional `webRequest` metadata may complement the
wrapper later as an opt-in permission.

## Consequences

- Recording starts without a warning bar and without DevTools conflicts, which matters for
  exploratory testing.
- Coverage is partial: no WebSocket, no static resource bodies, and bodies only on allowlisted
  domains. Each report and the docs must state the coverage of the mode used.
- Redaction runs in the wrapper before data leaves the page.
- A spike on three apps (a SPA, a server-rendered app, an app with WebSocket) measures coverage;
  results are attached here. If coverage proves unacceptable, a new record may change the default.
