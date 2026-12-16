# Feature Specification: recorder suites, runs and reports (Phase 3)

**Feature Branch**: `feat/recorder-suites-run` (slice 3a); slices 3b and 3c follow in their own branches.

**Created**: 2026-12-16

**Status**: Slice 3a implemented. Slice 3b (local UI and manual cases) is implemented on `feat/recorder-local-ui` and specified in [spec 006](../006-recorder-local-ui-and-manual-cases/spec.md). Slice 3c is specified here and not started. Automated tests
cover suites, the run (with a fake runner and a fake `npx`), the execution manifest and the CI
template. Running real Playwright against the demo app needs a browser and follows the manual
checklist in [docs/recorder.md](../../recorder.md). The 0.9.0 version bump is not part of this change.

**Input**: Phase 3 of [the roadmap](../001-recorder-roadmap/roadmap.md): cover what qa-recorder offers
in editing, management, execution and reports, local-first. Builds on the session format
([spec 002](../002-session-format/spec.md)), the daemon and generators
([spec 004](../004-recorder-ai-bridge/spec.md)), the execution manifest `qa-squad/manifest/1` that
`qa-cli execution-finish` already writes and [ADR 0009](../../adr/0009-run-uses-the-projects-playwright.md).

Phase 3 is delivered in three slices so that each pull request stays reviewable:

| Slice | Content | Depends on |
|---|---|---|
| 3a | Suites, `qa-cli run`, `qa-cli ci-template github` | Phase 2 |
| 3b | Local UI (`qa-cli ui`): step editor, timeline with video, manual cases ([spec 006](../006-recorder-local-ui-and-manual-cases/spec.md)) | daemon from Phase 2 |
| 3c | `qa-cli dashboard`, skills `qa-flaky-detect`, `qa-suggest-tests`, `qa-summarize-run` | 3a (executions) |

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Group recordings into a suite (Priority: P1, slice 3a)

A QA engineer names a suite, adds recorded sessions and committed generated tests to it and lists
or shows it. Nothing outside the project can be named.

**Independent Test**: `python3 tests/test_suite.py`.

**Acceptance Scenarios**:

1. **Given** an imported session, **When** `qa-cli suite create smoke` and `qa-cli suite add smoke
   <session>` run, **Then** `.qa/suites/smoke.json` matches `docs/schemas/suite-1.schema.json` and
   `suite list` and `suite show` report it.
2. **Given** a slug such as `../x`, `Smoke`, `a/b` or `smoke` followed by a newline, **Then** the
   command fails with exit code 2 and writes nothing.
3. **Given** a test path with `..`, an absolute path, a backslash, a symbolic link (the file or any
   folder on the way) or a name that is not a Playwright test file, **Then** `suite add --test` fails.
4. **Given** a symbolic link in place of `.qa/suites` or of a suite file, **Then** every command
   refuses it and the link target never changes.
5. **Given** the same session added twice, **Then** the second `add` fails.

### User Story 2 - Run a suite and keep the result (Priority: P1, slice 3a)

**Independent Test**: `python3 tests/test_run.py` (fake runner, fake `npx`; no browser needed).

**Acceptance Scenarios**:

1. **Given** a suite and Playwright Test installed in the project, **When** `qa-cli run smoke`
   finishes with every test passing, **Then** the exit code is 0 and
   `docs/qa/executions/<id>/` holds `execution.json`, `manifest.json` (schema `qa-squad/manifest/1`),
   `scope.json`, `environment.json`, `scenarios/<dir>/result.json`, the generated tests, the runner
   configuration and the video and trace files.
2. **Given** a failing test, **Then** the exit code is 1, the item is `FAIL`, one Finding is recorded
   with the failure message (colors stripped, secrets redacted) and the evidence lists the video and
   trace paths.
3. **Given** no `npx` on `PATH`, or Playwright Test not installed in the project, **Then** the exit
   code is 3, the message says what to install and that qa-cli installs nothing, and no execution
   folder is created.
4. **Given** a session that fails validation or mask-check, **Then** its item is `BLOCKED` with the
   reason, no test is generated for it and the other entries still run.
5. **Given** a run that exceeds `--timeout`, **Then** the runner process group is killed and every
   unfinished item is `BLOCKED` with the reason.
6. **Given** `qa_artifact_report.py --execution <id>`, **Then** it reads the run manifest like the one
   of `execution-finish`.

### User Story 3 - A CI workflow for the suite (Priority: P2, slice 3a)

**Independent Test**: `python3 tests/test_ci_template.py`.

**Acceptance Scenarios**:

