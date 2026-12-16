# Feature Specification: recorder AI bridge (Phase 2)

**Feature Branch**: `feat/recorder-ai-bridge`

**Created**: 2026-12-16

**Status**: Implemented (Phase 2). Automated tests cover the daemon (in-process server on an ephemeral
port), the MCP server (real stdio subprocess), the generators and the extension bridge client
(including a run against the real daemon). The extension options page and the popup buttons, and
running generated Playwright or Cypress tests, need a browser and follow the manual checklist in
[docs/recorder.md](../../recorder.md). The 0.9.0 version bump is not part of this change.

**Input**: Phase 2 of [the roadmap](../001-recorder-roadmap/roadmap.md): remove the manual ZIP step,
give agents direct access to a session and generate tests in several frameworks. Builds on the
session format ([spec 002](../002-session-format/spec.md)), the extension
([spec 003](../003-recorder-extension/spec.md)), [ADR 0002](../../adr/0002-extension-bridge-http-vs-native-messaging.md)
and the [threat model](../001-recorder-roadmap/threat-model.md) (T4 to T7).

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Recordings reach the project without a ZIP (Priority: P1)

A QA engineer starts the daemon once, pairs the extension with a short code, records, stops, and the
session appears in `qa-cli session list`. When the daemon is down, the extension downloads the ZIP
instead and says why.

**Independent Test**: `extension/tests/bridge.test.js` pairs with the real daemon, uploads the
fixture with a chunked video and lists it with `qa-cli session list`; the fallback is covered with a
closed port.

**Acceptance Scenarios**:

1. **Given** a running daemon and a pairing code, **When** the options page submits the code,
   **Then** the extension stores the key (the code and the key are never sent in clear) and the code
   cannot be used again.
2. **Given** a paired extension, **When** a recording stops, **Then** the popup uploads the session
   and `qa-cli session list` shows its id without `session import`.
3. **Given** the daemon is stopped, **When** the popup sends a session, **Then** the ZIP is
   downloaded and the message names the reason.

### User Story 2 - The daemon is not an attack surface (Priority: P1)

**Independent Test**: `tests/test_daemon.py`.

**Acceptance Scenarios**:

1. **Given** a request without a valid signature, **Then** the answer is 401, for known and unknown routes.
2. **Given** a valid signature and an unknown `Origin` (or `null`), **Then** the answer is 403.
3. **Given** a `Host` other than `127.0.0.1:<port>` or `localhost:<port>`, **Then** the answer is 403
   (DNS rebinding).
4. **Given** `..`, encoded separators, backslashes or NUL in a path, **Then** the answer is 400.
5. **Given** a body above the limit, **Then** the answer is 413 before the body is read.
6. **Given** `--host 0.0.0.0` (or any non-loopback address), **Then** the daemon refuses to start.
7. **Given** an uploaded session that holds an unmasked secret, **Then** it is refused (422) and
   never stored.

### User Story 3 - An agent reads a session on demand (Priority: P1)

**Independent Test**: `tests/test_mcp.py`.

**Acceptance Scenarios**:

1. **Given** the `initialize` handshake, **Then** `tools/list` returns the eight tools.
2. **Given** `get_network` with `status: ">=400"`, **Then** only the failing request is returned.
3. **Given** a session that fails validation or mask-check, **Then** every tool answers with an
   error and no session content, so no secret value can appear in a response.
4. **Given** a large session, **Then** responses are paginated and never exceed the response cap.

### User Story 4 - Generate a test in the team's framework (Priority: P2)

**Independent Test**: `tests/test_codegen.py`.

**Acceptance Scenarios**:

1. **Given** `session gen sample-login --framework X`, **Then** the file is syntactically valid
   (`node --check` for Playwright and Cypress, `compile()` for Selenium, a minimal parser for
   Gherkin, a structural check for Robot).
2. **Given** a masked value, **Then** the test reads it from `QA_<FIELD>`; it never appears in code.
3. **Given** `value_template: {{faker.internet.email}}`, **Then** each framework gets its Faker call
   and its header names the dependency of the target project.
4. **Given** an assertion with `confirmed: false`, **Then** it is a comment, not code.

### User Story 5 - Audit a recording with the specialists (Priority: P2)

**Independent Test**: `session triage` candidates are accepted by `qa-cli finding`
(`tests/test_codegen.py`); the agent and skill wiring is checked by `scripts/validate_package.py`.

**Acceptance Scenarios**:

1. **Given** the fixture (one HTTP 500 and one console error), **Then** `session triage` returns at
   least one candidate and `qa-cli finding` accepts each of them.
2. **Given** `/qa-squad:qa-session-audit`, **Then** the analyst triages, the specialists run in
   session-evidence mode and findings are recorded.

### Edge Cases

- The daemon restarts: the key persists (pairing survives), open uploads are discarded and the
  extension starts a new upload.
- A stale open upload for the same id (browser closed mid-upload): the next `POST /v1/sessions`
  answers 409, the extension aborts the old upload and retries once; uploads older than one hour are
  removed on the next open.
