# qa-squad evolution plan: from agent plugin to session recorder

Date: 2026-12-15. Baseline: qa-squad v0.7.0 (20 agents, 29 skills, `qa-cli` in Python stdlib,
Playwright MCP). Companion documents: [spec.md](spec.md), [threat-model.md](threat-model.md),
[spike-tabcapture.md](spike-tabcapture.md), the session format spec
([002](../002-session-format/spec.md)) and the ADRs in [docs/adr](../../adr/).

Status: Phase 0 (foundation) is delivered. Phase 1 (recorder MVP) is delivered on branch
`feat/recorder-mvp` (see [spec 003](../003-recorder-extension/spec.md)). Phase 2 (AI bridge) is
implemented on `feat/recorder-ai-bridge` (see [spec 004](../004-recorder-ai-bridge/spec.md)). Phase 3
is split into three slices (see [spec 005](../005-recorder-suites-and-runs/spec.md)): 3a suites, `run`
and the CI template are implemented on `feat/recorder-suites-run`; 3b (local UI, manual cases) is
implemented on `feat/recorder-local-ui` (see [spec 006](../006-recorder-local-ui-and-manual-cases/spec.md));
3c (dashboard and AI skills) is specified and not started. Phase 4 is planned and not started.

Note on numbering: an earlier draft of this plan numbered the specs `001-session-format`,
`002-recorder-extension`, and so on. The final numbering is: 001 recorder roadmap, 002 session
format, 003 recorder extension, 004 daemon and MCP, 005 multi-framework codegen, 006 local UI and
suites. Specs 004 to 006 stay as skeletons until their phase starts.

---

## 1. Executive summary

- qa-recorder.com is a SaaS: it records a flow in Chrome, generates tests (Playwright, Cypress,
  Selenium, Robot, Gherkin), runs them (including on BrowserStack) and reports. It does not capture
  console, network/HAR or a session video, and it does not expose an MCP server (see the research
  notes in section 10).
- qa-squad today does not capture the real browser of the user. It only drives a managed Chromium
  through Playwright MCP, and it has no recorded-session format.
- Thesis: record ONE session in the real browser and, from it, produce at the same time (a) a bug
  report with complete evidence (video + console + HAR), (b) an automated scenario/test and (c)
  audits by the 20 agents over the recorded evidence. Everything local-first and consumable by an
  agent through MCP.
- Target architecture: MV3 extension `qa-squad-recorder`, then a local daemon on 127.0.0.1 with a
  token, then `sessions/<id>/` (versioned JSON Schema), then `qa-cli session ...` plus an MCP stdio
  server, then the existing skills and agents.
- Roadmap in 5 phases (0 foundation, 1 recorder MVP, 2 AI bridge, 3 qa-recorder parity, 4 beyond).
  Phase 1 already delivers value that qa-recorder does not have (evidence plus bug report).
- Preserve the repo rules: zero runtime dependencies (Python stdlib, extension without a build
  step), English-only content, a green `tests/run_tests.py`, correct `validate_package.py` counts.
- Open decisions (section 7) all have a chosen default, recorded in the ADRs as "Accepted
  (recommended default, revisable)".

---

## 2. Parity matrix

Phase legend: F0..F4 as in section 4. Priority: P0 = blocks the thesis; P1 = expected parity;
P2 = desirable.

### 2.1 qa-recorder.com features (only what the research found)

| qa-recorder.com feature | qa-squad today | Gap | Target phase | Priority |
|---|---|---|---|---|
| Chrome extension records clicks, typing, navigation | No extension; Playwright MCP on managed Chromium | MV3 extension plus content script | F1 | P0 |
| Real-time steps | `trace[]` of the goal file (role + name, agent runs only) | Live step list in the popup/side panel | F1 | P0 |
| Automatic assertions (text, URL, element) | Frozen oracle of `qa-test-goal` (agent only) | Suggested assertions while recording plus manual marking | F1 (basic), F2 (smart) | P0 |
| Smart selectors | `getByRole`/`getByLabel` in `qa-e2e-generator` | Selector ranking at the source (data-testid > ARIA > CSS > text > XPath) keeping alternatives | F1 | P0 |
| Playwright export | `qa-generate-e2e` (goal to Playwright Test) | Generate from `steps.json` | F1 | P0 |
| Cypress / Selenium / Robot Framework / Gherkin export | Partial Gherkin (`qa_scope.py` generates scenarios per criterion); nothing else | Multi-framework generators | F2 (Gherkin, Cypress), F2-F3 (Selenium, Robot) | P1 (Gherkin/Cypress), P2 (Selenium/Robot) |
| Visual Flow Builder (drag-and-drop, conditionals, loops, validations) | Nothing | Step editor; conditionals/loops later | F3 (editor), F4 (conditionals/loops) | P1 / P2 |
| No-code Test Builder | Nothing | Same local editor | F3 | P1 |
| Manual cases (steps + expected result) | `qa-test-scenarios` imports/generates scenarios in Markdown/JSON | `manual_case` model linked to a session | F3 | P1 |
| BDD/Gherkin | `qa_scope.py` (criteria to Gherkin) | Gherkin generated from a session | F2 | P1 |
| E2E execution | Interactive Playwright MCP; no suite runner | `qa-cli run` over generated tests | F3 | P1 |
| BrowserStack cloud execution (3000+ combinations) | Nothing | Opt-in config (Playwright SDK); data leaves the machine | F3 (optional) | P2 |
| Execution history with video/screenshot | `docs/qa/executions/<id>/` plus evidence (1280x720 12 fps video) | Link executions to suites/sessions and list them | F3 | P1 |
| Generic CI/CD | `ci-cd-integration` (global skill, not in this repo) | Generated GitHub Actions template | F3 | P1 |
| AI: description, test generation, bug analysis/improvement | Agents plus `qa-bugs` | MCP tools plus skill `qa-from-recording` | F1-F2 | P0 |
| AI: flaky detection | `qa-retest` (bug re-execution) | Re-run N times plus statistics | F3 | P1 |
| AI: suggest tests | `qa-check-coverage`, `qa-gap-analysis` | Suggest tests from gaps plus session | F3 | P1 |
| AI: summarize results | `qa-final-report` / report-writer | Per-suite-run summary | F3 | P1 |
| AI: verify requirements / find exceptions | `qa_scope.py` (criteria), `qa-test-resilience` | Cross a session with scope criteria | F3-F4 | P2 |
| Reports: dashboards and execution PDF | `qa_artifact_report.py` (HTML/PDF A4, i18n, SHA256SUMS) | Local dashboard of suites/runs; session section in the report | F3 | P1 |
| Test pyramid | Nothing | Dashboard metric (per test type) | F3 | P2 |
| Projects, suites, members | `.qa/` per repo; no multi-user | Projects/suites as folders; members out of scope (local-first) | F3 (projects/suites), not planned (members) | P1 / n.a. |
| Faker.js test data | `test-data-management` (global skill) | Faker placeholders in steps and generated code | F2 | P1 |
| Integrations: Jira, GitHub Sync (qa-recorder: "coming soon") | Atlassian/gh plugins available to the user, nothing in the repo | Export a bug to Jira/GitHub Issues | F4 | P2 |
| Multi-tenant SaaS, plans, trial | Not applicable | Not planned; local/open source MIT model | n.a. | n.a. |

