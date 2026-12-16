# Feature Specification: recorded session format (`qa-squad/session/1`)

**Feature Branch**: `feat/recorder-foundation`

**Created**: 2026-12-15

**Status**: Draft (schema and fixture delivered in Phase 0; `qa-cli session validate` delivered in Phase 1)

**Input**: Define a versioned, tool-neutral on-disk format for one recorded browser session, so the
extension, the CLI, the MCP server, the generators and the agents all share one contract. Parent
spec: [001-recorder-roadmap](../001-recorder-roadmap/spec.md).

Machine-readable contract: [docs/schemas/session-1.schema.json](../../schemas/session-1.schema.json)
(a byte-identical copy ships with the plugin as `plugins/qa-squad/bin/templates/session-1.schema.json`,
checked by `tests/test_session_schema.py`).
Reference example: `tests/fixtures/sessions/sample-login/` (synthetic, `example.com` only, no video
binary). Automated check: `tests/test_session_schema.py`.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Exchange a session between tools (Priority: P1)

A developer of any component (extension, CLI, MCP server, code generator) reads or writes a session
folder and can rely on a documented, validated structure.

**Why this priority**: every other phase depends on this contract; freezing it late creates format
debt.

**Independent Test**: validate the fixture folder against the schema with the Phase 0 test.

**Acceptance Scenarios**:

1. **Given** the fixture folder, **When** each file is validated against its definition in the
   schema, **Then** all pass.
2. **Given** a copy of the fixture with a required field removed, **When** it is validated, **Then**
   validation fails and the message names the field path (for example `$.title`).

---

### User Story 2 - Reuse DevTools Recorder tooling (Priority: P2)

A user who already has Chrome DevTools Recorder exports can convert them to and from this format
without losing information.

**Why this priority**: lowers adoption cost and keeps the format honest about what it extends.

**Independent Test**: a DevTools Recorder step list with only standard fields passes step
validation once `ts` is added.

**Acceptance Scenarios**:

1. **Given** a step with unknown DevTools Recorder fields (`offsetX`, `assertedEvents`, ...), **When**
   it is validated, **Then** it passes and the extra fields are preserved.

---

### User Story 3 - Correlate evidence (Priority: P1)

An agent or generator can find, for any step, the console lines and network requests that happened
during it, and the video position.

**Why this priority**: correlation is what turns raw logs into bug evidence.

**Independent Test**: in the fixture, console entries and HAR entries carry a `step_ref` that is a
valid index into `steps.json`.

**Acceptance Scenarios**:

1. **Given** a console line with `step_ref: 5`, **When** a consumer looks up step 5, **Then** it
   finds the step that was active when the line was emitted.

### Edge Cases

- No video recorded: `capture.video` is `false` and every `video_offset_ms` is `null`.
- A console or network event with no active step: `step_ref` is `null`.
- A value that was masked: the step stores `<masked>` and sets `masked: true`; the original value is
  never written.
- A schema version unknown to the reader: the reader MUST refuse the session and report the version.

## Requirements *(mandatory)*

### Folder layout

```
sessions/<id>/
  meta.json        required
  steps.json       required
  network.har      required (entries may be empty)
  console.jsonl    required (file may be empty)
  video.webm       optional, referenced only; never embedded
  frames/          optional, per-step screenshots named step-<N>.jpg (or .jpeg, .png, .webp)
  rrweb.json       optional, Phase 4
  report.md        optional, generated
  manual_case.json optional, a manual test case linked to the session (spec 006)
  SHA256SUMS       required in exported ZIPs
```

`<id>` matches `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`. Generated tests are written into the target
project's own test directory, not into the session.

### Functional Requirements

- **FR-001**: `meta.json` MUST contain `schema` (`qa-squad/session/1`), `id`, `title`, `started_at`,
  `start_url`, `recorder` (`name`, `version`), `capture` (`network`, `video`), `masking`
  (`applied`, `redactions`) and `allowlist`. `ended_at`, `user_agent`, `viewport`, `capture.console`,
  `capture.frames`, `capture.rrweb` and `masking.rules` are optional. Unknown fields MUST be
  rejected.
- **FR-002**: `capture.network` MUST be one of `wrapper` (MAIN-world wrapper, default), `cdp`
  (opt-in `chrome.debugger` mode) or `none`.
- **FR-003**: `steps.json` MUST be an object with `schema`, `title` and `steps[]`. It is a superset
  of the Chrome DevTools Recorder export: unknown step fields MUST be allowed and preserved.
