# Feature Specification: qa-squad session recorder

**Feature Branch**: `feat/recorder-foundation` (Phase 0); later phases use their own `feat/*` branches

**Created**: 2026-12-15

**Status**: Draft (Phase 0 delivered; Phases 1-4 planned)

**Input**: Evolve qa-squad from a plugin of agents that drive a managed browser into a recorder of
real browser sessions, whose recordings feed bug reports, generated tests and the existing audit
agents. The phased plan is in [roadmap.md](roadmap.md).

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Record a session and get a bug report with evidence (Priority: P1)

A QA engineer opens their real Chrome, starts the recorder on an allowlisted domain, reproduces a
defect and stops. They export the session and ask the plugin to turn a failing step into a bug
report. The report contains the step, a screenshot, the console excerpt, the related network
requests and a reference to the video offset.

**Why this priority**: it is the thesis of the feature and the part qa-recorder.com does not offer
(console, network and video evidence). It also works without any daemon or UI.

**Independent Test**: import the synthetic fixture session, run the bug conversion on a step with
a failing request and check that the generated bug references the console line, the request and
the step.

**Acceptance Scenarios**:

1. **Given** an exported session ZIP, **When** the user imports it, **Then** it is validated
   against schema `qa-squad/session/1` and stored under `.qa/sessions/<id>/`; importing it again
   changes nothing.
2. **Given** a session with a step followed by a console error and a failing request, **When** the
   user converts that step to a bug, **Then** a bug record is created whose evidence lists the
   screenshot, the console excerpt, the request and the video offset.
3. **Given** a session whose HAR still contains an unredacted `Authorization` value, **When** the
   mask check runs, **Then** it fails and the conversion and export refuse to continue.

---

### User Story 2 - Generate an automated test from the same session (Priority: P1)

The same engineer asks for a Playwright test from the recorded steps. The test uses the accessible
role and name recorded for each step and the ranked selectors, and runs against the target app.

**Why this priority**: it matches the core promise of qa-recorder.com and closes the loop between
exploratory recording and regression testing.

**Independent Test**: generate a test from the fixture and check that every element step maps to a
`getByRole`/`getByLabel` locator or to a recorded fallback selector.

**Acceptance Scenarios**:

1. **Given** a valid session, **When** the user generates a Playwright test, **Then** the output is
   syntactically valid and uses `role` + `name` locators where available.
2. **Given** a step with a masked value, **When** a test is generated, **Then** the value comes from
   a parameter or placeholder, never from the recording.

---

### User Story 3 - Let agents audit a recorded session (Priority: P2)

A user asks the squad to audit a recorded session. Agents read the steps, HAR and console through
MCP tools and produce findings in the existing finding format, without needing a live browser.

**Why this priority**: it reuses the 20 existing agents on recorded evidence, which no competitor
offers, but it depends on the session format and on the recorder.

**Independent Test**: run the session audit on a fixture with a 500 response and a console error and
check that at least one valid finding is produced.

**Acceptance Scenarios**:

1. **Given** an MCP client, **When** it lists tools, **Then** the session tools are present and
   responses are paginated and masked.
2. **Given** a session with a failing request, **When** the audit runs, **Then** a finding is recorded
   with a reference to the session, step and request.

---

### User Story 4 - Keep everything local and safe by default (Priority: P1)

A security-conscious team installs the recorder knowing nothing leaves the machine. Sensitive
inputs are masked at the source, recording only happens on allowlisted domains and the local daemon
rejects requests from web pages.

**Why this priority**: trust is a precondition for using a recorder on real applications.

**Independent Test**: record on a page with a password field and check that no output contains the
typed value; call the daemon with a wrong token or origin and check the rejection.

**Acceptance Scenarios**:

1. **Given** a password input, **When** the user types, **Then** the step stores `<masked>` and no
   artifact contains the value.
2. **Given** a domain outside the allowlist, **When** the user starts recording, **Then** nothing is
   recorded and the user is told why.
3. **Given** a request to the daemon with a missing token, a wrong origin or a non-loopback host,
   **When** it arrives, **Then** it is rejected without side effects.

---

### User Story 5 - Edit, group and run recordings (Priority: P3)

A team edits recorded steps in a local UI, groups sessions into suites, runs them in CI and reads a
dashboard, matching the management features of qa-recorder.com while staying local-first.

**Why this priority**: parity feature; valuable only after the recorder and the bridge exist.

**Independent Test**: edit a step in the UI and check that `steps.json` and the regenerated test
change accordingly.

**Acceptance Scenarios**:

1. **Given** a suite with one session, **When** the user runs it, **Then** a valid execution record is
   written and the dashboard lists it.

---

### Edge Cases