### 2.2 Features qa-squad will have that qa-recorder does NOT have

| Differentiating feature | Today | Phase | Priority |
|---|---|---|---|
| Recorded session video (tabCapture, WebM) | Only the Playwright MCP video | F1 | P0 |
| Console (errors, warnings, stack) correlated per step | Playwright MCP console in goals | F1 | P0 |
| Network/HAR with step-to-request correlation | Summarized network in `last_run` | F1 (wrapper), F4 (deep CDP) | P0 |
| MCP bridge for agents (`list_sessions`, `get_steps`, `get_network`, ...) | Nothing | F2 | P0 |
| Masking at the source (inputs, headers, domain allowlist) | Masking only in the report (`qa_artifact_report.py`) | F1 | P0 |
| 20 audit agents running over the session (security, API, performance, accessibility, data, ...) | Agents only with a live browser | F2 | P0 |
| Bug report with ready evidence (`qa-cli bug-report` from a session step) | Manual `qa-cli bug-report` | F1 | P0 |
| Local-first, no upload, MIT, no "AI coin" quota | Already local | ongoing | P0 |
| DOM replay (rrweb) and annotation | Nothing | F4 | P2 |
| Deep CDP mode (response bodies, cookies, WebSocket) | Playwright MCP `--caps=devtools` | F4 | P2 |
| Evidence integrity (SHA256SUMS, versioned manifest) | Already exists for executions | F1 (extend to sessions) | P1 |

---

## 3. Target architecture

### 3.1 Diagram

```
 User browser (Chrome)                            Local machine (127.0.0.1)
+-----------------------------------+        +-----------------------------------------+
| qa-squad-recorder (MV3)           |        | qa-cli daemon (Python stdlib)           |
|  popup / side panel (minimal UI)  |  HTTP  |  POST /v1/sessions  (token + Origin)    |
|  service worker (state in         | -----> |  PUT  /v1/sessions/<id>/chunks/video    |
|     storage.session + IndexedDB)  | 127.0. |  writes sessions/<id>/ (atomic writes)  |
|  offscreen doc (tabCapture +      |  0.1   |  validates against the JSON Schema      |
|     MediaRecorder -> WebM chunks) |  :PORT |  serves local UI (F3) at /ui            |
|  content script (all_frames):     |        +-------------------+---------------------+
|     steps, selectors, masking     |                            | reads/writes
|  MAIN world script: wrapper of    |   fallback                 v
|     fetch/XHR/console (-> HAR/    |  ZIP export     .qa/sessions/<id>/
|     jsonl)                        | ------------->  (+ docs/qa/sessions/<id>/ publishable)
|  [F4] chrome.debugger (CDP mode)  |  qa-cli session import     |
+-----------------------------------+                            v
        +------------------------------+-------------------------------------+
        | qa-cli session ...           | MCP stdio server (qa_mcp.py)        |
        |  import/validate/list/show   |  list_sessions, get_session,        |
        |  to-bug, gen, mask-check     |  get_steps, get_network, get_console|
        |  run (F3), dashboard (F3)    |  get_frames, create_bug, gen_test   |
        +--------------+---------------+--------------+----------------------+
                       v                              v
   skills: qa-from-recording, qa-session-audit,   agents (the 20 + qa-session-analyst):
   qa-generate-e2e (multi-framework), qa-bugs,    e2e-generator, report-writer, api/security/
   qa-retest, qa-flaky-detect, qa-suggest-tests   performance/accessibility in "session-evidence mode"
                       v
   outputs: bug.json + BUG-REPORT.md, tests (Playwright/Cypress/...), Gherkin, HTML/PDF report
```

### 3.2 Components