- Uploading a session that already exists with different content answers 409; `finish` accepts
  `{"force": true}` to replace it.
- `daemon key --rotate` invalidates every paired extension at once: it must pair again.
- The browser prompts for local network access in newer Chrome versions: allow it for the extension.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: `qa-cli daemon start|stop|status|key` MUST manage a daemon bound to `127.0.0.1` only.
  `start` runs it in the background (`--foreground` for the process itself), prints a pairing code
  and never the key; `status` never prints the key; `stop` uses the signed shutdown route (no PID
  signals); `key` never prints the key: `--pair` prints a new pairing code and `--rotate` replaces
  the key and prints a code.
- **FR-002**: The key MUST be 256 bits from `secrets`, stored in `~/.config/qa-squad/daemon.json`
  (folder 0700, file 0600, rewritten atomically, tightened when found loosened) and compared with
  `hmac.compare_digest`.
- **FR-003**: Pairing MUST use a short single-use code (12 characters, 5 minutes, 5 wrong attempts)
  that is never sent. `POST /v1/pair` requires an allowed `Origin` and takes `{client_nonce, proof}`
  with `proof = HMAC(code, "qa-squad-pair-client-v1" LF client_nonce)`. The reply is `{server_nonce,
  wrapped_key, proof}`: the key XOR an HMAC pad derived from the code and both nonces, plus the
  daemon's own proof of the code. The extension MUST reject a reply whose proof does not verify
  (ADR 0008). The code is kept in `pairing.json` (mode 0600) until used or expired.
- **FR-004**: Every request MUST pass, in this order: `Host` check (403), `Origin` check when the
  header is present (403; a request without `Origin` still needs a signature), then the request
  signature (401) for every route except `POST /v1/pair` and an unsigned `GET /v1/health`. The
  signature is `X-QA-Signature = HMAC-SHA256(key, "qa-squad-request-v1" LF method LF target LF
  timestamp LF nonce LF body sha256)` with `X-QA-Timestamp` within 120 seconds, a nonce used once and
  `X-QA-Content-SHA256` equal to the digest of the received body (checked while streaming; a mismatch
  is 401 and leaves no partial file). Unknown routes answer 401 before 404. CORS headers are sent
  only for the allowed extension `Origin`, allow the four `X-QA-*` request headers and expose
  `X-QA-Response-Signature`.
- **FR-004a**: Every reply to a verified request MUST carry `X-QA-Response-Signature =
  HMAC-SHA256(key, "qa-squad-response-v1" LF request nonce LF status LF sha256(reply body))`. The
  extension MUST verify it on every reply, run a signed `GET /v1/health` before sending any session
  data, and on a missing or wrong signature stop sending, raise `DaemonUntrusted` and fall back to
  the ZIP with a warning. The key and the code never appear in a request.
- **FR-005**: Bodies MUST have a `Content-Length` (411), no `Transfer-Encoding` (400), and stay under
  64 KiB (JSON), 128 MiB (a file), 8 MiB (a video chunk) and 500 MiB per session (413).