- The MV3 service worker is stopped after 30 seconds idle during a long recording: state must
  survive and the recording must continue.
- `tabCapture` is unavailable or refused: steps, console and network are still recorded and the
  video is marked absent.
- A page replaces `window.fetch` after the wrapper is installed: the gap is documented per capture
  mode.
- Iframes, shadow DOM and cross-origin frames: steps record the frame path; coverage limits are
  documented.
- The daemon is not running: the extension falls back to ZIP export and tells the user.
- A recording grows very large: video is referenced, not embedded; HAR bodies are truncated.
- A session written by a newer schema version: validation fails with a clear version message.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: The system MUST record clicks, input changes, relevant key presses and navigations in
  the user's real Chrome, including iframes.
- **FR-002**: The system MUST store each step with a ranked list of selectors, the accessible role
  and name, a timestamp and, when video exists, the video offset.
- **FR-003**: The system MUST capture console events and network requests, and correlate each with
  the step during which it happened.
- **FR-004**: The system MUST use a MAIN-world wrapper for network/console capture by default;
  `chrome.debugger` MUST only be an explicit opt-in deep mode (ADR 0001).
- **FR-005**: The system MUST mask sensitive input values and redact sensitive headers, cookies and
  query parameters at the source, before anything is stored.
- **FR-006**: The system MUST record only on domains approved by the user (allowlist) and MUST show a
  visible recording indicator.
- **FR-007**: The system MUST persist sessions in the versioned format `qa-squad/session/1`
  ([002-session-format](../002-session-format/spec.md)) and MUST validate them on import.
- **FR-008**: The system MUST export a session as a ZIP with `SHA256SUMS` and import it
  idempotently.
- **FR-009**: The system MUST convert a session step into a bug record in the existing bug model,
  with evidence references.
- **FR-010**: The system MUST generate an automated test from a session, starting with Playwright,
  then Gherkin, Cypress, Selenium and Robot Framework (roadmap decision 5).
- **FR-011**: The system MUST expose recorded sessions to agents through MCP tools with pagination
  and masking.
- **FR-012**: The bridge between the extension and the machine MUST use a loopback-only HTTP daemon
  with token, Origin and Host checks, with ZIP export as fallback (ADR 0002).
- **FR-013**: The system MUST NOT add runtime dependencies: Python standard library for the CLI,
  daemon and MCP server, and plain JavaScript without a build step for the extension (ADR 0004).
- **FR-014**: The system MUST keep all repository content in English and keep the existing test suite
  and package validation green in every phase.
- **FR-015**: Any data path that leaves the machine (cloud execution, issue trackers) MUST be
  opt-in, explicit and documented.
- **FR-016**: The system SHOULD record video as an optional feature in Phase 1 (ADR 0007).

### Key Entities

- **Session**: one recorded browsing session; a folder holding `meta.json`, `steps.json`,
  `network.har`, `console.jsonl`, optional video and frames, and `SHA256SUMS`.
- **Step**: one user action or navigation with selectors, accessible role/name, timestamp, video
  offset and optional assertions.
- **Assertion**: an expectation attached to a step (text, URL, element visibility, title), created
  by the user, automatically, or proposed by an agent (unconfirmed until accepted).
- **Console entry**: one console, error or unhandled-rejection event with its step reference.
- **Network entry**: one HAR 1.2 entry plus the `_qa` extension fields for step and video offset.
- **Suite** (Phase 3): a named group of sessions and generated tests with run history.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: A user can go from an exported session to a bug report with console, network and step
  evidence in under 5 minutes, without a daemon or a UI.
- **SC-002**: 100% of fixture sessions pass schema validation and 100% of deliberately invalid
  fixtures are rejected with the field path in the message.
- **SC-003**: Zero secret values from the secrets fixture appear in any generated artifact, MCP
  response or exported ZIP.
- **SC-004**: The generated Playwright test for the example application passes on the first run.
- **SC-005**: The daemon rejects 100% of the negative-case requests (no token, wrong Origin, wrong
  Host, traversal, oversize body).
- **SC-006**: Adding the feature adds zero runtime dependencies to the npm package and the CI matrix
  (Python 3.9, 3.11, 3.12) stays green.

## Assumptions

- The primary browser is Chrome (or a Chromium derivative that supports MV3 `tabCapture` and
  `offscreen`).
- Users install the extension through "Load unpacked" until the project decides to publish to the
  Chrome Web Store (ADR 0005).
- The recorded applications are ones the user is authorized to test.
- Python 3.9 or newer and Node 18 or newer are available, as already required by the repo.
- Cloud execution, hosted SaaS, multi-user membership and billing are out of scope.
- Phase numbering and effort estimates follow [roadmap.md](roadmap.md); specs 003 to 006 are created
  when their phase starts.