1. **Extension `qa-squad-recorder` (MV3)**, directory `extension/` at the repo root (outside
   `plugins/`, which is what Claude Code installs). Plain JS with ES modules, no bundler, no npm
   runtime dependencies (keeps "zero deps"). Tests with `node --test` (already used by the repo).
   Minimal permissions: `activeTab`, `storage`, `tabCapture`, `offscreen`, `scripting`;
   `webRequest` and `debugger` only in opt-in mode; host permissions through
   `optional_host_permissions` per domain allowlist.
2. **Local daemon**: `qa-cli daemon start|stop|status|key` (Python `http.server` /
   `ThreadingHTTPServer`). Binds only to 127.0.0.1, HMAC-signed requests and replies (ADR 0008;
   originally a Bearer token), `Origin` check
   (`chrome-extension://<fixed id>`) and `Host` check (anti DNS rebinding), size limit, paths
   confined to the sessions directory.
3. **Format `sessions/<id>/`** (spec 002, schema `qa-squad/session/1`):
   - `meta.json` (id, title, start URL, UA, viewport, start/end, extension version, masking
     applied, redaction count, allowlist used)
   - `steps.json` (superset of the DevTools Recorder format: `type`, `selectors[][]`, `url`,
     `value`, plus `ts`, `role`, `name`, `frame`, `video_offset_ms`, `assertions[]`,
     `value_template` for Faker)
   - `network.har` (HAR 1.2, extra fields prefixed `_qa` for the video offset and the related step)
   - `console.jsonl` (one line per event: `ts`, `level`, `text`, `stack`, `url`, `step_ref`)
   - `video.webm` (optional), `frames/` (per-step screenshots, optional), `rrweb.json` (F4)
   - `report.md` (generated), `SHA256SUMS`
   - Test conversion lives in the target project's `tests/`, not inside the session.
4. **MCP stdio server** `plugins/qa-squad/bin/qa_mcp.py` (Python stdlib, JSON-RPC over stdio),
   registered in `plugins/qa-squad/.mcp.json` next to the Playwright MCP. It reads straight from
   disk and does not require the daemon to be running.
5. **New `qa-cli` commands**:
   - `session import <zip|dir>`, `session validate <id>`, `session list`, `session show <id>`,
     `session steps <id>`, `session mask-check <id>` (rescans for secrets),
     `session to-bug <id> --step N`, `session gen <id> --framework playwright|cypress|selenium|robot|gherkin`,
     `session export <id>` (ZIP)
   - `daemon start|stop|status|token`
   - F3: `suite create|add|list`, `run <suite>`, `dashboard`, `ci-template github`
   - `init --mode session` (new mode in `run-state` so the hooks do not demand coverage during
     manual recording; removes the `init` + `finish --force` workaround).
6. **New skills and agents** (final counts updated per PR, see section 8):
   - Skills: `qa-from-recording` (F1), `qa-session-audit` (F2), `qa-flaky-detect` (F3),
     `qa-suggest-tests` (F3), `qa-summarize-run` (F3). `qa-generate-e2e` gains a `--framework`
     parameter instead of a new skill.
   - Agent: `qa-session-analyst` (F2) analyzes console/HAR/steps and dispatches the existing
     specialists in "session-evidence mode" (reading recorded HAR/console instead of a live browser).
   - Existing agents get a "when input is a session" section instead of duplication.
7. **Optional local UI** (F3): vanilla static SPA served by the daemon at
   `http://127.0.0.1:PORT/ui` (token in the opening URL; then a `SameSite=Strict` cookie). Step
   editor, manual cases, suite/run dashboard. The extension keeps only recording control
   (popup/side panel).

---

## 4. Phased roadmap

Effort: S = up to 1 week, M = 2-3 weeks, L = 4+ weeks (part-time work of one person). Each phase
is one or more `feat/*` PRs into `develop` and closes with a release (suggested: F1 = 0.8.0,
F2 = 0.9.0, F3 = 1.0.0).

### Phase 0: Foundation (effort S)

Goal: decide before coding; do not accumulate format debt.

Deliverables:
- Spec-kit in the repo: `specify init --here --integration claude --force --ignore-agent-tools --script sh`;
  specs under `docs/specs/` (see the numbering note at the top); `.rtk/` in `.gitignore`.
- `docs/schemas/session-1.schema.json` (JSON Schema draft 2020-12) for `meta.json`, `steps.json`
  and a `console.jsonl` line; the HAR is checked only on the fields used. Fixture
  `tests/fixtures/sessions/sample-login/` (complete synthetic session, no real video).
- `docs/adr/0001-network-capture-wrapper-vs-debugger.md`: MAIN-world wrapper as the default (no
  yellow bar, but no bodies for non-fetch/XHR resources and no WebSocket) vs `chrome.debugger`
  (full CDP, debugging bar, conflicts with open DevTools). A 1-day spike measuring coverage on 3
  apps is still pending (measurements get appended to the ADR).
- `docs/adr/0002-extension-bridge-http-vs-native-messaging.md`: HTTP 127.0.0.1 + token (trivial
  install, any host) vs Native Messaging (no TCP port, but needs a per-OS host manifest and a fixed
  extension ID; 1 MB limit host to extension). Recommendation: HTTP in the MVP, Native Messaging
  re-evaluated before the Web Store.
- `docs/adr/0003-extension-in-monorepo.md` and `0004-no-build-step.md` (structure decisions), plus
  ADRs 0005-0007 for the remaining open decisions (section 7).
