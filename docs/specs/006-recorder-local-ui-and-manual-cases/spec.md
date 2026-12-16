# Feature Specification: local editor UI and manual cases (Phase 3, slice 3b)

**Feature Branch**: `feat/recorder-local-ui` (stacked on `feat/recorder-suites-run`, slice 3a).

**Created**: 2026-12-16

**Status**: Implemented. Automated tests cover the editing API, the manual case format, the daemon
routes and their security, the signed browser client and the page logic on a fake DOM
(`tests/test_editor.py`, `tests/test_ui.py`, `tests/ui-core.test.js`). The editor was also driven
once in a real Chrome through the Playwright MCP (the checklist is `tests/e2e/README.md`); that
run is manual and is not part of `tests/run_tests.py`. Video synchronization needs a recording with
video and was not exercised in a browser. The 0.9.0 version bump is not part of this change.

**Input**: slice 3b of [spec 005](../005-recorder-suites-and-runs/spec.md) and Phase 3 of
[the roadmap](../001-recorder-roadmap/roadmap.md): a local UI served by the daemon to edit a
recorded session and to write manual cases. Builds on the session format
([spec 002](../002-session-format/spec.md)), the daemon and its signed requests
([spec 004](../004-recorder-ai-bridge/spec.md), [ADR 0008](../../adr/0008-signed-requests-to-the-daemon.md)),
[ADR 0006](../../adr/0006-editing-ui-served-by-daemon.md) and [ADR 0010](../../adr/0010-ui-session-keys.md).

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Open the editor safely (Priority: P1)

**Independent Test**: `python3 tests/test_ui.py` and `node --test tests/ui-core.test.js`.

**Acceptance Scenarios**:

1. **Given** a daemon (started by the command when needed), **When** `qa-cli ui` runs, **Then** it
   checks that the process on the port signs its replies with the daemon key, prints
   `http://127.0.0.1:PORT/ui#k=<ui key>&e=<expiry>` and opens it (`--no-open` only prints).
2. **Given** the page, **Then** it loads from three static files with no external resource, under a
   Content-Security-Policy of `default-src 'none'` with only `'self'` sources, and without the key in
   the address bar after the first script step (the fragment is never sent to a server).
3. **Given** a request to a data route without a valid signature, or with an expired or foreign UI
   key, **Then** the answer is 401; **Given** a foreign `Origin`, another `Host` or a cross-site
   request, **Then** it is 403.
4. **Given** a UI key, **Then** it works on `/v1/ui/` routes only: health, shutdown, upload and the
   extension routes answer 403.

### User Story 2 - Edit the steps of a recording (Priority: P1)

**Acceptance Scenarios**:

1. **Given** a session, **When** a step is moved, **Then** `steps.json` is reordered, every
   `step_ref` of `console.jsonl`, `network.har` and `manual_case.json` still points at the same step,
   `SHA256SUMS` is refreshed and the regenerated test performs the steps in the new order.
2. **Given** a step with selector alternatives, **When** one is chosen, **Then** it moves to the
   front, `selector_pinned` becomes true and the generated test uses that alternative instead of the
   role and name or the first test id.
3. **Given** a typed value, **When** a Faker placeholder is chosen, **Then** `value_template` is set
   and the test calls the matching `faker` function; only placeholders that `qa_codegen` knows are
   accepted; a masked value takes neither a typed value nor a placeholder.
4. **Given** an assertion (type, expected value, optional selector), **Then** it is stored with
   `source: user` and `confirmed: true` and the test asserts it; it can be removed again.
5. **Given** an edit that makes the session invalid, that stores a value that looks like a secret,
   or any failure while writing, **Then** every file is restored byte for byte and the answer is an
   error (400 for a refused request, 422 for a result that fails validation).
6. **Given** a session that is invalid or that fails mask-check, **Then** the editor does not show or
   edit it and says why.

### User Story 3 - See the recording on a timeline (Priority: P2)

**Acceptance Scenarios**:

1. **Given** a session with video, **When** a step is selected, **Then** the player seeks to the
   step's `video_offset_ms`; while the video plays, the step at the current time is highlighted.
