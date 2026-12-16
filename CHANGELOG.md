# Changelog

All notable changes to this project will be documented here.

## [Unreleased]

### Added
- Recorder local editor and manual cases (roadmap Phase 3, slice 3b; spec
  `docs/specs/006-recorder-local-ui-and-manual-cases/`, ADR 0010):
  - `qa-cli ui` opens an offline editor served by the daemon at `/ui` (static page, no external
    asset, strict Content-Security-Policy): step list with video offset and console and request
    counts, video player that seeks to the step, reorder, choose a selector among the recorded
    alternatives, set a typed value or a Faker placeholder, insert and remove assertions, delete a
    step and see the test the generators produce from the current steps.
  - Every edit is one transaction (`qa_editor.py`): validated and mask-checked before and after,
    atomic and durable writes (fsync of files and folder), an edit journal that the next edit and the
    next daemon start use to roll back an edit a crash interrupted (stale temporary files are
    removed), `SHA256SUMS` refreshed, every file restored on any failure; `step_ref` in the
    console, the HAR and the manual case follows a moved or deleted step; values that look like
    secrets are refused.
  - Authentication keeps ADR 0008: every request and reply is signed. The page signs with a key
    derived from the daemon key, one expiry (`X-QA-UI-Expires`, 1 hour by default, 8 at most) and a
    per-run salt kept in the daemon's memory (a restart or `daemon key --rotate` revokes every key),
    passed in the address fragment, accepted on `/v1/ui/` routes only. `qa-cli ui` gets the key from
    the daemon with a signed request and verifies the reply before printing it; the browser is started
    with a private, self-deleting redirect page, so the key never appears in a command line. Writes need the page's own `Origin`; cross-site requests, foreign
    origins and path tricks are refused; session text is only ever inserted as text.
  - Manual cases: `<session>/manual_case.json` (schema `qa-squad/manual-case/1`,
    `docs/schemas/manual-case-1.schema.json`, copy in the plugin) with steps and an expected result,
    validated with the session and checksummed; `qa-cli suite show` marks sessions that have one.
  - Session schema: optional step field `selector_pinned`; the generators use the first selector
    alternative alone when it is set.
  - Tests `tests/test_editor.py`, `tests/test_ui.py`, `tests/ui-core.test.js` and the manual
    end-to-end checklist `tests/e2e/README.md`.
- Recorder suites, runs and CI template (roadmap Phase 3, slice 3a; spec
  `docs/specs/005-recorder-suites-and-runs/` covers slices 3a to 3c):
  - `qa-cli suite create|add|list|show|remove` (new `qa_suite.py`): `.qa/suites/<slug>.json`
    (schema `qa-squad/suite/1`) with recorded sessions and committed generated tests, tags, slug
    checked with `fullmatch`, project-confined paths and no symbolic links.
  - `qa-cli run <suite>` (new `qa_run.py`): generates the Playwright tests of the sessions and runs
    them with the project's own Playwright Test (`npx --no-install`, JSON reporter, never installs
    anything; exit code 3 when `npx` or Playwright is missing). Writes
    `docs/qa/executions/<id>/` with `execution.json`, `manifest.json` (`qa-squad/manifest/1`,
    read by `qa_artifact_report.py`), per-item `result.json`, the generated tests, video and trace
    paths and one Finding per failed test. See ADR 0009.
  - `qa-cli ci-template github` (new `qa_ci.py`): `.github/workflows/qa-squad-e2e.yml` for the
    target project, with actions pinned to a commit, `contents: read`, no secret value and an upload
    of the executions.
  - JSON Schemas `suite-1` and `manifest-1` under `docs/schemas/` (copies in the plugin).
  - Tests `tests/test_suite.py`, `tests/test_run.py`, `tests/test_ci_template.py`.