1. **Given** `qa-cli ci-template github --suite smoke`, **Then** `.github/workflows/qa-squad-e2e.yml`
   is written, valid for the YAML subset checked by the test (and by `actionlint` when installed).
2. **Given** the workflow, **Then** every third-party action is pinned to a full commit, the token has
   `contents: read` only, the checkout does not persist credentials, and no secret value or `secrets.`
   expression is wired in (only a commented example).
3. **Given** an existing file, **Then** the command refuses to overwrite without `--force`; **Given** a
   symbolic link on the way or `--out` outside the project, **Then** it refuses.

### User Story 4 - Edit a recording in a local UI (Priority: P2, slice 3b)

A QA engineer opens `qa-cli ui`, sees the steps of a session beside the video, reorders them, picks
another recorded selector, inserts an assertion, parametrizes a value with Faker and writes a manual
case linked to the session.

**Acceptance Scenarios** (implemented in slice 3b; the refined scenarios and tests are in [spec 006](../006-recorder-local-ui-and-manual-cases/spec.md)):

1. **Given** the daemon, **When** `qa-cli ui` opens `http://127.0.0.1:PORT/ui`, **Then** the page
   loads with no external resource and answers 401 or 403 under the same rules as the API.
2. **Given** an edit of a step in the UI, **Then** `steps.json` changes, `SHA256SUMS` is refreshed,
   a change that makes the session invalid is rolled back, and the regenerated test reflects the edit
   (end-to-end test of the editor with Playwright MCP in `tests/e2e/`).
3. **Given** a click on a step, **Then** the video seeks to `video_offset_ms`.
4. **Given** a manual case, **Then** it is stored as `manual_case.json` (steps and expected result)
   inside the session, linked to its id, and appears in `qa-cli suite show` when added.

### User Story 5 - See history and let agents help (Priority: P3, slice 3c)

**Acceptance Scenarios** (tests in slice 3c):

1. **Given** executions of a suite, **When** `qa-cli dashboard` runs, **Then** a static HTML file shows
   suites, history, failure rate, flaky tests and the test pyramid by type, opens from `file://` and
   references no `http://` or `https://` resource (a test searches every resource), and reuses the
   masking and the language settings of `qa_artifact_report.py`.
2. **Given** a fixture with an intermittent test (controlled seed), **Then** `qa-flaky-detect`
   labels it `flaky` in at least 4 of 5 disagreeing re-runs and labels the deterministic fixture
   `stable`.
3. **Given** `qa-suggest-tests`, **Then** gaps from `qa-gap-analysis` and `qa-coverage-matrix` plus
   the recorded sessions become proposed scenarios.
4. **Given** `qa-summarize-run`, **Then** the execution of a suite is summarized through
   `qa-report-writer`.

### Edge Cases

- A suite names a session that was removed later: the entry is `BLOCKED` at run time, not an error
  of the whole run.
- A committed test deleted after it was added: `suite show` still works, the run blocks that entry.
- Two runs in the same second get different execution ids (`-2`, `-3`, ...).
- Masked values are read by the generated test from `QA_<FIELD>` variables; when one is missing the
  test fails with the message that names it, and that is reported like any other failure.
- Video and trace files are binary and are not sanitized: review them before publishing
  `docs/qa/`, or run with `--trace off --video off`.
- The recorded URLs are absolute. `--base-url` (or `QA_BASE_URL`) sets Playwright's `baseURL`; it
  does not rewrite URLs that a recorded `goto` already spells out.

## Requirements *(mandatory)*

### Functional Requirements

Slice 3a:

- **FR-001**: `qa-cli suite create|add|list|show|remove` MUST manage `.qa/suites/<slug>.json`, a
  document of schema `qa-squad/suite/1` (`docs/schemas/suite-1.schema.json`, a copy ships in
  `plugins/qa-squad/bin/templates/`): title, description, tags and a list of entries. An entry is
  `{kind: session, ref}` or `{kind: test, path}` with optional tags. `suite remove <slug> <session>`
  or `--test PATH` removes an entry; `--delete-suite` deletes the file.
- **FR-002**: A slug MUST match `[a-z0-9][a-z0-9-]{0,47}` with `fullmatch`; a tag `[a-z0-9][a-z0-9_-]{0,31}`.
- **FR-003**: A `session` entry MUST name an imported session id; a `test` entry MUST be a
  project-relative POSIX path of letters, digits and `. _ - /` ending in `.spec` or `.test` plus
  `js`, `ts`, `mjs`, `cjs`, `mts` or `cts`. Duplicates and more than 500 entries are refused. A file
  that breaks any rule is reported by `suite list` with an error and refused by every other command.