2. **Given** a session without video, **Then** the player is hidden and each step shows `no video`.
3. **Given** a step, **Then** the number of console lines and network requests recorded during it
   is shown.

### User Story 4 - Write a manual case (Priority: P2)

**Acceptance Scenarios**:

1. **Given** a session, **When** a case is saved, **Then** `<session>/manual_case.json` (schema
   `qa-squad/manual-case/1`) holds the title, an optional description, the steps (action, optional
   expected result, optional link to a recorded step) and the expected result, linked to the session
   id, and `SHA256SUMS` is refreshed.
2. **Given** a stored case, **Then** `qa-cli suite show` marks the session entry with the case and
   `--json` carries its title and number of steps.
3. **Given** a case with an unknown field, control characters, too many or too long strings, a
   `step_ref` outside the session, a different session id or text that looks like a secret,
   **Then** it is refused (and a stored file that breaks these rules makes the session invalid).
4. **Given** a ZIP that carries `manual_case.json`, **Then** it imports (the file is validated with
   the session).

### Edge Cases

- Reloading the page loses the key (it is kept in memory only): run `qa-cli ui` again.
- A UI key lasts 1 hour by default and at most 8 (`--ttl-minutes`); `daemon key --rotate` and any
  daemon restart (a new per-run salt) end every UI key at once. Do not reopen the address from the
  browser history; run `qa-cli ui` again.
- Two writers (an upload and an edit, or two edits) are serialized by one lock in the daemon.
- A moved step keeps its `video_offset_ms`, so offsets may no longer increase; the timeline still
  seeks by the step's own offset.
- A deleted step turns every reference to it into `null` (console, HAR) or removes it (manual case).
- The video travels through a signed call and is held in the browser as a blob; a video over 256 MiB
  is refused (413).
- A masked value is shown as masked; the editor never sees the original.

## Requirements *(mandatory)*

### Functional Requirements

Interface and security:

- **FR-101**: `qa-cli ui` MUST start the daemon when it is not running, verify the daemon identity
  with a signed health request and obtain the UI key with a signed `POST /v1/ui-key` whose reply
  signature it checks, print the address and open it unless `--no-open`. It MUST refuse when the
  process on the port cannot sign. It MUST never print or pass the daemon key, and the browser MUST
  be started with the path of a private redirect page (mode 0600 in a 0700 folder, deleted after 30
  seconds, stale ones swept), never with the address, so the key is not in any command line.
- **FR-102**: The daemon MUST serve the page at `GET /ui` and the assets `core.js`, `app.js` and
  `app.css` under `/ui/` from a fixed list of names (never a request-chosen path) with
  `Content-Security-Policy`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`,
  `Cross-Origin-Resource-Policy: same-origin` and `Cache-Control: no-store`. These routes hold no
  data and need no signature; every other UI route is under `/v1/ui/` and is signed.
- **FR-103**: A `/v1/ui/` request MUST be signed like every other request (ADR 0008) with the daemon
  key or with the UI key derived from it for the expiry carried in `X-QA-UI-Expires`
  (`HMAC-SHA256(key, "qa-squad-ui-key-v1" LF expiry LF salt)`, `salt` being random bytes made when
  the daemon starts and kept in memory only). The expiry MUST be in the future and at most 8 hours
  ahead. A UI key MUST be refused outside `/v1/ui/` routes. Replies are signed with the key
  used; the page MUST refuse a 2xx reply without a valid signature.
- **FR-104**: Under `/v1/ui/` an `Origin` header, when present, MUST be the daemon's own address;
  every `POST`, `PUT` and `DELETE` MUST carry it; a `Sec-Fetch-Site` of `cross-site` or `same-site`
  MUST be refused; the daemon's own origin MUST be refused on every other route and the extension's
  origin on `/v1/ui/` routes.
- **FR-105**: No data of a session may reach the page as HTML: the scripts MUST use `textContent`
  and text nodes only, MUST NOT contain `innerHTML`, `outerHTML`, `insertAdjacentHTML`,
  `document.write`, `eval` or `new Function`, and the element builder MUST refuse `on*`, `href`,
  `src`, `srcdoc`, `style` and form action attributes. Session text MUST NOT be placed in a URL.
- **FR-106**: The UI files MUST contain no `http://` or `https://` reference, no CDN, font or
  analytics, no `@import`, no WebSocket and no inline script or style (a test searches every file).