- Recorder AI bridge (roadmap Phase 2; the 0.9.0 version bump is not part of this change):
  - `qa-cli daemon start|stop|status|key` (new `qa_daemon.py`, Python standard library): a local
    HTTP daemon bound to 127.0.0.1 only, with a random 256-bit signing key in
    `~/.config/qa-squad/daemon.json` (mode 0600, `QA_SQUAD_CONFIG_DIR` overrides the folder),
    `Host` and `Origin` checks, restricted CORS, hard size limits, confined paths, no symlinks,
    chunked video upload and a short single-use pairing code (`daemon start`, `daemon key --pair`).
    `daemon key --rotate` replaces the key without a restart; the key is never printed.
  - Signed requests (ADR 0008, amends ADR 0002): no credential crosses the wire. Every request
    carries `X-QA-Timestamp` (+/- 120 s), a single-use `X-QA-Nonce`, `X-QA-Content-SHA256` and an
    HMAC-SHA256 `X-QA-Signature` over method, path and query, timestamp, nonce and body digest,
    checked with `hmac.compare_digest`; every reply carries `X-QA-Response-Signature`. The extension
    verifies a signed `GET /v1/health` before it sends any session data and, if the process on the
    port cannot sign (port squatting), sends nothing and exports the ZIP with a warning. Pairing
    sends only proofs of the code (never the code) and the daemon proves it knows the code before
    the extension accepts the key; the code grows to 12 characters.
  - Extension: a "send to daemon" mode with an options page (pairing, port, mode) and automatic
    fallback to the ZIP download when the daemon is down; the manifest gains only `options_ui`.
  - MCP server `qa-sessions` (`plugins/qa-squad/bin/qa_mcp.py`, registered in
    `plugins/qa-squad/.mcp.json`): `list_sessions`, `get_session`, `get_steps`, `get_network`
    (filters: status, domain, step), `get_console` (level), `get_frames`,
    `create_bug_from_session` and `generate_test`, paginated, size-capped, masked, and refusing any
    session that fails validation or mask-check.
  - Test generators (`qa_codegen.py`, `qa-cli session gen <id> --framework
    playwright|gherkin|cypress|selenium|robot`) with Faker placeholders (`value_template`), masked
    values read from environment variables and only confirmed assertions emitted as code.
  - MCP `generate_test` with `write: true` never writes through a symbolic link or outside the
    project: the directory is resolved and must stay inside it, the file name must be plain, the file
    is opened with `O_NOFOLLOW` (`O_EXCL` without `overwrite`) and a file with several hard links is
    never truncated.
  - `qa-cli session triage|assert|confirm`: deterministic finding candidates and AI assertion
    proposals (`source: ai`, `confirmed: false` until a human accepts them).
  - Agent `qa-session-analyst` and skill `/qa-squad:qa-session-audit`; a "Session-evidence mode"
    section in the API, security, performance, resilience, data integrity and accessibility agents;
    `qa-generate-e2e` and `qa-e2e-generator` accept a session and a framework.
  - Spec `docs/specs/004-recorder-ai-bridge/`; tests `tests/test_daemon.py`, `tests/test_mcp.py`,
    `tests/test_codegen.py` and `extension/tests/bridge.test.js`.
- Session recorder MVP (roadmap Phase 1): the `qa-squad-recorder` Chrome MV3 extension under
  `extension/` (plain JavaScript, no build step, no network access). It records clicks, committed
  value changes, relevant keys, submits and navigation (including SPA routes and iframes) with
  ranked selectors (`data-testid`, ARIA role and name, stable CSS, text, XPath), automatic and
  manual assertions, console and network through a MAIN-world wrapper (HAR 1.2 subset plus
  `console.jsonl`), optional tab video (tabCapture and an offscreen document) and optional step
  screenshots, and exports a ZIP with `SHA256SUMS`. Passwords, sensitive autocomplete fields and
  `data-qa-mask` elements are masked at the source, `Authorization`, `Cookie`, `Set-Cookie`,
  `X-API-Key`, `X-Auth-*` and token query parameters are redacted, recording happens only on
  allowlisted domains, a badge and an in-page indicator show it, and the export is refused when a
  self-check still finds a secret.
- `qa-cli session import|validate|list|show|steps|mask-check|to-bug` (new `qa_session.py`,
  `qa_jsonschema.py`, `qa_redact.py`): ZIP and folder import with zip-slip, size, symlink and
  checksum checks, idempotent re-import, schema validation, an independent secret scan, and a step
  to bug conversion that writes the existing `docs/qa/bugs/` model with console, request and
  screenshot evidence. `qa-cli init --mode session` skips the coverage gate for runs that only
  analyse recordings.
- Skill `/qa-squad:qa-from-recording`: session to bug report, scenario and Playwright test through
  `qa-e2e-generator`.
- `qasquad install-extension [--dest DIR]` copies the extension for "Load unpacked"; the npm
  package ships `extension/` without its tests.
- Specs and docs: `docs/specs/003-recorder-extension/` and `docs/recorder.md`; `node --test`
  suites under `extension/tests/` and `tests/test_session.py`.
