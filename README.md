# QA Squad for Claude Code

**Generic autonomous multi-agent QA for Claude Code with deterministic coverage enforcement.**

QA Squad discovers the real test surface of an application, maps roles and navigation, executes specialized QA passes, stores evidence and findings, tracks persistent coverage, and prevents an active audit from being declared complete while required coverage is below the configured threshold.

> Discover first. Test by profile. Record evidence. Measure the denominator. Do not fake 100%.

## Why QA Squad

AI testing often fails in a predictable way: the agent visits a few screens, finds some bugs, and says the audit is complete. QA Squad separates **discovery**, **execution**, and **coverage** so completeness is measurable.

Core capabilities:

- 21 specialized QA agents
- 31 reusable QA skills
- browser-driven testing through Playwright MCP
- goal-driven browser testing from natural-language goals, with explicit oracles and a fast smoke mode
- menu/submenu/page/tab/action coverage by profile
- detection of existing test scenarios, and generation plus execution when there are none
- functional, forms, workflow, API and data-integrity testing
- UX, UI, responsive and accessibility audits
- authorization and broken-access-control checks in authorized environments
- error and resilience testing
- persistent project-local `.qa/` state
- deterministic, versionable evidence package under `docs/qa/` (executions, per-requirement
  acceptance reports, bugs, evidence, final summary)
- evidence and failure reports published as Artifacts at the end of every run (default ON,
  `--no-artifact` to opt out)
- runs scoped to one user story, feature, spec or epic, with pass/fail per acceptance criterion
- deterministic Stop hook for incomplete active audits
- secret-write protection for `.env*` during QA runs
- E2E regression generation
- traceability matrix generation from the persisted ledger
- automated English-only repository gate
- final report generation only after coverage validation

## Architecture

```text
QA Orchestrator
      │
      ▼
System Discovery
      │
      ▼
Test Inventory ───────────────────────────────┐
      │                                      │
      ├── Profiles                           │
      ├── Navigation                         │
      ├── Features                           │
      ├── Forms                              │
      ├── Workflows                          │
      └── Permissions                        │
      │                                      │
      ▼                                      │
Specialized QA agents                        │
      │                                      │
      ▼                                      │
Persistent results + findings + evidence     │
      │                                      │
      ▼                                      │
Coverage Auditor                             │
      │                                      │
   100% required?                            │
   │          │                              │
   no        yes                             │
   │          │                              │
   └──────────┘                              │
      │                                      │
      ▼                                      │
Final report                                 │
```

## Repository layout

The public repository intentionally keeps agents and skills **visible**:

```text
qasquad/
├── .claude-plugin/
│   └── marketplace.json
├── plugins/
│   └── qa-squad/
│       ├── .claude-plugin/
│       │   └── plugin.json
│       ├── agents/          # 21 QA agents
│       ├── skills/          # 31 QA skills
│       ├── hooks/
│       ├── bin/
│       │   ├── qa-cli
│       │   ├── qa_scope.py             # user stories, scope resolution, settings
│       │   ├── qa_session.py           # recorded sessions: import, validate, mask-check, to-bug
│       │   ├── qa_jsonschema.py        # stdlib validator for the session JSON Schema
│       │   ├── qa_redact.py            # shared secret patterns
│       │   ├── qa_suite.py             # test suites (.qa/suites)
│       │   ├── qa_run.py               # run a suite with the project's Playwright, write the execution
│       │   ├── qa_ci.py                # CI workflow template for the target project
│       │   ├── qa_editor.py            # session edits behind the local UI (transactional)
│       │   ├── qa_manual.py            # manual cases (manual_case.json)
│       │   ├── qa_ui.py                # static files and session data of the local UI
│       │   ├── ui/                     # the local editor page (no build, no external assets)
│       │   └── qa_artifact_report.py   # evidence, failure and goal evidence report generator
│       └── .mcp.json        # Playwright MCP (pinned 0.0.85, devtools cap for video)
├── extension/               # qa-squad-recorder, the Chrome MV3 session recorder (no build step)
├── docs/
├── examples/
├── tests/
└── .github/workflows/
```