- **FR-107**: A session id in a route MUST match the session id pattern with `fullmatch`; the folder
  MUST be a real directory under the sessions folder (a symbolic link is 404 and is not listed); the
  video MUST be a regular file inside the session and not a link.

Editing (`POST /v1/ui/sessions/<id>/edit`, body `{"op": ...}`):

- **FR-110**: `move {index, to}`, `delete {index}`, `select_selector {index, alternative, pinned?}`,
  `set_value {index, value?, value_template?}`, `add_assertion {index, type, expected, selector?}`
  and `remove_assertion {index, position}` MUST be the only operations. Indexes MUST be integers
  (not booleans) inside the step list; unknown operations and fields MUST be refused.
- **FR-111**: Every edit MUST be one transaction: the session is validated and mask-checked before,
  the files that change are written atomically, `SHA256SUMS` is refreshed when it exists, the whole
  session is validated and mask-checked again, and any failure restores every touched file. Writes
  MUST be durable (fsync of each file and of the folder) and a journal of the original files, kept
  next to the session folder until the edit ends, MUST let the next edit and the next daemon start
  roll back an edit a crash interrupted and remove stale `.<name>.<hex>.tmp` files.
- **FR-112**: `move` and `delete` MUST rewrite `step_ref` in `console.jsonl` and `_qa_step_ref` in
  `network.har` and `step_ref` in `manual_case.json`. A session keeps at least one step.
- **FR-113**: `select_selector` MUST keep every alternative, move the chosen one first and set
  `selector_pinned: true` (or remove it with `pinned: false`). When `selector_pinned` is true the
  generators MUST use the first alternative alone (a pinned CSS selector, test id or XPath wins over
  role and name; an `aria/` alternative keeps role and name; a `text/` or `pierce/` alternative
  cannot be generated and the step falls back to the unpinned rules).
- **FR-114**: `set_value` MUST apply to `change` steps only, refuse a masked step, accept a
  placeholder only from `qa_codegen.FAKER_MAP` (`{{faker.group.name}}`), and refuse typed text longer
  than 2000 characters, with control characters or that looks like a secret.
- **FR-115**: `add_assertion` MUST store `source: user`, `confirmed: true`; `expected` is an HTTP
  status from 100 to 599 for `network_status` and a non-empty string up to 1000 characters
  otherwise; at most 20 assertions per step; text that looks like a secret MUST be refused.
- **FR-116**: Other routes: `GET /v1/ui/sessions`, `GET /v1/ui/sessions/<id>` (steps with `index`,
  `label`, `console` and `requests` counts, the manual case, the Faker list, assertion types and
  frameworks), `GET .../video` (signed, `video/webm`), `GET .../test?framework=<name>` (the test the
  generators produce now). A session that is invalid or fails mask-check MUST answer 422.

Manual cases:

- **FR-120**: `manual_case.json` MUST follow `docs/schemas/manual-case-1.schema.json` (a copy ships in
  `plugins/qa-squad/bin/templates/`): `schema` `qa-squad/manual-case/1`, `session` (the session id),
  `title`, optional `description`, `steps[]` (`action`, optional `expected`, optional `step_ref`),
  `expected_result`, `created_at`, `updated_at`.
- **FR-121**: Limits: title 200, description 2000, action 1000, expected 1000, expected result 2000
  characters; 1 to 200 steps; the file at most 256 KiB; no control characters other than tab and
  line feed; `step_ref` a non-negative integer below the number of steps; unknown fields refused.
- **FR-122**: Saving MUST refuse text that looks like a secret, keep `created_at` on update, refresh
  `SHA256SUMS` and run the session transaction of FR-111. `PUT .../manual` saves, `DELETE .../manual`
  removes.