- Recorder foundation (roadmap Phase 0): spec-kit setup, recorder roadmap and specs under
  `docs/specs/`, architecture decision records under `docs/adr/`, JSON Schema and synthetic fixture
  for the recorded session format `qa-squad/session/1`, a stdlib schema test, and a throwaway
  tabCapture spike under `spikes/`. No runtime behavior changes.

## [0.7.0] - 2026-11-12

### Added
- Goal evidence report for `/qa-squad:qa-test-goal` (`qa_artifact_report.py --goal-report`): cover,
  executive summary, per goal the verdict (icon, code and text), oracle lines checked or violated,
  video player, step timeline with enlargeable screenshots, expected versus observed, console and
  network summary and the bug link (local `BUG-REPORT.md`, severity, and the Azure DevOps work item
  when the goal names one), then the evidence files with SHA-256 and size, the environment and an
  acceptance block with two signatories (QA responsible, contract inspector or manager). Labels
  follow `--lang` / `artifacts.language` (English built in, Portuguese in `templates/i18n.json`).
- A screenshot after every step and one `.webm` video per goal (`browser_start_video` /
  `browser_stop_video`); `qa-test-goal` records them as evidence and the goal file gets a `last_run`
  object and an optional `azure_work_item`.
- `--pdf`: prints the goal evidence report to an A4 PDF with headless Chrome (cover alone, one page
  break per goal, "Page X of Y"), skipped with one line when no Chrome, Chromium or Edge is found;
  `SHA256SUMS.txt` covers the report, the PDF, the videos and the screenshots.
- Videos are referenced by relative path, never base64-embedded: the Artifact plan lists them in a
  `files` map, and a video over the Artifact limits is left out and listed with its hash.

### Changed
- Playwright MCP is pinned to `@playwright/mcp@0.0.85` and started with `--caps=devtools`, which
  enables the video tools. `qa-test-goal` now writes screenshots straight to `.qa/evidence/`.
- `check_artifact_html` accepts a `<video src>` only when it names a published `.webm` or `.mp4`
  listed in the files map.

## [0.6.0] - 2026-11-10

### Added
- `qa-test-goal` skill (`/qa-squad:qa-test-goal`): goal-driven browser testing. Each natural-language
  goal gets preconditions or seed data, a step budget and an explicit oracle (URL, accessibility
  snapshot, network response, forbidden states) frozen before exploration; the browser is driven
  snapshot-first through the Playwright MCP. Verdicts are `PASS`, `FAIL` and `INCONCLUSIVE`
  (budget exhausted or oracle undetermined is never `PASS`), recorded in the `scenarios` category
  (`INCONCLUSIVE` as `blocked`), with findings, bug reports, step traces under `.qa/goals/`, scope
  flags, and the default evidence and failure Artifacts.
- Graduation: a goal with three consecutive passing runs is offered, with user confirmation, to
  `qa-e2e-generator` (also `/qa-squad:qa-generate-e2e --goal <slug>`), which turns the stored
  trace and oracle into a scripted Playwright test.
- Fast mode: `/qa-squad:qa-full-audit --fast` and `qa-orchestrator` run a goal-driven smoke over the
  critical flows through `qa-test-goal`, without the coverage gate and without claiming
  coverage. The full audit is unchanged.
- Credit: the goal-driven approach is inspired by the MIT-licensed `agentic-browser-testing` skill by kindlmann; the text is original.

## [0.5.0] - 2026-10-11

### Added
- Evidence and failure reports as Artifacts, by default. Every run (the full audit, every
  `qa-test-*` skill, `qa-test-scenarios`, `qa-retest`, `qa-final-report`) now ends by
  generating an EVIDENCE report (verdict, summary, result per criterion/scenario/item,
  screenshots, trace and video paths, logs, coverage matrix, environment) and, only when the
  scope has a failure or a finding, a FAILURE report (error, steps to reproduce, screenshot of
  the moment, evidence, severity, anchors), and publishing both with the Artifact tool. Before
  this change, evidence existed only as Markdown and JSON under `docs/qa/` and `.qa/reports/`.
- `bin/qa_artifact_report.py` (standard library only): `--artifact` emits Artifact fragments
  (no document tags, 2 to 4 word `<title>`, theme tokens with dark variants, no external
  resources, images as data URIs, 16 px gutter, overflow containers) plus
  `artifact-plan.json`; `--standalone` writes complete documents next to the scope's data.
  12 MB budget with seven degradation levels and a list of what was left out, secret masking,
  English and `pt-BR`, `--selftest`, `--write-example`, and a page-contract checker.
