# Feature Specification: qa-squad recorder extension (Phase 1)

**Feature Branch**: `feat/recorder-mvp`

**Created**: 2026-12-15

**Status**: Implemented (Phase 1, MVP). Automated tests cover the pure modules, the service worker
wiring (stubbed `chrome.*`) and the content script (fake DOM). Real Chrome behavior, the popup and
the offscreen document (video) need the manual checklist in [docs/recorder.md](../../recorder.md).

**Input**: Phase 1 of [the roadmap](../001-recorder-roadmap/roadmap.md): an MV3 extension that
records a session in the user's real Chrome and exports it as a ZIP in the format of
[spec 002](../002-session-format/spec.md), plus the `qa-cli session` commands and the
`qa-from-recording` skill that consume it. No daemon, no editing UI.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Record and export a session (Priority: P1)

A QA engineer starts the recorder on an allowlisted domain, reproduces a defect, stops and exports
`qa-session-<id>.zip`.

**Independent Test**: build a session from synthetic events with the extension modules, zip it with
the extension's own ZIP writer and import it with `qa-cli session import` (`extension/tests/session.test.js`).

**Acceptance Scenarios**:

1. **Given** an allowlisted tab, **When** the user clicks, types and navigates, **Then** the session
   holds one step per action with ranked selectors, role and name, a UTC timestamp and, when video
   exists, `video_offset_ms`.
2. **Given** console output and requests during a step, **When** the session is assembled, **Then**
   each console line and HAR entry carries that step's index in `step_ref` / `_qa_step_ref`.
3. **Given** a recording, **When** the user exports it, **Then** the ZIP imports with
   `qa-cli session import`, validates, and a second import changes nothing.

### User Story 2 - Nothing sensitive is stored or recorded outside scope (Priority: P1)

**Independent Test**: unit tests on the masking, redaction and allowlist modules, and a worker test
that rejects content messages from other tabs and origins.

**Acceptance Scenarios**:

1. **Given** a password field, **When** the user types, **Then** the step stores `<masked>` with
   `masked: true` and no output contains the value.
2. **Given** a request with `Authorization`, `Cookie` or a `token` query parameter, **When** it is
   recorded, **Then** the HAR holds `<redacted>` instead of the value.
3. **Given** a page outside the allowlist, **When** it loads in the recorded tab, **Then** no
   recorder script runs and nothing is stored.
4. **Given** an assembled session that still holds a secret, **When** the user exports, **Then**
   the export is refused.

### User Story 3 - Add assertions while recording (Priority: P2)

**Acceptance Scenarios**:

1. **Given** a navigation, **Then** a `url` assertion (`source: auto`, `confirmed: true`) is attached
   to the navigate step.
2. **Given** a heading or title change after a click or Enter, **Then** a `text` or `title`
   suggestion (`source: auto`, `confirmed: false`) is attached to the latest step.
3. **Given** the popup buttons, **Then** `url`, selected `text` and `element_visible` assertions are
   attached with `source: user`, `confirmed: true`.

### Edge Cases

- The service worker is stopped after 30 s: every event is written to IndexedDB at once and the
  recording state lives in `chrome.storage.session`; with video, an open port from the offscreen
  document keeps the worker alive.
- `tabCapture` fails or is unavailable: recording continues, `capture.video` is `false`.
- The recorded tab is closed: the recording is finalized.
- The page cannot be prepared at start (for example a frame of another origin): recording continues
  from the next navigation and the popup says so.
- Sub-frames: steps carry the frame index path; cross-origin frames need their own allowlist entry.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: The extension MUST record `click`, `doubleClick`, committed `change`, `keyDown` for
  Enter, Tab and Escape, programmatic form submit (as a `customStep` named `submit`, only when no
  recorded click or Enter explains it) and navigation, including SPA routes, in all frames.
- **FR-002**: Every element step MUST carry `selectors` ranked data-testid first, then ARIA role and
  name, stable CSS, text and XPath, in the DevTools Recorder format, plus `role` and `name`.
- **FR-003**: Console (`console.*`, `window.onerror`, `unhandledrejection`) and network (`fetch`,
  `XMLHttpRequest`) MUST be captured by a MAIN-world wrapper (ADR 0001) and written as
  `console.jsonl` and a HAR 1.2 subset with `_qa_step_ref` and `_qa_video_offset_ms`.
- **FR-004**: Values of password fields, sensitive `autocomplete` fields, `data-qa-mask` elements and
  secret-looking fields MUST NOT be recorded (`<masked>`); with the "mask every value" option no
  typed value is recorded. Secret shapes in any value are masked.
- **FR-005**: `Authorization`, `Cookie`, `Set-Cookie`, `Proxy-Authorization`, `X-API-Key`,
  `X-Auth-*` (and the other headers listed in `lib/mask.js`), URL credentials and sensitive query
  parameters MUST be redacted before storage. Bodies are opt-in, text types only, truncated, with
  sensitive JSON keys masked.