- Short threat model ([threat-model.md](threat-model.md)): daemon, extension, recorded data.
- tabCapture spike ([spike-tabcapture.md](spike-tabcapture.md), code in `spikes/tabcapture/`).

Acceptance criteria:
- `python3 tests/run_tests.py` is green with the new `tests/test_session_schema.py` validating the
  fixture against the schema (minimal stdlib validator; the later `qa-cli session validate` covers
  types, enums and required fields; no `jsonschema` dependency is added).
- ADRs 0001 and 0002 are "Accepted" (the spike numbers are attached when measured).
- An invalid fixture (missing required field) is rejected with a message that points at the field
  path.

Dependencies: none. Blocks F1.

### Phase 1: Recorder MVP (effort L)

Goal: record a real session in the user's Chrome and turn it into a bug report + scenario +
Playwright test, without a daemon (through ZIP).

Deliverables:
- `extension/manifest.json` (MV3, fixed `key` for a stable ID),
  `extension/src/{background.js, offscreen.js, content.js, main-world.js, popup.html/js, lib/selectors.js, lib/mask.js, lib/har.js}`,
  `extension/_locales/{en,pt_BR}`.
  - Step recording: click, change/input, relevant keyDown (Enter/Tab/Escape), navigate, optional
    scroll; frames/iframes; live list in the popup.
  - Ranked selectors with recorded alternatives (`data-testid` > ARIA role+name > stable CSS >
    text > XPath), keeping the accessible `role` and `name` (aligned with the `trace[]` of
    `qa-test-goal`).
  - Assertions: "assert text/URL/element visible" button in the popup plus automatic suggestion
    after navigation (URL) and after actions that change visible text.
  - Video: `chrome.tabCapture.getMediaStreamId` in the service worker + offscreen document
    (`USER_MEDIA`) + `MediaRecorder` WebM with `timeslice`; chunks persisted in IndexedDB (the SW
    dies after 30 s idle: state in `storage.session`/IndexedDB). `video_offset_ms` per step.
  - Console + network through a MAIN-world wrapper (fetch, XHR, `console.*`, `window.onerror`,
    `unhandledrejection`) into `console.jsonl` and `network.har`.
  - Masking at the source: `input[type=password]` and sensitive `autocomplete` fields never record
    a value (`<masked>`), redaction of `Authorization`, `Cookie`, `Set-Cookie`, `X-API-Key` and
    similar in the HAR, a visible recording indicator, a domain allowlist (records only on approved
    domains).
  - Export `qa-session-<id>.zip` with `SHA256SUMS`.
- `plugins/qa-squad/bin/qa_session.py` (module imported by `qa-cli`): `qa-cli session import`,
  `validate`, `list`, `show`, `steps`, `mask-check`, `to-bug`. Atomic writes, like the rest of
  `qa-cli`.
- `init --mode session` in `qa-cli` (the `Stop`/`PreToolUse` hooks respect the mode).
- Skill `plugins/qa-squad/skills/qa-from-recording/SKILL.md`: input = session id; steps: validate,
  `mask-check`, summarize the timeline, locate steps with a console error or HTTP >= 400, create a
  Finding + `bug-report` with evidence (step screenshot, console excerpt, related requests, video
  reference with offset), generate a scenario (`qa-test-scenarios` format) and call
  `qa-e2e-generator` for the Playwright test (`getByRole`/`getByLabel` from `role`+`name`).
- Documentation: `docs/recorder.md` (install through "Load unpacked", record, export, import),
  update `docs/architecture.md`, `docs/skills.md`, README, CHANGELOG.
- `package.json` `files` includes `extension`; `qasquad install-extension` (new installer
  subcommand) copies/points to `extension/` and prints the path for "Load unpacked". Test in
  `tests/npm-package.test.js`.

Acceptance criteria (testable):
- `qa-cli session import tests/fixtures/sessions/sample-login.zip` creates `.qa/sessions/<id>/`,
  `session validate` returns 0; re-importing the same ZIP is idempotent.
- `session mask-check` fails (exit != 0) on a fixture with an unredacted `Authorization: Bearer abc`
  and passes on the clean fixture (test in `tests/test_session.py`).
- `qa-cli session to-bug <id> --step 4` creates a valid `docs/qa/bugs/BUG-*/bug.json` under the
  existing model, with `evidence[]` pointing at the screenshot, console excerpt and requests;
  `validate_package.py` and `test_qa_cli.py` keep passing.
- Hooks: with `init --mode session`, `Stop` does not block on coverage (extension of
  `tests/test_hooks.py`).
- Documented manual test (checklist in `docs/recorder.md`): record login + simple CRUD on an
  example app in `examples/`, the exported ZIP imports without error; the video opens in Chrome;
  steps replay through the generated Playwright test (`npx playwright test` passes on the example
  app).
- Node unit tests (`node --test extension/tests/`): selector ranking, masking (no `password` value
  in any output), header redaction, conversion to a valid HAR 1.2.
- The extension records nothing outside the allowlisted domains (unit test on the domain gate).

Dependencies: F0. Effort L (extension + video in SW/offscreen is the riskiest part: start with the
spike).

### Phase 2: AI bridge (effort M-L)

Goal: remove the manual ZIP step, give agents direct access to the session and generate tests in
several frameworks.

Deliverables:
- `qa-cli daemon start|stop|status|key` (127.0.0.1, random 256-bit signing key in
  `~/.config/qa-squad/daemon.json` mode 0600, pairing through a short code pasted in the extension
  options page, `Origin` + `Host` checked, maximum `Content-Length`, chunked video upload). The
  extension gains a "send to daemon" mode with automatic fallback to ZIP when the daemon is down.
