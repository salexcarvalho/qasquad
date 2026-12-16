---
name: qa-from-recording
description: "Turns a session recorded by the qa-squad browser extension into a bug report with console, network and step evidence, a test scenario, and a Playwright regression test."
argument-hint: "<session id | path to qa-session-<id>.zip | session folder> [--step N] [--no-bug] [--no-scenario] [--no-test] [--mock-network]"
---

Turn one recorded browser session into evidence, a scenario and a regression test. The session
comes from the `qa-squad-recorder` Chrome extension (format `qa-squad/session/1`, specs under
`docs/specs/002-session-format/` of the qa-squad repository). This skill runs in the main
conversation on purpose: it dispatches `qa-squad:qa-e2e-generator`, and subagents cannot start
subagents.

Arguments: $ARGUMENTS

Everything below uses the CLI that ships with the plugin:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli" session <command>
```

## 1. Prepare the run

A recording needs no coverage ledger. If `.qa/run-state.json` does not exist, or exists and is not
an active audit, open a session-mode run so the Stop hook never asks for coverage:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli" init --mode session --goal "Analyse a recorded session"
```

Never change the mode of an audit run that is already active: tell the user to finish it first, or
work in a different project folder.

## 2. Import and gate (fail closed)

1. If the argument is a ZIP or a folder, import it. The command is idempotent:

   ```bash
   python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli" session import "<zip or folder>"
   ```

   An existing session with different content is refused unless the user agrees to `--force`.
2. Validate it, then rescan it for secrets. Both must pass before anything else happens:

   ```bash
   python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli" session validate "<id>" --require-checksums
   python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli" session mask-check "<id>"
   ```

   If either fails, stop. Report the listed field paths or rules, never print or guess the secret
   value, and tell the user to re-record with masking on or to fix the session. Do not edit the
   session files to make the check pass.

## 3. Understand the session

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli" session show "<id>"
python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli" session steps "<id>"
```

Summarize the timeline in a short list: start URL, number of steps, the user's flow in words,
masked inputs (`<masked>` is a value the recorder deliberately did not keep), console errors and
HTTP status 400 or higher with the step each belongs to. Distinguish observed facts from your
hypotheses. The video, when `capture.video` is true, is `video.webm` inside the session folder:
cite it by the step's `video_offset_ms`, never describe its pixels without watching it.

If `--step N` was given, that is the step of interest. Otherwise the steps with failures in the
table are the candidates; when there are none, say so and continue with the scenario and the test
only. Ask the user which candidate matters when there are several and the choice is not obvious.

## 4. Bug report and finding (unless `--no-bug`)

For each step of interest, ask the user for the severity (`critical|high|medium|low`) and for the
expected result in their own words. Never invent an expectation. Then create the bug in the
existing `docs/qa/bugs/` model:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli" session to-bug "<id>" --step N \
  --severity <level> --expected "<what the user expected>" \
  --classification UNDETERMINED
```

The command refuses invalid or leaking sessions. It writes `docs/qa/bugs/BUG-*/bug.json` and
`BUG-REPORT.md` with the reproduction steps, the console excerpt, the related requests (failing
ones first), the step screenshot when `frames/step-N.jpg` exists, and the video offset. Use
`PRODUCT_DEFECT` as the classification only when the user confirms it; the default is
`UNDETERMINED`. A technical hypothesis goes in `--hypothesis` and stays separate from the facts.

Also record a Finding for each bug, with the bug's evidence paths, following the pattern of
`/qa-squad:qa-record-finding`:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli" finding --title "<short title>" --severity <level> \
  --category "<functional|api|resilience|security|...>" --location "<route>" \
  --actual "<observed fact>" --expected "<expected>" --reproduction "<steps>" \
  --impact "<impact>" --evidence "<path from bug.json evidence>"
