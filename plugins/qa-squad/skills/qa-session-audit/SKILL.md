---
name: qa-session-audit
description: "Audits a recorded browser session with the specialist agents in session-evidence mode (API, security, performance, resilience, data integrity, accessibility) and records the findings."
argument-hint: "<session id | path to qa-session-<id>.zip | session folder> [--lens api,security,performance,resilience,data,accessibility] [--propose-assertions]"
---

Audit one recorded session without a browser. The session comes from the `qa-squad-recorder`
extension (format `qa-squad/session/1`) and is read through the `qa-sessions` MCP server or the
`qa-cli session` commands. This skill runs in the main conversation on purpose: it dispatches
several agents, and subagents cannot start subagents.

Arguments: $ARGUMENTS

CLI used below:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli" session <command>
```

## 1. Prepare and gate (fail closed)

1. If `.qa/run-state.json` does not exist, open a session-mode run so the Stop hook never asks for
   coverage. Never change the mode of an audit run that is already active:

   ```bash
   python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli" init --mode session --goal "Audit a recorded session"
   ```

2. Import the argument when it is a ZIP or a folder, then validate and rescan it. Stop when either
   check fails; report the field paths or rules and never print a secret value:

   ```bash
   python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli" session import "<zip or folder>"
   python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli" session validate "<id>" --require-checksums
   python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli" session mask-check "<id>"
   ```

## 2. Triage

Dispatch `qa-squad:qa-session-analyst` with a self-contained prompt: the session id, the instruction to
use the `qa-sessions` MCP tools (or `qa-cli session show|steps|triage`), and the lenses requested in
`--lens` (default: all). It returns a triage list with a lens per candidate. When the agent is not
available, use the deterministic starting point yourself:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli" session triage "<id>" --json
```

Every candidate is an evidence-based lead, not a verdict. A recording with no failing request, no
console error and no slow request has nothing to audit: say so and go to step 5.

## 3. Specialists in session-evidence mode

Dispatch the specialists that own the lenses of the triage, in parallel, each with a self-contained
prompt. They do not inherit this conversation, so include: the session id, the steps and candidates of
their lens, that they work from the recording only (no browser), that values are masked and must
never be guessed, and that findings are recorded with `qa-cli finding` citing the session id, the
step index and the video offset. Their agent files carry a "Session-evidence mode" section.

| Lens | Agent |
|---|---|
| api | `qa-squad:qa-api-tester` |
| security | `qa-squad:qa-security-authorization-tester` |
| performance | `qa-squad:qa-performance-auditor` |
| resilience | `qa-squad:qa-error-resilience-tester` |
| data | `qa-squad:qa-data-integrity-tester` |
| accessibility | `qa-squad:qa-accessibility-auditor` |

A lens with no candidate is skipped, not run for show.

## 4. Findings

Make sure each confirmed candidate exists as a Finding. The triage output already carries the
arguments `qa-cli finding` needs (`title`, `severity`, `category`, `location`, `actual`,
`reproduction`, `impact`, `evidence`):

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli" finding --title "<title>" --severity <level> \
  --category "<category>" --location "<url>" --actual "<observed fact>" \
  --reproduction "<steps>" --impact "<impact>" --evidence "<session:id#step-N ...>"
```

Do not record a candidate twice (an agent may already have recorded it: list `.qa/findings/`). For
a finding that deserves a bug report with the console excerpt, requests and screenshot, offer
`/qa-squad:qa-from-recording <id> --step N`.

## 5. Assertions (only with `--propose-assertions`)

Ask the analyst to propose assertions from the evidence (URL or title after a navigation, text
that appears after an action, the status of the request a step triggered). Each is stored as
`source: ai`, `confirmed: false`:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli" session assert "<id>" --step N --type url --expected "<value>"
```

Show them to the user. Only the user accepts one, with `session confirm "<id>" --step N --index I`;
until then generated tests keep it as a comment. Never confirm an assertion yourself.

## 6. Close

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli" finish
```

Report: the session id, the lenses that ran, the findings recorded (with their IDs), the assertions
waiting for confirmation, and what a single recording cannot prove (no server logs, bodies only when
captured, one run, pixels never checked unless a frame was requested).