- **FR-006**: Paths MUST be split and decoded once; `.`, `..`, `/`, `\` and NUL in a segment are
  refused (400). File names must be allowed session members (`qa_session.is_allowed_member`), the
  video only through chunks, and staging folders are never followed when they are symlinks.
- **FR-007**: Video chunks MUST arrive in order (`index` equals the next expected, else 409) and are
  appended to `video.webm`; a failed transfer leaves the file as it was.
- **FR-008**: `finish` MUST require `SHA256SUMS`, import through `qa_session.import_session` with
  `reject_unmasked` (validation, checksums, mask-check; refused sessions are not stored), and answer
  201 with `imported`, `unchanged` or `replaced`.
- **FR-009**: `qa_mcp.py` MUST implement the MCP stdio transport (newline-delimited JSON-RPC 2.0),
  `initialize`, `ping`, `tools/list` and `tools/call`, and the eight tools of the roadmap. It reads
  from disk, needs no daemon, refuses sessions that fail validation or mask-check, masks every
  returned string again, paginates every list and caps each response at 60000 characters.
- **FR-010**: `get_network` MUST filter by `status` (`500`, `>=400`, `5xx`), `domain` and `step`;
  `get_console` by minimum `level`; headers and bodies are opt-in. `get_frames` returns an image only
  for one explicit step with `include_data` and a size cap. `create_bug_from_session` runs
  `qa-cli session to-bug`; `generate_test` writes a file only with `write: true`, inside the project: the directory is resolved and must stay in the project, the file name must be plain, a symbolic link target is refused, the file is opened with `O_NOFOLLOW` (and `O_EXCL` without `overwrite`) and a file with several hard links is never truncated.
- **FR-011**: `qa_codegen.py` MUST generate Playwright, Gherkin, Cypress, Selenium (Python) and Robot
  Framework deterministically from a validated, mask-checked session, as described in the Design
  decisions. `qa-cli session gen` refuses invalid or leaking sessions and existing files without
  `--force`.
- **FR-012**: `qa-cli session assert` MUST store `source: ai` assertions as `confirmed: false`;
  `session confirm` turns one into `source: user`, `confirmed: true`. Both refresh `SHA256SUMS` and
  roll back a change that makes the session invalid.
- **FR-013**: The extension MUST offer the daemon mode only after pairing, send through the bridge
  client, and fall back to the ZIP on a network failure, 401, 403, 5xx or an untrusted peer. The manifest gains only
  `options_ui`; no host permission is added (the daemon replies with CORS headers for the extension
  origin).

### Design decisions and deviations

| Topic | Decision | Reason |
|---|---|---|
| Upload protocol | `POST /v1/sessions` opens, `PUT .../files/<name>` per file, `PUT .../chunks/video?index=N`, `POST .../finish`. The roadmap named `POST /v1/sessions` and `PUT .../chunks/video`; the per-file route is the generalization. | One small request per file keeps every body under a hard limit, lets the video stream in chunks and reuses the existing import validation at the end. |
| Pairing | The pairing code is turned into the key without being sent (mutual proofs, key wrapped with the code); the 256-bit key is never typed. Code state lives in `pairing.json` (mode 0600, short lived) so a separate CLI process can create it for the running daemon; the daemon needs the code itself to prove it knows it, so a hash is not enough. The code has 60 bits because the client proof is verifiable material. | The roadmap says "pairing through a short code pasted in the extension options page". |
| Missing `Origin` | A request without `Origin` is accepted with a valid signature (scripts); an `Origin` that is present must be the extension. Pairing requires an `Origin`. | Browsers always send `Origin` on cross-origin POST and PUT, so a web page cannot omit it. |
| Fail closed on upload | The daemon rejects an upload whose mask-check finds anything; `session import` of a ZIP still only warns. | Nothing reaches disk unmasked through the network path. |
| Stopping | `stop` calls `POST /v1/shutdown` with a signed request. | A PID from a file can be reused by another process. |
| MCP registration | `qa-sessions` entry in `plugins/qa-squad/.mcp.json`, command `python3`, sessions folder from `QA_SESSIONS_DIR` or the project's `.qa/sessions`. | Stdlib only; no daemon needed to read. |
| Screenshots through MCP | Opt-in, one step, size cap. | Pixels cannot be masked (accepted risk in the threat model). |
| `value_template` | Only `{{faker.<module>.<name>}}` for the names in `qa_codegen.FAKER_MAP`; anything else uses the recorded value. | Deterministic mapping to Python Faker and FakerLibrary. |
| Cypress | Locators are test id, CSS or text (no testing-library); `hover` and `Tab` become comments. | Cypress has no native role queries or hover. |
| Smart assertions | The analyst agent proposes them and stores them with `session assert`; there is no Python heuristic. | The roadmap says "an agent proposes assertions". Deterministic triage covers failing requests and console errors. |
| Skill and agent shape | `qa-session-audit` runs in the main conversation and dispatches `qa-session-analyst` and the specialists (subagents cannot start subagents); `validate_package.py` accepts agents dispatched by name. | Same pattern as `qa-from-recording`. |

### Key Entities

- **Daemon state** (`daemon.json`): signing key, port, pid, sessions folder, start time.
- **Pairing record** (`pairing.json`): code, attempts, expiry.
- **Open upload** (`<sessions>/.upload-<id>/`): staging folder plus the next expected chunk index.
- **Finding candidate**: output of `session triage`, shaped as the arguments of `qa-cli finding`.

## Success Criteria *(mandatory)*

- **SC-001**: `python3 tests/test_daemon.py` proves: no or wrong signature 401, stale timestamp 401, replayed nonce 401, altered body, path or query 401, signed replies, wrong Origin 403, wrong Host 403,
  traversal 400, oversize 413, non-loopback bind refused, constant-time comparison, key file mode,
  rotation, pairing without sending the code, pairing limits, chunk order, leak refusal, stale upload purge and symlink refusal.
- **SC-002**: `python3 tests/test_mcp.py` proves the handshake, the eight tools, `get_network`
  filtering, pagination and the response cap, and that no planted secret reaches a response.
- **SC-003**: `python3 tests/test_codegen.py` proves syntactically valid output for each framework,
  masked values never written, Faker mapping, confirmed-only assertions and triage to finding.
- **SC-004**: `node --test extension/tests/bridge.test.js` proves the client protocol, the fallback
  rules, signed requests, an impostor server that receives no session data and fails pairing, and a
  full pairing, upload and `session list` round trip against the real daemon.
- **SC-005**: `scripts/validate_package.py` passes with 21 agents and 31 skills documented.

## Assumptions and limits

- The pairing and upload flow from a real Chrome (CORS preflight, Private Network Access prompts),
  the options page and generated Playwright tests running against the demo app are not covered by
  automated tests: see the checklist in [docs/recorder.md](../../recorder.md).
- The daemon is a development tool for one user on one machine; it has no TLS and no multi-user
  access control. Hosted storage stays out of scope.
- Phase 3 items (local UI at `/ui`, suites, dashboard, `session prune`, `session export`) are not
  part of this phase.