- `plugins/qa-squad/bin/qa_mcp.py` + entry in `plugins/qa-squad/.mcp.json`: tools `list_sessions`,
  `get_session`, `get_steps`, `get_network` (filters: status, domain, step), `get_console` (level
  filter), `get_frames`, `create_bug_from_session`, `generate_test`. Responses are truncated with
  pagination (avoids blowing up the agent context) and always masked.
- Multi-framework generation: `plugins/qa-squad/bin/qa_codegen.py` (deterministic template
  generators) + `qa-cli session gen <id> --framework ...`; skill `qa-generate-e2e` and agent
  `qa-e2e-generator` accept a session and a framework. Order: Playwright (reviewed), Gherkin,
  Cypress, then Selenium (Python) and Robot Framework.
- Smart assertions: an agent proposes assertions from DOM/text diffs between steps, from requests
  (status/JSON shape) and from a clean console; marked `source: "ai"` and `confirmed: false` until
  the human accepts.
- Faker: placeholders `{{faker.internet.email}}` in `value_template`; Playwright uses
  `@faker-js/faker` (a dependency of the TARGET PROJECT, listed in the generated test header, not
  of qa-squad), Robot uses FakerLibrary, Gherkin uses example tables.
- Agent `qa-session-analyst` + skill `qa-session-audit`: dispatches `qa-api-tester`,
  `qa-security-authorization-tester`, `qa-performance-auditor`, `qa-error-resilience-tester`,
  `qa-data-integrity-tester` and `qa-accessibility-auditor` over recorded HAR/console/steps,
  producing Findings in the existing format. Update `agents/*.md` with the "session-evidence mode"
  section.

Acceptance criteria:
- With the daemon on, the extension sends a session and `qa-cli session list` shows the id without
  manual import; with the daemon off, the fallback produces a ZIP and the UI warns.
- Daemon security test (`tests/test_daemon.py`): request without a valid signature returns 401; a valid signature with
  wrong `Origin` returns 403; `Host` other than 127.0.0.1/localhost returns 403; path traversal
  (`../`) returns 400; body above the limit returns 413; bind refuses 0.0.0.0.
- MCP test (`tests/test_mcp.py`): `initialize` handshake + `tools/list` return the 8 tools;
  `get_network` with `status>=400` on the fixture returns only the expected requests; no response
  contains the fixture secret value.
- `session gen sample-login --framework X` produces a syntactically valid file for each X
  (verified with `python -m py_compile` for Selenium/Robot keywords where applicable, `node --check`
  for Cypress/Playwright, and a minimal Gherkin parser in a test); the generated Playwright test
  passes on the example app.
- Skill `qa-session-audit` on a fixture with a 500 request + console error produces at least 1
  Finding valid for `qa-cli finding`.
- `validate_package.py` with new agent/skill counts in README/docs.

Dependencies: F1. Effort M-L.

### Phase 3: qa-recorder parity (effort L)

Goal: cover what qa-recorder offers in editing, management, execution and reports, while staying
local-first.

Deliverables:
- Local UI (`qa-cli ui`, served by the daemon): step editor (reorder, pick a selector among the
  recorded alternatives, insert an assertion, parametrize with Faker), timeline view with video
  synchronized to the step, manual cases (`manual_case.json`: steps + expected result, linked to a
  session).
- Projects/suites: `.qa/suites/<slug>.json` (list of sessions/generated tests, tags),
  `qa-cli suite create|add|list`.
- Execution: `qa-cli run <suite>` runs the generated tests (local Playwright Test, JSON reporter to
  the existing Result/Finding, video/trace per execution in `docs/qa/executions/<id>/`);
  `qa-cli ci-template github` generates `.github/workflows/qa-squad-e2e.yml` in the target project;
  BrowserStack opt-in through the Playwright SDK config file, with an explicit warning that data
  leaves the machine.
- Reports: `qa-cli dashboard` generates static HTML (suites, history, failure rate, flaky, test
  pyramid by type) reusing the i18n and masking of `qa_artifact_report.py`; execution PDF through
  the current pipeline. Video/HAR stay as referenced files (the 12 MB artifact budget is honored).
- AI: skills `qa-flaky-detect` (re-runs N times, classifies flaky/real/environment, uses
  `qa-retest`), `qa-suggest-tests` (gaps from `qa-gap-analysis`/`qa-coverage-matrix` + sessions to
  new scenarios), `qa-summarize-run` (suite run summary through `qa-report-writer`).

Acceptance criteria:
- `qa-cli suite create smoke && qa-cli suite add smoke <session>` and `qa-cli run smoke` return
  exit 0 on the example app and write a valid `execution.json` (`qa-squad/manifest/1`).
- Editing a step in the UI changes `steps.json` and the regenerated test reflects the change (e2e
  test of the editor itself with Playwright MCP, `tests/e2e/`).
- `qa-flaky-detect` on a fixture with an intermittent test (controlled seed) labels `flaky` in at
  least 4 of 5 disagreeing re-runs and `stable` on the deterministic fixture.
- The dashboard opens offline (`file://`) with no external assets (a test searches resources for
  `http://`/`https://`).
- The generated workflow passes `actionlint` (if available) or at minimum is valid YAML and runs on
  this repo's CI against the example app.

Dependencies: F2. Effort L.

### Phase 4: Beyond (effort L, independent items)