- **FR-004**: Every step MUST have `type` and `ts` (UTC ISO 8601). `type` is one of the DevTools
  Recorder types (`setViewport`, `navigate`, `click`, `doubleClick`, `hover`, `change`, `keyDown`,
  `keyUp`, `scroll`, `waitForElement`, `waitForExpression`, `emulateNetworkConditions`, `close`,
  `customStep`).
- **FR-005**: Steps that target an element (`click`, `doubleClick`, `hover`, `change`, `keyDown`,
  `keyUp`, `scroll`, `waitForElement`) SHOULD carry `selectors` (array of selector alternatives,
  best first, as in the DevTools Recorder), `role` and `name` (accessible role and name). The Phase
  1 `session validate` command will make this mandatory for those types.
- **FR-006**: Steps MAY carry `video_offset_ms` (integer >= 0, or `null` when there is no video),
  `frame` (array of frame indexes from the top frame), `value`, `value_template` (Faker
  placeholder, for example `{{faker.internet.email}}`), `masked`, `selector_pinned` (the editor
  pinned the first selector alternative: generators use it alone, spec 006) and `assertions[]`.
- **FR-007**: An assertion MUST have `type` (`text`, `url`, `title`, `element_visible`,
  `network_status`), `expected`, `source` (`user`, `auto`, `ai`) and `confirmed`. Assertions with
  `source: "ai"` MUST start with `confirmed: false`.
- **FR-008**: `console.jsonl` MUST contain one JSON object per line with `ts`, `level` (`debug`,
  `log`, `info`, `warn`, `error`) and `text`; it MAY contain `source` (`console`,
  `window.onerror`, `unhandledrejection`), `stack`, `url` and `step_ref` (index into `steps`, or
  `null`).
- **FR-009**: `network.har` MUST be valid HAR 1.2 for the fields used: `log.version` `1.2`,
  `log.creator`, and per entry `startedDateTime`, `time`, `request` (`method`, `url`, `headers`),
  `response` (`status`, `headers`, `content`). Extra fields prefixed `_qa` MAY be added:
  `_qa_step_ref` and `_qa_video_offset_ms`.
- **FR-010**: Values of `Authorization`, `Cookie`, `Set-Cookie`, `Proxy-Authorization`,
  `X-API-Key` and `X-Auth-*` headers MUST be written as `<redacted>`; values of masked inputs MUST
  be written as `<masked>`. A session that breaks this rule is invalid for export and bug
  conversion (enforced by `session mask-check` in Phase 1).
- **FR-011**: `SHA256SUMS` MUST list a SHA-256 digest for every other file of the exported session
  in `sha256sum` format, and consumers MUST verify it on import.
- **FR-012**: The format version is the `schema` string. Additive, backward-compatible changes keep
  version 1; any breaking change creates `qa-squad/session/2` with a documented converter. The
  version freezes at the 1.0.0 release of the plugin (roadmap decision 6).
- **FR-013**: Validation MUST be implementable with the Python standard library; the schema
  therefore uses only the keywords `$ref`, `type`, `const`, `enum`, `required`, `properties`,
  `additionalProperties`, `items`, `minItems`, `minLength`, `minimum` and `pattern`.

### Key Entities

- **Session**: the folder described above.
- **Step**: one entry of `steps.json`.
- **Assertion**: one entry of a step's `assertions`.
- **Console entry**: one line of `console.jsonl`.
- **HAR entry**: one element of `network.har` `log.entries`.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: The fixture validates with zero errors against all four definitions (`meta`, `steps`,
  `consoleEntry`, `har`).
- **SC-002**: Each negative test (missing field, wrong enum, wrong schema id, unknown field, wrong
  HAR version, negative offset) fails with a message that starts with the offending field path.
- **SC-003**: The test runs with only the Python standard library on Python 3.9, 3.11 and 3.12.
- **SC-004**: The fixture contains no real data: only `example.com` hosts, no video binary, no
  unredacted sensitive header and no unmasked password.

## Assumptions

- Timestamps use UTC ISO 8601 with a `Z` or numeric offset suffix.
- Selector strings use the DevTools Recorder prefixes (`aria/`, `xpath/`, `text/`, `pierce/`) or
  plain CSS.
- Frame indexes follow the DevTools Recorder `frame` convention.
- Recorders written in other languages can implement the contract from the schema alone.
- HAR bodies are optional and may be truncated; consumers must not assume they exist.