- **FR-004**: Every path MUST stay inside the project after `..` is normalized, and no component of it
  may be a symbolic link (the suites folder, a suite file, a test file, a folder of a test). Writes are
  atomic (temporary file and `os.replace`).
- **FR-005**: `qa-cli run <suite>` MUST run the entries with the project's own Playwright Test through
  `npx --no-install playwright test`, never install anything and never use a shell. Without `npx`, or
  when `npx --no-install playwright --version` fails, it MUST exit with code 3 before it creates any
  file. Exit codes: 0 every item passed, 1 at least one item is not `PASS`, 2 usage or suite error,
  3 runner unavailable.
- **FR-006**: For a `session` entry the test MUST be generated by `qa_codegen` (Playwright) into
  `docs/qa/executions/<id>/tests/`, after `validate_session` and `scan_masking`; an entry that fails
  either, or whose generation fails, is `BLOCKED` with the reason and never reaches the runner. A
  `package.json` with `"type": "commonjs"` sits in that folder so the generated `require` works in
  projects that use ES modules.
- **FR-007**: The run MUST use its own configuration (`runner/playwright.config.cjs`: `testDir` is the
  project, `outputDir` is `artifacts/` of the execution, JSON reporter to `runner/playwright-report.json`,
  `video` and `trace` from `--video` and `--trace` (default `retain-on-failure`), `--retries`,
  `--workers`, `baseURL` from `--base-url` or `QA_BASE_URL`). The project's configuration is not used.
  The process runs with a list of arguments, a timeout (`--timeout`, default 1800 s) and its own
  process group, which is killed on timeout.
- **FR-008**: The execution folder MUST hold `execution.json` (same shape as `execution-start` plus
  `suite`, `counts` and `runner`), `manifest.json` (schema `qa-squad/manifest/1`,
  `docs/schemas/manifest-1.schema.json`), `scope.json`, `environment.json` and one
  `scenarios/<dir>/result.json` per entry (the shape `execution-finish` writes). Items use category
  `scenarios`, statuses `PASS`, `FAIL`, `BLOCKED` or `NOT_EXECUTED`, origin `qa-cli run`. The run never
  touches the coverage ledger under `.qa/`. An execution is never modified after it ends.
- **FR-009**: A failed item MUST produce one Finding (the shape `qa-cli finding` stores: severity
  `high`, code `P1`, category `scenarios`, reproduction, evidence, `scenario_id`). Messages from the
  runner lose terminal colors, pass `sanitize_text` and are cut at 1500 characters.
- **FR-010**: Evidence MUST list only video, trace and screenshot files that Playwright wrote inside
  this execution's `artifacts/` folder, as project-relative paths; nothing else is referenced or copied.
- **FR-011**: A test that passed only after a retry MUST be `PASS` with a note that names it flaky; a
  file with only skipped tests is `NOT_EXECUTED`; a file with no reported result is `BLOCKED` with the
  start of the runner output or the report errors.