Claude Code requires plugin `agents/` and `skills/` to live at the plugin root, not inside `.claude-plugin/`.

## Install

With npm (requires Node 18+ and the Claude Code CLI):

```bash
npx @salexcarvalho/qasquad install            # user scope (default)
npx @salexcarvalho/qasquad install --scope project
npx @salexcarvalho/qasquad uninstall
```

## Install from GitHub marketplace

Or install directly from GitHub inside Claude Code:

```text
/plugin marketplace add salexcarvalho/qasquad
/plugin install qa-squad@salexcarvalho-claude-plugins
```

Plugin installs default to user scope, so QA Squad can be available across projects.

## Local development

Clone the repository and load the plugin directly:

```bash
git clone https://github.com/salexcarvalho/qasquad.git
cd qasquad
claude --plugin-dir ./plugins/qa-squad
```

Claude Code also accepts the plugin itself as a ZIP through `--plugin-dir`.

## Start a full audit

Because plugin skills are namespaced, invoke:

```text
/qa-squad:qa-full-audit
```

Example:

```text
/qa-squad:qa-full-audit

Test the application from zero.
Discover every real role and test 100% of applicable menus, submenus,
pages, tabs and actions for every role.
Credentials are available in .env. Never expose secrets.
Audit functionality, workflows, permissions, UX, UI, responsive behavior,
accessibility and error handling.
```

Useful commands:

```text
/qa-squad:qa-start
/qa-squad:qa-status
/qa-squad:qa-discover-system
/qa-squad:qa-test-navigation
/qa-squad:qa-test-functional
/qa-squad:qa-test-forms
/qa-squad:qa-test-workflows
/qa-squad:qa-test-permissions
/qa-squad:qa-test-ux
/qa-squad:qa-test-ui
/qa-squad:qa-test-responsive
/qa-squad:qa-test-accessibility
/qa-squad:qa-test-security
/qa-squad:qa-test-api
/qa-squad:qa-test-resilience
/qa-squad:qa-test-performance
/qa-squad:qa-test-scenarios
/qa-squad:qa-test-goal
/qa-squad:qa-test-data-integrity
/qa-squad:qa-generate-e2e
/qa-squad:qa-from-recording
/qa-squad:qa-session-audit
/qa-squad:qa-gap-analysis
/qa-squad:qa-coverage-matrix
/qa-squad:qa-final-report
/qa-squad:qa-bugs
/qa-squad:qa-retest
/qa-squad:qa-artifacts
```