- Opt-out: `--no-artifact`, `QA_SQUAD_NO_ARTIFACT=1`, or `artifacts.publish=false` in
  `.qa/config.json`. `artifacts.language` and `artifacts.budget_mb` are also read from there.
- Scoped runs: `--story`, `--feature`, `--spec`, `--epic`, `--scope` on the skills, backed by
  `qa-cli scope-set | scope-tag | scope-show | scope-clear` and the scope schema
  `qa-squad/scope/1` (`.qa/scope.json`, `docs/qa/executions/<id>/scope.json`). `scope_ids` is
  stamped on inventory items, results, findings and bugs; results also carry `criterion_id`.
- `bin/qa_scope.py`: tolerant parser for user-story packs (front matter, `US-...` headings,
  "As a ... I want ..." narrative, Gherkin with `Scenario Outline`/`Examples`, bullet
  criteria) with keyword packs per language in `bin/templates/i18n.json` (Portuguese included).
  Each acceptance criterion becomes one executable scenario carrying the story ID as
  `requirement_id`; reports show pass or fail per criterion with its evidence.
- `docs/qa/executions/<id>/manifest.json`, written by `execution-finish` (and refreshed by
  `bug-report`): in-scope items, findings and bugs. A scoped execution exports only in-scope
  scenarios. Per-scope folder `scope-<id>/` with `reports.json`.
- `qa-artifacts` skill (generate and publish the Artifacts of any finished execution), and
  `qa-cli manifest`.
- The Stop hook now also blocks a covered, still-active audit until its evidence report was
  generated (`.qa/artifacts/index.json`), unless artifacts are opted out; it never blocks
  twice (`stop_hook_active`) and fails open.
- Tests: `tests/test_artifact_report.py` (scope parsing, scope propagation, full, story with
  failure, story without failure, isolation, Artifact contract, secrets, budget, opt-out,
  language, `--selftest`), new hook tests, fixtures under `tests/fixtures/`.
- `docs/artifacts-and-scope.md`.
- npm package `@salexcarvalho/qasquad` with a zero-dependency installer:
  `npx @salexcarvalho/qasquad install [--scope user|project|local]` registers the
  marketplace and installs the plugin through the `claude` CLI; `uninstall`, `--help` and
  `--version` are also available.
- `release-npm` GitHub Actions workflow: on a `v*` tag, verifies the tag matches
  `package.json`, runs the tests and publishes to npm with provenance.
- `tests/npm-package.test.js` (node:test): version sync across `package.json`,
  `plugin.json` and `marketplace.json`, plus installer CLI smoke tests.

### Changed
- All testing agents gained a "Scope and evidence" section; `qa-scenario-tester` executes the
  criteria of the scope first; `qa-report-writer`, `qa-orchestrator`, `qa-coverage-auditor`,
  `qa-full-audit`, `qa-final-report`, `qa-retest` and every `qa-test-*` skill describe the new
  default and the flags.
- `qa-cli init` writes an `artifacts` block into `.qa/config.json`.

### Fixed
- `execution-start` used a one-second ID, so two executions started in the same second shared
  a folder. A numeric suffix now keeps them apart.

## [0.4.0] - 2026-10-02

### Added
- Deterministic, versionable evidence package under `docs/qa/`, generated from the `.qa/`
  ledger: `executions/`, `reports/<requirement_id>/`, `bugs/<bug_id>/`,
  `evidence/<execution_id>/<scenario_id>/`, and `summary/<execution_id>/`. `docs/qa/`
  coexists with `.qa/reports/`: the ledger is operational, the package is published.
- New `qa-cli` commands: `execution-start`, `execution-finish`, `requirement-report`,
  `bug-report`, `retest`, `bugs-list`, `final-report`.
- Automatic sanitization of secrets in text evidence copied into `docs/qa/evidence/`.
- A deterministic acceptance outcome per requirement: `ACCEPTED`, `NOT_ACCEPTED`, `BLOCKED`
  or `INCOMPLETE`. Only a bug classified as `PRODUCT_DEFECT` can move a requirement to
  `NOT_ACCEPTED`; every other failure cause leaves it `BLOCKED` until confirmed.