Deliverables (each is its own spec and enters only if demand justifies it):
- rrweb: `rrweb.json` with DOM replay; `maskAllInputs` and `blockClass` masking; local viewer.
- Annotation: draw/mark while recording, per-step comments, "mark bug here" shortcut.
- Deep CDP mode through `chrome.debugger` (opt-in, per tab): full HAR with bodies, WebSocket,
  cookies; the yellow bar is documented.
- Conditionals/loops in the flow editor (equivalent to the qa-recorder Flow Builder).
- Integrations: Jira (Atlassian MCP), Azure DevOps (MCP already available to the user), GitHub
  Issues (`gh`): create an issue from `bug.json` with attachments.
- Distribution: Chrome Web Store (privacy policy, "Limited Use", permission justification) and/or an
  optional hosted SaaS. Only after F3 is stable and after a maintainer decision.

Acceptance criteria per item: defined in the respective spec; minimum = automated test + docs +
CHANGELOG.

---

## 5. Privacy and security

Principle: nothing leaves the machine by default. Any outbound path (BrowserStack, Jira, SaaS) is
opt-in, explicit and documented.

- **Input masking at the source**: values of `type=password`, fields with a credential/card
  `autocomplete` and elements marked `data-qa-mask` never enter `steps.json` or the video offset;
  `<masked>` takes their place. Extra default detection (national IDs, optional e-mail, JWT) reuses
  the rules of `qa_artifact_report.py` (extract into a shared module `qa_redact.py` for CLI and
  report). The video captures the screen: warn and offer "pause video recording" on sensitive
  screens; pixel masking stays a documented accepted risk (rrweb/blockClass in F4 mitigates).
- **HAR**: redaction of `Authorization`, `Cookie`, `Set-Cookie`, `Proxy-Authorization`,
  `X-API-Key`, `X-Auth-*`, and query parameters such as `token`/`key`/`signature`; request/response
  bodies only on allowlisted domains and truncated (configurable limit); JSON fields named
  `password|token|secret|authorization` masked.
- **Domain allowlist**: recording is disabled outside the list; host permissions are requested per
  domain through `optional_host_permissions` (not `<all_urls>`).
- **Recording indicator**: active badge/icon plus a discreet, non-persistent injected banner while
  recording.
- **Daemon**: 127.0.0.1 only; random 256-bit signing key (never sent), file mode 0600, constant-time comparison, signed requests and replies; fixed
  extension `Origin` (stable ID through the `key`), validated `Host` (anti DNS rebinding),
  restricted CORS, no arbitrary file listing endpoint, confined paths, size limits, token rotation
  (`qa-cli daemon key --rotate`), `Cache-Control: no-store`.
- **Minimal manifest permissions**: `activeTab`, `storage`, `tabCapture`, `offscreen`, `scripting`;
  `webRequest` and `debugger` only when the matching mode is enabled (`optional_permissions`); no
  broad `tabs`, no `cookies`, no fixed `<all_urls>`; default MV3 CSP (no `unsafe-eval`, no remote
  code).
- **Existing hooks**: `protect-secrets.py` keeps applying; add a `session mask-check` verification
  before `session to-bug`/export (fail closed).
- **Retention**: `qa-cli session prune --older-than 30d` (F2); sessions never reach `docs/qa/`
  (publishable) without passing `mask-check`.
- **Supply chain**: extension without npm runtime dependencies; release with `SHA256SUMS` of the
  extension ZIP; npm publish already uses `--provenance`.
- **Web Store (if F4)**: privacy policy, data collection declaration, per-permission justification,
  "Limited Use".

---

## 6. Risks and mitigations

| Risk | Prob. | Impact | Mitigation |
|---|---|---|---|
| MV3 service worker dies (30 s idle) and loses the recording | High | High | State in `storage.session` + IndexedDB; keepalive via an open port from the offscreen document; manual test of a recording longer than 5 min in the F1 criteria |
| `tabCapture` needs a user gesture and has restrictions (active tab, one stream per tab) | Medium | Medium | Always start from a popup click; document the limitation; video is optional (steps + console + HAR work without it); spike in `spikes/tabcapture/` |
| MAIN-world wrapper does not see static resources, WebSocket, or every body; the app may replace `fetch` later | Medium | Medium | ADR 0001; opt-in `webRequest` for metadata; CDP mode in F4; document coverage per mode |
| Secret leak in video/HAR/steps | Medium | Critical | Masking at the source, fail-closed `mask-check`, allowlist, recording warning; test with a secrets fixture; never publish a session without passing the gate |
| Local daemon attacked by a web page (CSRF/DNS rebinding) | Low | High | Signed requests + Origin + Host + restricted CORS; negative tests in `tests/test_daemon.py`; loopback-only bind |
| Fragile selectors produce flaky tests | High | Medium | Ranking with alternatives, `role+name`, use `data-testid` when present; `qa-flaky-detect` (F3); the existing "graduation after 3 PASS" criterion |
| Size explosion (video/HAR) and the 12 MB report budget | Medium | Medium | Reference evidence instead of embedding; HAR compression (gzip); body limit; video 1280x720 12-15 fps; `session prune` |
| Breaking the "zero deps / stdlib" rule | Medium | Medium | Python stdlib in daemon/MCP; JS without a bundler; own schema validator; ADR 0004 |
| Scope creep (Flow Builder, SaaS, members) and F1 never closes | High | High | Phases with acceptance criteria; F1 without daemon and without editing UI; explicit "not planned" list (members, plans, own cloud) |
| qa-recorder claims are imprecise (for example Selenium/Robot only inferred; the terms only cite Cypress/Playwright) | Medium | Low | Selenium/Robot at P2; do not claim parity where the source is uncertain; review the research before F3 |
| Chrome Web Store review slow/refused for permissions | Medium | Medium | Distribute through ZIP/`Load unpacked` until F3; `optional_*` permissions; do not depend on the store |
| DevTools Recorder format changes | Low | Low | Own versioned superset (`qa-squad/session/1`) with a converter, not a direct alias |
| Maintaining the extension code with a single person | Medium | Medium | Few screens, no framework, unit tests, clear specs; review by `qa-squad` auditing its own extension |

