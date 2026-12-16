# Skill catalog

Skills are the invocable entry points. Plugin skills are namespaced, so they are invoked as
`/qa-squad:<skill>`.

## Utility skills

| Skill | Purpose | Backing agent |
|---|---|---|
| `qa-start` | Initialize or resume a persistent audit | none (direct) |
| `qa-status` | Show coverage and audit state | none (direct) |
| `qa-check-coverage` | Query and strictly validate coverage | none (direct) |
| `qa-record-finding` | Required pattern for a traceable finding | none (direct) |
| `qa-coverage-matrix` | Generate the traceability matrix | none (direct) |
| `qa-bugs` | List bugs recorded under `docs/qa/bugs/` | none (direct) |
| `qa-artifacts` | Generate and publish the evidence and failure Artifacts of an execution | none (main conversation) |

## Orchestration skills

| Skill | Purpose | Backing agent |
|---|---|---|
| `qa-full-audit` | Run the complete audit | none (main conversation, orchestrates every agent) |
| `qa-discover-system` | Build the testable universe | `qa-system-discovery` |
| `qa-gap-analysis` | Find untested items and false 100% | `qa-coverage-auditor` |
| `qa-final-report` | Final report, gated on coverage, publishes `docs/qa/` | `qa-report-writer` |
| `qa-generate-e2e` | Regression test generation | `qa-e2e-generator` |
| `qa-retest` | Re-execute the scenario behind a bug and append to its retest history | `qa-scenario-tester` |

## Recording skills

| Skill | Purpose | Backing agent |
|---|---|---|
| `qa-session-audit` | Audit a recorded session with the specialist agents in session-evidence mode and record the findings | none (main conversation; dispatches `qa-session-analyst` and the specialists) |
| `qa-from-recording` | Turn a session recorded by the browser extension into a bug report with console, network and step evidence, a test scenario and a Playwright test | none (main conversation; generates the test through `qa-e2e-generator`) |

## Specialist testing skills

| Skill | Purpose | Backing agent |
|---|---|---|
| `qa-test-navigation` | Menus, submenus, pages, tabs, modals | `qa-navigation-auditor` |
| `qa-test-functional` | Features and CRUD | `qa-functional-tester` |
| `qa-test-forms` | Form validation matrix | `qa-form-tester` |
| `qa-test-workflows` | Journeys and state machines | `qa-workflow-tester` |
| `qa-test-permissions` | Roles and permissions | `qa-profile-permission-tester` |
| `qa-test-data-integrity` | Data consistency | `qa-data-integrity-tester` |
| `qa-test-ux` | UX and information architecture | `qa-ux-auditor` |
| `qa-test-ui` | Visual consistency | `qa-ui-visual-auditor` |
| `qa-test-responsive` | Responsiveness per viewport | `qa-responsive-auditor` |
| `qa-test-accessibility` | Practical accessibility | `qa-accessibility-auditor` |
| `qa-test-security` | Authorized security testing | `qa-security-authorization-tester` |
| `qa-test-api` | API contracts and behavior | `qa-api-tester` |
| `qa-test-resilience` | Error and recovery behavior | `qa-error-resilience-tester` |
| `qa-test-performance` | Performance bottlenecks | `qa-performance-auditor` |
| `qa-test-scenarios` | Detect existing test scenarios, generate when missing, execute | `qa-scenario-tester` |
| `qa-test-goal` | Natural-language goals with explicit oracles and PASS, FAIL or INCONCLUSIVE verdicts; screenshot per step, video per goal, evidence report (HTML and A4 PDF); graduation to scripted E2E | none (main conversation; graduates through `qa-e2e-generator`) |

## Agent and skill relationship

Each specialist skill is a thin, scoped entry point into exactly one agent, passing
`$ARGUMENTS` as the scope. This keeps a single responsibility per agent while letting a user
start any pass directly, without going through the orchestrator.

`scripts/validate_package.py` enforces that every `agent:` referenced by a skill exists, and
that every `skills:` entry referenced by an agent exists.