- Failure-cause classification before a failing scenario is promoted to a bug report:
  `PRODUCT_DEFECT`, `TEST_AUTOMATION_FAILURE`, `ENVIRONMENT_FAILURE`, `TEST_DATA_FAILURE`,
  `BLOCKED`, `UNDETERMINED`. `qa-scenario-tester` separates the observed fact from any
  technical hypothesis and never presents the hypothesis as a confirmed cause.
- Optional `metadata.requirement_id` on `scenarios` inventory items, evidence-based only;
  when absent, downstream reports show `NOT_AVAILABLE` rather than a guess.
- `qa-bugs` and `qa-retest` skills: list recorded bugs and re-execute the scenario behind a
  bug, appending to its retest history without erasing prior attempts. No new agent was
  added; `qa-retest` reuses `qa-scenario-tester`.

### Changed
- `qa-report-writer` now publishes `docs/qa/` as part of its own procedure (`execution-start`
  / `execution-finish`, `requirement-report` per distinct requirement, `final-report`).
- `qa-final-report` accepts an optional `requirement_id` scope to publish or regenerate a
  single requirement's acceptance report.

## [0.3.0] - 2026-09-24

### Added
- Test scenario detection. `qa-cli scenario-scan` finds the scenarios a project already has
  (Gherkin, browser E2E specs, automated suites, test-plan documents) and `--import` adds them
  to the new core category `scenarios`. `qa-cli scenario-list` publishes them with steps and
  status.
- `qa-scenario-tester` agent and `/qa-squad:qa-test-scenarios` skill: execute existing
  scenarios, or generate scenarios from the inventory and execute them when there are none.
- `scenarios` cannot be declared empty, and `validate` fails until the scan has run.
- `qa-cli record` warns when the ID is not in the inventory, since that result can never count.

### Fixed
- **Critical**: `/qa-squad:qa-full-audit` forked into `qa-orchestrator`. Subagents cannot
  start subagents, so the orchestrator could not delegate to any specialist. The skill now
  runs in the main conversation, and the package validator rejects forking into an agent
  that delegates.
- The secrets hook missed `NotebookEdit` and shell writes (`>`, `tee`, `sed -i`, `cp`, `mv`)
  to `.env` files.

## [0.2.0] - 2026-09-07

### Fixed
- **Critical**: an empty inventory reported 100% coverage, which let an audit that
  discovered and tested nothing close as COMPLETE. Empty categories now report 0% and block
  closure until they are inventoried or explicitly declared empty with a justification.
- Every agent and skill referenced a non-existent `qa_cli.py`, or invoked a bare `qa-cli`
  that is not on `PATH`. All references now use
  `python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli"`.
- `blocked` results silently accepted no justification, hiding why execution failed.
- The project-context template existed in two divergent copies; consolidated into one.

### Added
- `qa-cli declare-empty`: explicit, auditable declaration that a category has no applicable
  items, stored in `.qa/declared-empty.json` and retired automatically when an item is added.
- `qa-cli matrix`: traceability matrix generation, resolving menu and submenu ancestry, in
  Markdown or JSON.
- `qa-coverage-matrix` skill.
- Nine tracked coverage categories so every specialized agent has a measurable lane: `api`,
  `ux`, `ui`, `responsive`, `accessibility`, `security`, `performance`, `resilience`,
  `data-integrity`.
- Canonical `critical|high|medium|low` severity scale, with `P0`-`P3` kept as aliases.
- `scripts/check_english_only.py`: automated English-only gate with a maintainable
  lexicon-and-morphology strategy and an allowlist, wired into CI.
- Full documentation set under `docs/`.
- Expanded test suite: 28 tests covering the CLI, both hooks and the language gate.

### Changed
- All 19 agents and 24 skills rewritten in English with a consistent structure of Role,
  Inputs, Procedure, Outputs and Escalation.
- `scripts/validate_package.py` now derives counts from the filesystem and validates
  agent/skill cross-references, frontmatter, hook registration and documented counts.
- The Stop hook now reports in English, fails open on internal errors with a diagnostic on
  stderr, and has an execution timeout.

## [0.1.0] - 2026-09-07

### Added
- Generic multi-agent QA squad for Claude Code.
- 19 specialized QA agents.
- 23 reusable QA skills.
- Playwright MCP browser integration.
- Deterministic project-local coverage ledger.
- Stop hook that blocks premature completion of active audits.
- Secret-write protection during active QA runs.
- Marketplace-ready Claude Code plugin packaging.