Every run, scoped or not, ends with an evidence report and (when there is a failure) a failure
report, published as Artifacts. See [Evidence and failure artifacts](#evidence-and-failure-artifacts)
and [Scoped runs](#scoped-runs).

## Evidence and failure artifacts

Every execution of QA Squad (the full audit, any `/qa-squad:qa-test-*`, `qa-test-scenarios`,
`qa-retest`, the final report) ends by generating and publishing, **by default**:

1. an **evidence report**: verdict, summary, result per acceptance criterion, scenario and
   item, screenshots, trace and video paths, logs, coverage by category, requirement
   acceptance and environment;
2. a **failure report**, only when the scope has a failure or a finding: error, steps to
   reproduce, the screenshot of the moment, evidence, severity and anchors. A scope without
   failures gets no failure report; the run says so instead.

Both are self-contained HTML written by `plugins/qa-squad/bin/qa_artifact_report.py` (standard
library only; Pillow optionally shrinks images) and published with the Claude Code Artifact
tool. Pages stay under 12 MB by degrading in levels, and say what they left out. Secrets are
masked before anything is embedded.

Opt out with `--no-artifact` on the skill, `QA_SQUAD_NO_ARTIFACT=1`, or
`"artifacts": {"publish": false}` in `.qa/config.json`; standalone HTML is then written under
`docs/qa/executions/<id>/scope-<id>/`. Details: [docs/artifacts-and-scope.md](docs/artifacts-and-scope.md).

## Scoped runs

```text
/qa-squad:qa-test-scenarios --story US-A01-03
/qa-squad:qa-test-scenarios --feature youth
/qa-squad:qa-test-scenarios --spec specs/youth.md
/qa-squad:qa-full-audit --epic A01
```

A scope (`story | feature | spec | epic | full`) is stored in `.qa/scope.json`, copied to
`docs/qa/executions/<id>/scope.json`, and stamped as `scope_ids` on every scenario, result,
finding and bug. The acceptance criteria of a user story (Gherkin `Given/When/Then`, in English
or in the languages listed in `templates/i18n.json`, or a bullet list) become executable
scenarios, and the reports show pass or fail per criterion with its evidence. A story's
failure never appears in another story's reports.

## Deterministic coverage

QA Squad does not let the model decide subjectively whether “everything” was tested.

A typical coverage state may look like:

```text
category            tested/total  coverage  gate      breakdown
profiles                 8/8       100.00%  REQUIRED  {'passed': 8}
navigation             137/137     100.00%  REQUIRED  {'passed': 130, 'failed': 7}
features                64/64      100.00%  REQUIRED  {'passed': 60, 'failed': 4}
forms                   41/41      100.00%  REQUIRED  {'passed': 41}
workflows               22/22      100.00%  REQUIRED  {'passed': 22}
permissions            184/184     100.00%  REQUIRED  {'passed': 180, 'failed': 4}
security                 0/0         0.00%  tracked   {} (EMPTY - NOT DISCOVERED)
```

An empty category reports **0%**, never 100%. An undiscovered category is undiscovered
work, not success. The only way an empty category counts as complete is an explicit,
justified declaration recorded in `.qa/declared-empty.json`:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli" declare-empty --category forms --notes "<justification>"
```

Core categories gate completion: `profiles`, `navigation`, `features`, `forms`,
`workflows`, `permissions`, `scenarios`. Tracked categories give every specialist agent a measurable
lane and can be promoted into `required_categories`: `api`, `ux`, `ui`, `responsive`,
`accessibility`, `security`, `performance`, `resilience`, `data-integrity`.

Navigation IDs should include profile context when behavior or visibility differs by role. Testing a settings page as an administrator does not automatically cover the same surface for a manager or standard user.

While `.qa/run-state.json` has `"status": "active"`, the bundled Stop hook checks the coverage ledger. If required coverage is incomplete, it blocks premature completion and returns the missing items to Claude.

## Test scenarios

Before anything is generated, QA Squad checks whether the project already has test
scenarios. The check is deterministic:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli" scenario-scan --import
```

| Origin | Detected from | Imported as |
|---|---|---|
| Gherkin | `.feature` files | one item per `Scenario` / `Scenario Outline` |
| Browser E2E | Playwright, Cypress, WebdriverIO, Puppeteer, Selenium specs | one item per test title |
| Automated suites | test scripts in `package.json`, or runner configs | one item per way of running the suite |
| Documents | test plans, test cases and scenario files (`.md`, `.csv`, `.xlsx`) | listed; the agent imports them |

- **Scenarios found:** they are imported into the `scenarios` inventory and executed.
- **No scenarios:** `qa-scenario-tester` generates them from the inventory (happy,
  alternative, negative and boundary paths, each naming the inventory IDs it covers) and
  executes them.

`scenarios` is a core category and cannot be declared empty, so an audit cannot close until
the scan has run and every scenario, existing or generated, has a result. The list is
published with `qa-cli scenario-list --out .qa/reports/test-scenarios.md`.

## Goal-driven testing and fast mode

`/qa-squad:qa-test-goal` runs natural-language goals ("a user can place an order and sees the
confirmation") against the real application through the accessibility tree of the Playwright
MCP, not through pixels or pre-written selectors. Every goal carries its preconditions or seed
data, a step budget and an explicit oracle (URL, snapshot text or role, network response, plus
forbidden states) that is frozen before the first click. The verdict is `PASS`, `FAIL` or
`INCONCLUSIVE`; an exhausted budget or an oracle that cannot be evaluated is `INCONCLUSIVE`,
never `PASS`. Results go into the `scenarios` category (`INCONCLUSIVE` is recorded as
`blocked`), failures become findings and bugs, and the evidence and failure Artifacts are
published as usual.

Every goal also leaves its own evidence: a screenshot after every step and one `.webm` video per
goal (recorded with `browser_start_video` / `browser_stop_video`, which the plugin's Playwright MCP
exposes through `--caps=devtools`; the plugin pins `@playwright/mcp@0.0.85`). The run ends with a
**goal evidence report** (`--goal-report`): a cover with project, system, environment, version,
period, executor and execution ID; an executive summary; per goal the verdict (icon, code and
text, never colour only), the oracle lines each checked or violated, the video player, the step
timeline with a thumbnail you can enlarge, the expected-versus-observed block, a console and
network summary and the link to the bug (and to the Azure DevOps work item when the goal names
one); then the evidence files with SHA-256 and size, the environment, and an acceptance block with
two signatories (QA responsible and contract inspector or manager). The same HTML prints to an A4
PDF (`--pdf`, headless Chrome; skipped with one line when no Chrome, Chromium or Edge is found)
with cover alone, one page break per goal and "Page X of Y" in the footer, and `SHA256SUMS.txt`
covers the report, the PDF, the videos and the screenshots. Videos are not embedded in the HTML:
the standalone report references them by relative path, and the Artifact lists them as supporting
files. Details: [docs/artifacts-and-scope.md](docs/artifacts-and-scope.md#goal-evidence-report).

```text
/qa-squad:qa-test-goal "a registered user can place an order and sees the confirmation"
/qa-squad:qa-test-goal --goals goals/checkout.md --runs 3 --story US-A01-03
/qa-squad:qa-full-audit --fast
```

A goal that passes its last three runs can be graduated, after you confirm, into a scripted
Playwright test through `qa-e2e-generator` (also `/qa-squad:qa-generate-e2e --goal <slug>`).
`/qa-squad:qa-full-audit --fast` runs a goal-driven smoke over the critical flows and claims no
coverage; the full audit and its specialists are unchanged. Goal runs cost more per execution
than scripts, so keep stable critical paths scripted.

## Session recorder

Besides driving a managed browser, qa-squad can work from a session you record in your own Chrome.
The `qa-squad-recorder` extension (`extension/`, plain JavaScript, no build step, nothing leaves
your machine) records clicks, typed values, key presses and navigation with ranked selectors,
plus the console and the network (a HAR), and optionally the tab video. Passwords and other
sensitive values are masked at the source, sensitive headers are redacted, and recording only
happens on domains you allow. Export the session as a ZIP, then:

```text
python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli" session import qa-session-<id>.zip
/qa-squad:qa-from-recording <id> --step 5
```

`/qa-squad:qa-from-recording` validates and re-checks the session for secrets, then produces a bug
report with console, network and step evidence, a test scenario and a Playwright test. Load the
extension with `qasquad install-extension` and follow [docs/recorder.md](docs/recorder.md). The
plan and the format are in [docs/specs/](docs/specs/001-recorder-roadmap/roadmap.md).

### AI bridge (daemon and MCP)

To skip the ZIP step, run the local daemon and pair the extension once:

```text
python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli" daemon start     # 127.0.0.1 only; prints a pairing code
```

Paste the code in the extension options page; finished recordings then land in `.qa/sessions/`
directly (the extension falls back to a ZIP when the daemon is down). The plugin also ships an MCP
server (`qa-sessions`) that lets agents read a session on demand (`list_sessions`, `get_session`,
`get_steps`, `get_network`, `get_console`, `get_frames`, `create_bug_from_session`,
`generate_test`), always masked and paginated. `qa-cli session gen <id> --framework
playwright|gherkin|cypress|selenium|robot` writes a test, and `/qa-squad:qa-session-audit` runs the
specialist agents over a recording. Details: [docs/recorder.md](docs/recorder.md).

### Local editor

`qa-cli ui` opens an offline editor for the recordings, served by the daemon on 127.0.0.1: reorder
steps, pick another recorded selector, set a typed value or a Faker placeholder, insert assertions,
follow the video step by step, see the regenerated test and write manual cases (`manual_case.json`
inside the session). It uses the same signed requests as the extension, with a key that expires and
works on the editor only. Details: [docs/recorder.md](docs/recorder.md#local-editor).

## Project-local QA state

Agents and skills come from the plugin, while test results stay in the application being audited:

```text
<target-project>/.qa/
├── config.json
├── run-state.json
├── declared-empty.json
├── inventory/
├── results/
├── findings/
├── reports/
└── evidence/
    ├── screenshots/
    ├── traces/
    └── videos/
```

This prevents data from different applications from being mixed.

## QA agents

The plugin includes:

- `qa-orchestrator`
- `qa-system-discovery`
- `qa-scenario-tester`
- `qa-navigation-auditor`
- `qa-functional-tester`
- `qa-form-tester`
- `qa-workflow-tester`
- `qa-profile-permission-tester`
- `qa-data-integrity-tester`
- `qa-ux-auditor`
- `qa-ui-visual-auditor`
- `qa-responsive-auditor`
- `qa-accessibility-auditor`
- `qa-security-authorization-tester`
- `qa-api-tester`
- `qa-error-resilience-tester`
- `qa-performance-auditor`
- `qa-e2e-generator`
- `qa-session-analyst`
- `qa-coverage-auditor`
- `qa-report-writer`

All agents are domain-agnostic. Product-specific business rules belong in the audit context, not in the core agent definitions.

## Security and secrets

QA Squad is intended only for systems you own or are authorized to test.

- `.env` may be read when the user explicitly authorizes using its credentials.
- secrets must never be copied into findings, screenshots or reports.
- QA Squad blocks writes to sensitive `.env*` files during active audits.
- destructive production testing is not assumed to be allowed.
- screenshots, traces and request/response evidence must be sanitized.

See [SECURITY.md](SECURITY.md).

## Validation

Repository checks:

```bash
python3 scripts/validate_package.py     # structure, frontmatter, cross-references
python3 scripts/check_english_only.py   # English-only gate
python3 tests/run_tests.py              # full test suite
```

With Claude Code installed:

```bash
claude plugin validate ./plugins/qa-squad --strict
claude plugin validate . --strict
```

## Traceability matrix

Coverage is only credible if it can be inspected. The matrix is generated from the
persisted ledger, so it cannot overstate what happened:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli" matrix --format markdown --out .qa/reports/coverage-matrix.md
```

| Area | Role | Menu | Submenu | Feature | Scenario | Test | Status | Evidence |
|---|---|---|---|---|---|---|---|---|
| navigation | admin | Settings | Users | Users | submenu | `profile:admin\|nav:/settings/users` | NOT TESTED | |

Every inventoried item without a persisted result appears as `NOT TESTED`. Any area that
could not be verified is reported as NOT TESTED or BLOCKED, never silently treated as
covered.

## Documentation

| Document | Contents |
|---|---|
| [docs/architecture.md](docs/architecture.md) | Pipeline, coverage model, design rules |
| [docs/agents.md](docs/agents.md) | Agent catalog and shared contract |
| [docs/skills.md](docs/skills.md) | Skill catalog and agent relationships |
| [docs/installation.md](docs/installation.md) | Install, global install, verification |
| [docs/configuration.md](docs/configuration.md) | `.qa/config.json` reference |
| [docs/usage.md](docs/usage.md) | Commands and reading coverage |
| [docs/recorder.md](docs/recorder.md) | Load the recorder extension, record, export, import, convert |
| [docs/artifacts-and-scope.md](docs/artifacts-and-scope.md) | Evidence/failure artifacts, scopes, user-story format, settings |
| [docs/qa-workflow.md](docs/qa-workflow.md) | Phases, evidence, severity |
| [docs/extending.md](docs/extending.md) | Adding agents, skills and categories |
| [docs/troubleshooting.md](docs/troubleshooting.md) | Common problems |

## Requirements

- Claude Code with plugin support
- Python 3.9 or newer
- Node.js / `npx` for the bundled Playwright MCP server
- a browser environment supported by Playwright MCP

## Roadmap

Potential next steps:

- richer HTML/JSON reports
- coverage visualization
- reusable optional domain packs
- PR regression mode
- differential audits between releases
- test-case import/export
- CI/headless execution patterns
- additional browser evidence helpers
- automated evidence sanitization checks

## License

MIT. See [LICENSE](LICENSE).