- **FR-123**: `qa_session.validate_session` MUST validate a stored case (schema, session id, limits,
  `step_ref` range); `manual_case.json` is an allowed optional file of a session and of an import.
- **FR-124**: `qa-cli suite show` MUST mark a session entry that has a case and `--json` MUST add
  `manual_case` (`title`, `steps`) to that entry.

### Design decisions and deviations

| Topic | Decision | Reason |
|---|---|---|
| Browser authentication | A key derived from the daemon key for one expiry, passed in the address fragment, valid on `/v1/ui/` only ([ADR 0010](../../adr/0010-ui-session-keys.md)). | ADR 0006 planned a token in the URL and a cookie, ADR 0008 removed the bearer token. A page cannot sign without a key, and the daemon key must not reach the browser history. |
| Static assets | Public, with CSP; data is signed. | A navigation cannot carry HMAC headers; the files hold no data. |
| Video | Fetched with a signed call and shown from a blob. | `<video src>` cannot carry signature headers; a cookie or a token in the URL would weaken ADR 0008. |
| Faker | A closed list of placeholders resolved by the generated test (faker-js, Faker, FakerLibrary). | The daemon never runs a generator on a value; no new dependency. |
| Selector choice | Reorder plus `selector_pinned` (optional schema field). | The generators prefer test id, then role and name, then CSS; reordering alone would not change the test. |
| Manual case location | One file per session inside the session folder, in the checksummed set. | The spec 005 text (`manual_case.json` inside the session, linked to its id). One case per session; several cases would be a new schema version. |
| Reorder and evidence | `step_ref` is remapped; `video_offset_ms` is not. | The offset describes when the step happened in the recording, not its place in the test. |
| End-to-end test | A manual run with the Playwright MCP (`tests/e2e/README.md`) plus headless tests; no browser in CI. | The repository CI has no browser; the roadmap asked for the MCP run. |
| Suites in the UI | Not part of 3b. | Suites are managed by `qa-cli suite`; the UI edits sessions and cases. |

### Key Entities

- **UI key**: `HMAC(daemon key, "qa-squad-ui-key-v1" LF expiry LF run salt)`; carried as `#k=<hex>&e=<expiry>`.
- **Edit request**: one JSON object with an `op`.
- **Manual case**: `manual_case.json` of a session.

## Success Criteria *(mandatory)*

- **SC-001**: `python3 tests/test_editor.py` proves every operation, the `step_ref` remapping, the
  rollback on a forced failure, the refusal of secrets, masked values and links, the manual case
  rules, import with a case and the schema copy.
- **SC-002**: `python3 tests/test_ui.py` proves the static files and headers, traversal refusal, the
  absence of external resources and HTML sinks, signatures, UI key expiry and scope, origin, host and
  `Sec-Fetch-Site` rules, session id confinement, symbolic links, hostile text served as JSON, edits
  and manual case routes, the signed video, the squatter check and `qa-cli ui`.
- **SC-003**: `node --test tests/ui-core.test.js` proves the browser client against the real daemon
  (signature, replay, altered reply) and, on a fake DOM that refuses HTML sinks, that hostile text is
  shown only as text and that a move reaches `steps.json`.
- **SC-004**: `scripts/validate_package.py` and `scripts/check_english_only.py` pass.

## Assumptions and limits

- The editor targets a current Chrome or Firefox (WebCrypto `subtle` on `127.0.0.1`, which is a
  secure context).
- Anything that can read `~/.config/qa-squad/daemon.json` can read the recordings and derive any UI
  key; that is outside the threat model, as in ADR 0008.
- A UI key kept in the browser history lets someone with the history use the editor until it
  expires, the daemon restarts or the key is rotated; the default is 1 hour. A process that takes
  the port after the daemon stops can read the key if the address is reopened from the history
  within that time; it cannot use it against a new daemon.
- Video synchronization and multi-tab behavior are not covered by an automated browser test.
- Suites in the UI, the dashboard and the AI skills (slice 3c) are not part of this slice.