```

## 5. Test scenario (unless `--no-scenario`)

Write the recorded flow as a scenario in the format `/qa-squad:qa-test-scenarios` and
`/qa-squad:qa-retest` read, so the bug can be retested later. Use the same ID the bug carries
(`scenario:session:<id>:step-N`, the `scenario_id` of `bug.json`), and build the metadata from the
session instead of quoting it by hand:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli" inventory-add --category scenarios \
  --id "scenario:session:<id>:step-N" --kind recorded --label "<title>" --metadata "$META"
```

`$META` is JSON with `origin` (`session`), `session_id`, `preconditions`, `steps` (one sentence per
step of `session steps`, using each step's `role` and `name`, for example `Click the "Sign in"
button`), and `expected` (the user's words, plus the confirmed assertions of the session). Also
save the same content as Markdown in `.qa/reports/session-<id>-scenario.md`. Masked values are
written as "a valid <field name>", never as the recorded value.

## 6. Playwright test (unless `--no-test`)

Dispatch the `qa-squad:qa-e2e-generator` agent with a self-contained prompt. It does not inherit
this conversation, so include: the session folder path, `steps.json` and `network.har` paths, the
project's test directory and Playwright config if they exist, and these rules:

- Locators come from each step's `role` and `name`: `page.getByRole(role, { name })`. When a step
  has a selector alternative `[data-testid="x"]`, use `page.getByTestId("x")` (and tell the
  user if the project does not configure `testIdAttribute` for another attribute). Fall back to
  `getByLabel` or `getByText` for form fields and text, then to the recorded CSS selector, and
  never to a positional or XPath selector unless nothing else exists. No fixed sleeps.
- Step mapping: the first `navigate` becomes `page.goto(url)`; later `navigate` steps are the
  consequence of an action, so assert them with `expect(page).toHaveURL(...)` instead of
  navigating. `click` and `doubleClick` become `click()` and `dblclick()`; `change` becomes
  `fill()`, `check()`, `uncheck()` or `selectOption()` depending on the role; `keyDown` becomes
  `press()`. A `customStep` named `submit` is informational and is skipped. Steps with `frame`
  indexes use `page.frameLocator(...)` chains.
- Values: a step with `masked: true` or the value `<masked>` is never written into the test. Read
  it from an environment variable named after the field (for example `QA_PASSWORD`), and
  document the variable at the top of the file. Other typed values may be inlined or moved to
  test data. Never read credentials from the session.
- Assertions: emit only assertions with `confirmed: true` (`url` to `toHaveURL`, `title` to
  `toHaveTitle`, `text` to a visible `getByText`, `element_visible` to `toBeVisible`,
  `network_status` to a response check). List unconfirmed assertions (`source: "auto"` or `"ai"`)
  as comments with a short question for the user, and do not turn them on silently.
- Network: by default the test hits the real application. With `--mock-network`, replay the
  recorded traffic with `page.routeFromHAR("<har path>", { url: "**/api/**", notFound:
  "fallback" })`. Warn that response bodies exist in the HAR only when the user enabled "Capture
  response bodies" while recording; without them the replay cannot serve responses and the
  fallback reaches the real server. Never route recorded `Set-Cookie` or `Authorization`
  values; they are `<redacted>`.
- Follow the project's existing test conventions, isolation and data rules from
  `.qa/project-context.md` when present. Run the test once if the environment allows it, report
  the path and the result, and never mark a regression as protected unless it passed.

After the agent returns, check the generated file for recorded secrets
(`python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli" session mask-check` already passed, but a test file is
new output): no `<masked>`, no tokens, no session-only values.

## 7. Close

Close the session-mode run, which needs no `--force`:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli" finish
```

Report to the user: the session id and what it contained, each bug ID with its
`docs/qa/bugs/<id>/BUG-REPORT.md`, the scenario ID, the test file path and whether it passed, the
assertions waiting for confirmation, and any limitation that applies (no video recorded, bodies not
captured, shadow DOM or cross-origin frames not covered, values masked).