- **FR-012**: `qa-cli ci-template github` MUST write `.github/workflows/qa-squad-e2e.yml` (or `--out`,
  `-` for stdout) for one suite (`--suite`, default `smoke`): triggers `pull_request` and
  `workflow_dispatch`, `permissions: contents: read`, a concurrency group, a 30 minute limit,
  `npm ci`, a pinned `npm install --no-save --ignore-scripts @salexcarvalho/qasquad@<version>`
  (`--qasquad-version`, default this plugin's version), the Playwright browser install, `qa-cli run`
  and an upload of `docs/qa/executions/` that runs `always()`.
- **FR-013**: Third-party actions MUST be pinned to a full commit with the release in a trailing
  comment; the checkout MUST set `persist-credentials: false`; no secret value is written. The only
  expressions in code are `github.ref` and `vars.QA_BASE_URL`; mapping `QA_<FIELD>` secrets is left to
  the user, with a commented example.
- **FR-014**: Every value placed in the workflow (suite, versions) MUST be validated with `fullmatch`
  first. The file is written inside the project only, never through a symbolic link, never over an
  existing file without `--force`.

Slice 3b (refined and implemented in [spec 006](../006-recorder-local-ui-and-manual-cases/spec.md), FR-101 to FR-124; the authentication is amended by [ADR 0010](../../adr/0010-ui-session-keys.md)):

- **FR-101**: `qa-cli ui` MUST serve a static, dependency-free single page at `/ui` from the daemon
  ([ADR 0006](../../adr/0006-editing-ui-served-by-daemon.md)) under the daemon's security rules.
- **FR-102**: The editor MUST reorder steps, choose a selector among the recorded alternatives, insert
  an assertion (`source: user`, `confirmed: true`) and set a `value_template`; each save validates the
  session, refreshes `SHA256SUMS` and rolls back on failure.
- **FR-103**: The timeline MUST sync the video with the step through `video_offset_ms`.
- **FR-104**: `manual_case.json` MUST hold steps and an expected result and link to one session.

Slice 3c (to be refined in its own plan):

- **FR-201**: `qa-cli dashboard` MUST write one static HTML file from `docs/qa/executions/*/manifest.json`
  (suites, history, failure rate, flaky, test pyramid by type) with no external asset, respecting the
  12 MB artifact budget (video and HAR are referenced files).
- **FR-202**: Skills `qa-flaky-detect`, `qa-suggest-tests` and `qa-summarize-run` MUST be added with the
  agent wiring checked by `scripts/validate_package.py`.

### Design decisions and deviations

| Topic | Decision | Reason |
|---|---|---|
| `execution.json` and the manifest | `execution.json` keeps the shape `execution-start` writes; the schema `qa-squad/manifest/1` is the file `manifest.json` in the same folder, validated together with `execution.json` by `docs/schemas/manifest-1.schema.json`. The roadmap says "`execution.json` valid (`qa-squad/manifest/1`)". | The existing reports read `manifest.json`; changing `execution.json` would break `execution-finish`. |
| Ledger | `run` does not write results or findings into `.qa/`; the execution folder is the record. | A suite run is a replay, not an audit of an inventory; the ledger counts coverage of inventoried items. See ADR 0009. |
| Runner | The project's Playwright through `npx --no-install`, our own config and command line, one process for all files. | No global install, no new dependency in this repository (ADR 0004). |
| Generated tests location | Inside the execution folder, not in `tests/qa-recorded/`. | The run leaves an auditable copy of what was executed and never writes in the source tree. |
| CI: how the CLI gets there | `npm install --no-save --ignore-scripts @salexcarvalho/qasquad@<pinned>`, then `python3 node_modules/.../qa-cli`. | The package already ships `plugins/`; no Claude Code is needed in CI. The default version is the plugin's own, so a project must use a release that contains `run`. |
| CI: sessions | The workflow assumes `.qa/suites/` and the sessions or the committed tests are in the repository. `session gen` plus `suite add --test` keeps the repository small (no video). | CI has no recorder. |
| Action pinning | Full commit SHAs with the release in a comment, looked up from GitHub. | A moving tag can change under the workflow. Refresh them when a release is bumped. |
| BrowserStack | Not in this slice. It stays an opt-in item of the roadmap, to be specified with an explicit data-leaves-the-machine warning. | Slice 3a is local-first. |
| Real browser | Not covered by automated tests; see the manual checklist. | CI has no browser for this repository. |

### Key Entities

- **Suite** (`.qa/suites/<slug>.json`): slug, title, tags, entries.
- **Entry**: a session id or a project-relative test path, with optional tags.
- **Execution** (`docs/qa/executions/<id>/`): metadata, manifest, per-item results, generated tests,
  runner configuration and report, `artifacts/` with video and trace.
- **Item and Finding**: the shapes of `qa-squad/manifest/1`.

## Success Criteria *(mandatory)*

- **SC-001**: `python3 tests/test_suite.py` proves the schema, slug and tag rules, path confinement,
  symbolic link refusal for folders and files, duplicates, removal and error rows.
- **SC-002**: `python3 tests/test_run.py` proves, with a fake runner and a fake `npx`: a passing run
  and its valid `execution.json` and `manifest.json`, the generated test and configuration,
  a failure mapped to an item and a Finding with redaction and evidence, flaky and skipped labels,
  blocked entries (leaking session, missing file, timeout, missing report), exit codes 0 to 3 with
  nothing written when the runner is missing, tag selection, unique execution ids, a process helper
  that never uses a shell, and that `qa_artifact_report.py` reads the manifest.
- **SC-003**: `python3 tests/test_ci_template.py` proves the structure, pinned actions, read-only token,
  absence of secrets, validated values and safe writing.
- **SC-004**: `scripts/validate_package.py` and `scripts/check_english_only.py` pass.

## Assumptions and limits

- A run against a real browser (Playwright installed, the demo app up) is covered by the manual
  checklist in [docs/recorder.md](../../recorder.md), not by automated tests.
- The generated Playwright tests replay the recorded flow; they do not rewrite recorded absolute URLs.
- Slice 3c, BrowserStack and a run of the generated workflow on this repository's CI against
  the demo app are not part of slice 3a.