- **FR-006**: Recording MUST happen only on allowlisted domains; host access MUST be requested per
  domain through `optional_host_permissions`; content scripts MUST be registered only for those
  origins; the worker MUST re-check the sender tab and URL on every message.
- **FR-007**: A recording indicator (toolbar badge and an in-page pill) MUST be visible while
  recording.
- **FR-008**: Video (tabCapture, offscreen document, MediaRecorder WebM with a 1 s timeslice,
  chunks persisted in IndexedDB) MUST be optional and off by default (ADR 0007); screenshots per
  step MUST be optional and off by default.
- **FR-009**: Export MUST produce `qa-session-<id>.zip` with the session under a top-level `<id>/`
  folder and a complete `SHA256SUMS`, and MUST refuse when the self-check finds an unmasked value.
- **FR-010**: The manifest MUST request only `activeTab`, `storage`, `tabCapture`, `offscreen` and
  `scripting`, no static host permissions and no remote code, with the default MV3 CSP.
- **FR-011**: The extension MUST have no runtime dependencies, no build step and no network access.

### Design decisions

| Topic | Decision | Reason |
|---|---|---|
| Module format | Classic scripts, not ES modules. Each `lib/*.js` is a UMD-style file: `module.exports` under Node, `globalThis.__qaSquadLibs.<name>` in the browser. The worker uses `importScripts`. | Manifest content scripts cannot be ES modules, and one format keeps the same file usable in the page, the worker, the popup and `node --test` without a build step (ADR 0004). The roadmap said "ES modules"; this is the smallest deviation that works. |
| Content script injection | `chrome.scripting.registerContentScripts` (MAIN and ISOLATED, `allFrames`, `document_start`) for the allowlisted origins at start, `executeScript` for the open tab, both removed at stop. | Allowlist enforced by Chrome's own match patterns, not only by code. |
| MAIN to ISOLATED channel | The wrapper starts buffering at `document_start` and reports over a private `MessageChannel` port after the content script confirms recording; otherwise it uninstalls itself. | A closed port, not `window.postMessage` broadcasts. A hostile page shares the MAIN world and could still forge events: accepted, it can already forge DOM events (threat model T1). |
| State | Recording state in `chrome.storage.session`; video state under its own key; events, video chunks and frames in IndexedDB; the worker serializes its tasks. | The worker dies after 30 s idle. |
| Step correlation | At export: the last step whose time is not later than the event's time; none before the first step gives `null`. | Deterministic, testable. |
| Export | Built in the popup from IndexedDB, downloaded with a Blob URL. | No `downloads` permission. |
| Extension ID | Fixed by the manifest `key`: `mohfnagkifebchacloljnlbkllcocpdn`. | Phase 2 pins this Origin on the daemon. The private key was discarded; only the ID matters. |
| Locales | `_locales/en` and `_locales/pt_BR`; code and comments in English. | Roadmap decision 9; `scripts/i18n-allowlist.txt` lists the pt_BR file. |

### Key Entities

- **Recording state** (storage.session): id, tab, allowlist, options, sequence counter.
- **Event row** (IndexedDB `events`): `step`, `net`, `console` or `assertion`, with `tsMs`.
- **Saved recording** (IndexedDB `sessions`): metadata of a finished recording, exportable.

### qa-cli and skill (consumers)

`qa-cli session import|validate|list|show|steps|mask-check|to-bug` and `init --mode session` are
specified by the acceptance criteria of the roadmap (Phase 1) and tested in `tests/test_session.py`
and `tests/test_hooks.py`. `qa-from-recording` is `plugins/qa-squad/skills/qa-from-recording/SKILL.md`.

## Success Criteria *(mandatory)*

- **SC-001**: `node --test extension/tests/*.test.js` passes: selector ranking, masking (no password
  value in any output), header redaction, valid HAR 1.2, step serialization, the domain gate, the
  wrapper against fakes, the worker wiring, the content script against a fake DOM and an end-to-end
  ZIP import through `qa-cli`.
- **SC-002**: A session built by the extension passes `session validate` and `session mask-check`.
- **SC-003**: No rule of the Sonar checklist is broken in `extension/src` (checked by
  `extension/tests/manifest.test.js`: no `console.log`, `eval`, empty `catch`, placeholder markers or
  hard-coded addresses).
- **SC-004**: The npm package ships `extension/manifest.json`, `src`, `_locales` and `icons`, and not
  `extension/tests` or `spikes`.

## Assumptions and limits

- Chrome 116 or newer (offscreen documents, `chrome.runtime.getContexts`).
- Video, screenshots and the shadow DOM `change` event are best effort; the manual checklist in
  [docs/recorder.md](../../recorder.md) covers what the automated tests cannot (a browser).
- A recording that is not stopped before the browser closes is not recovered in Phase 1.
- Phase 2 (daemon, MCP) and later phases keep their skeletons in the roadmap.