---

## 7. Open decisions and chosen defaults

All defaults below were chosen by the maintainer's instruction to use the plan's recommended option.
They are recorded in the ADRs as "Accepted (recommended default, revisable)".

| # | Decision | Chosen default | Record |
|---|---|---|---|
| 1 | Default network/console capture | MAIN-world wrapper (no yellow bar); `chrome.debugger` as an opt-in deep mode in F4. Confirmed by the maintainer. A spike on 3 apps closes the numbers. | ADR 0001 |
| 2 | Extension to machine bridge | HTTP daemon on 127.0.0.1 + signed requests (ADR 0008) in the MVP, ZIP as fallback; re-evaluate Native Messaging only before the Web Store | ADR 0002 |
| 3 | Where the extension lives | Monorepo (`extension/` in the qa-squad repo): one release, one CI, same session schema | ADR 0003 |
| 4 | Web Store / optional SaaS | Do not publish until F3 is stable; ship a ZIP in GitHub Releases + `qasquad install-extension`. A hosted SaaS is outside the plan (it contradicts the local-first differentiator) unless the maintainer wants to monetize | ADR 0005 |
| 5 | Framework order | Playwright, Gherkin, Cypress, Selenium, Robot (Selenium/Robot at P2 because qa-recorder's evidence for them is weak) | roadmap (this table) |
| 6 | Release versioning | F1 = 0.8.0, F2 = 0.9.0, F3 = 1.0.0 (1.0 when the session schema is frozen) | roadmap (this table) |
| 7 | Editing UI | Served by the daemon (`/ui`), so imported sessions can be edited and reused outside Chrome | ADR 0006 |
| 8 | Spec-kit now | Yes: `.specify/` + `docs/specs/` from F0, no exception | done in F0 |
| 9 | Extension UI language | English strings in code, `_locales/pt_BR` for translation (needs an entry in `scripts/i18n-allowlist.txt` / the English-only gate) | roadmap (this table) |
| 10 | Video in F1 | Optional (flag), since it is the most fragile part; steps + console + HAR deliver value alone | ADR 0007 |

---

## 8. Repo conventions to follow

- **Language**: all repo content (code, comments, SKILL.md, agents, docs, specs, ADRs, commit/PR
  messages) in English; pt-BR only in `i18n.json`, generated reports and `_locales/pt_BR` (with an
  entry in `scripts/i18n-allowlist.txt`). `scripts/check_english_only.py` must cover `extension/`
  and `docs/specs/` (it already scans every tracked text extension).
- **Tests**: `python3 tests/run_tests.py` (validate_package, english-only, test_qa_cli, test_hooks,
  test_artifact_report, test_english_gate, test_session_schema) plus
  `node --test tests/npm-package.test.js`. Add `tests/test_session.py`, `tests/test_daemon.py`,
  `tests/test_mcp.py`, `tests/test_codegen.py` to the runner, and `node --test extension/tests/` to
  CI (`.github/workflows/validate.yml`, Python 3.9/3.11/3.12 kept; new code compatible with
  Python 3.9).
- **`scripts/validate_package.py`**: documented agent and skill counts must match (today 20/29).
  Each PR that creates an agent/skill updates README, `docs/agents.md`, `docs/skills.md` and any
  other doc that cites the count. Indicative targets: F1 -> 30 skills; F2 -> 21 agents, 31 skills;
  F3 -> 34 skills. Valid frontmatter, agent-to-skill references resolve, `qa-cli` prefix.
- **Extensibility**: follow `docs/extending.md` and CONTRIBUTING: domain-agnostic agents,
  procedure in skills, deterministic coverage, never weaken secret protection, a test for every
  CLI/hook change.
- **Git**: branches `feat/*`, `fix/*`, `chore/*` to `develop` to `main`; Conventional Commits
  (`feat(session): ...`, `feat(extension): ...`, `docs(adr): ...`); release `chore: release X.Y.Z`
  with CHANGELOG (Keep a Changelog) and synchronized versions in `package.json`,
  `.claude-plugin/marketplace.json`, `plugins/qa-squad/.claude-plugin/plugin.json` (and
  `extension/manifest.json` will follow). No AI-tool attribution trailers in commits or PRs
  (maintainer rule), unless the repo/CI requires otherwise.
- **Static-analysis checklist before a PR**: cognitive complexity <= 15, no regex with
  backtracking on external input (HAR/console/URLs are untrusted input), no placeholder markers in
  text, `Object.hasOwn` in JS, no empty `catch`, no `console.log` (the extension uses a leveled
  logger), no literal repeated 3 or more times, no hardcoded secret/IP (the daemon `127.0.0.1` goes
  in a named constant with a justification). After the push, check the PR quality gate; suppression
  comments are forbidden.
- **Spec-driven**: README, then SPEC, then ARCHITECTURE, then IMPL through spec-kit:
  `/speckit-specify`, `/speckit-plan`, `/speckit-tasks`, `/speckit-implement`; specs in
  `docs/specs/NNN-name/`.
- **Docs**: `docs/recorder.md`, `docs/session-format.md`, `docs/adr/`, `docs/schemas/`; update
  `docs/architecture.md`, `docs/usage.md` and the README ("Recorder" section) as phases land.
- **npm**: `package.json` `files` includes `extension` from F1; keep the installer dependency-free.
  `spikes/` and `docs/` are never shipped.
- **Dogfooding**: run qa-squad itself (`qa-test-security`, `qa-test-api`) against the daemon and the
  local UI before each phase release.

---

## 9. Next concrete steps after Phase 0

1. Implement `plugins/qa-squad/bin/qa_session.py` and the commands
   `qa-cli session import|validate|list|show|steps|mask-check|to-bug` + `init --mode session`, with
   tests, using only the fixture (does not depend on the extension). This unblocks the
   `qa-from-recording` skill and an end-to-end demo before the extension exists.
2. Run the two 1-day spikes and append the numbers to the ADRs: ADR 0001 (wrapper vs debugger,
   measured on 3 apps: one SPA, one server-rendered app, one with WebSocket) and the tabCapture +
   offscreen + `MediaRecorder` spike recording 5 minutes without loss (main technical risk of F1).
3. Open `docs/specs/003-recorder-extension/`, then create the `extension/` skeleton (MV3 manifest
   with `key`, popup, content script recording click/change/navigate, `lib/selectors.js` and
   `lib/mask.js` with `node --test` tests) and export the first importable ZIP; only then add video
   and network.

---

## 10. Research notes

### qa-recorder.com (read: home, /privacy, /terms; 2026-12-15)

- Brazilian product. "Automated Test Generation Platform". Audience: QA, developers, PMs, no code.
- Chrome extension records clicks/typing/navigation, automatic assertions (text, URL, element),
  real-time steps, smart selectors. No Web Store link, no published permissions.
- Visual Flow Builder (drag-and-drop, conditionals, loops, validations); no-code Test Builder.
- Manual cases (steps + expected); BDD/Gherkin.
- Export: Playwright, Cypress, Selenium, Robot Framework, Gherkin (the terms only cite Cypress and
  Playwright).
- Execution: E2E, BrowserStack cloud (3000+ combinations), history with video/screenshot of the
  runs. Generic CI/CD.
- AI ("AI coins", 3 per day per user): description, flaky detection, test suggestions, result
  summaries, requirement verification, exception finding, test generation, bug analysis/improvement.
- Reports: dashboards, execution PDF, test pyramid. Management: projects, suites, members.
- Test data: Faker.js. Integrations: BrowserStack; Jira and GitHub Sync ("coming soon").
- Pricing: 3-day trial; Basic R$49.90/month (2 projects, 3 members); Premium R$299/month (6/10);
  Enterprise custom.
- Privacy: SaaS, data in the cloud; no declared masking; Brazilian law.
- Does NOT have: console, network/HAR, recorded session video, DOM replay, annotation, MCP, Azure
  DevOps, Slack.

### Market summary

- Bug reporters (Jam, Marker.io, BugHerd, BugTrace): video + console + network, no test
  generation. Jam has a hosted MCP.
- Step recorders (DevTools Recorder, Playwright codegen, Katalon, Selenium IDE): generate code, no
  evidence.
- Gap = record ONE session and produce both an evidence-backed bug report AND an automated test,
  local-first, consumable by an AI agent (MCP).
- Open MIT reference: github.com/pedromorago/screen-recorder-qa.

### MV3 architecture (Chrome docs)

- Video: `tabCapture.getMediaStreamId` (SW) + offscreen `USER_MEDIA` + `MediaRecorder` WebM.
- Steps: content script with `all_frames`; selectors `data-testid` > ARIA (role+name) > CSS > text
  > XPath; never record a sensitive typed value.
- Console/network: MAIN-world wrapper pattern (fetch/XHR/console, no warning shown); deep mode
  `chrome.debugger` CDP (yellow bar, response bodies).
- The SW dies after 30 s idle: state in `storage.session`/IndexedDB.
- Privacy: rrweb `maskAllInputs`/`blockClass`; redact Authorization/Cookie in the HAR; domain
  allowlist; recording indicator.
- Web Store: slower review for broad permissions; requires a privacy policy/Limited Use.

### Bridge to the agent

Recommended: extension POST to 127.0.0.1 (token, Origin check), daemon writes `sessions/<id>/`,
MCP stdio (list_sessions, get_session, get_steps, get_network, get_console, get_frames). Fallback:
ZIP export. Alternative: Native Messaging.

### Baseline inventory (qa-squad 0.7.0, summary)

- Claude Code plugin, not an app. npm installer `@salexcarvalho/qasquad` (zero deps). 20 agents, 29
  skills, hooks (Stop coverage, PreToolUse secret protection, active only with
  `.qa/run-state.json`), `qa-cli` (Python stdlib), `.mcp.json` with only the Playwright MCP
  (managed Chromium, not the user browser).
- Reusable: Playwright MCP video/screenshots/console/network, `trace[]` of goal files,
  `qa-e2e-generator`, `qa-cli` commands, `qa_artifact_report.py` (HTML/PDF, SHA256SUMS, masking),
  `qa_scope.py`.
- Gaps: nothing captures the real browser; no recorded-session format; no extension-to-disk bridge;
  no UI; generation from a session does not exist; hooks need a session mode; the npm package
  ships only bin/.claude-plugin/plugins.
