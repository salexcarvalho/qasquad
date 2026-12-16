# Session recorder

The `qa-squad-recorder` Chrome extension records a browsing session in your real Chrome and exports
it as a ZIP. `qa-cli session ...` and the `/qa-squad:qa-from-recording` skill turn that ZIP into a
bug report with evidence, a test scenario and a Playwright test. Everything stays on your machine:
the extension has no server, no analytics and no network access of its own.

Phase 1 exports a ZIP; Phase 2 adds an optional local daemon, an MCP server and test generators (see
"AI bridge" below); Phase 3 adds suites, `qa-cli run` and a CI template (see "Suites, runs and CI"
below) and a local editor with manual cases (see "Local editor" below). The plan is in
[the roadmap](specs/001-recorder-roadmap/roadmap.md); the extension design is in
[spec 003](specs/003-recorder-extension/spec.md) and the file format in
[spec 002](specs/002-session-format/spec.md); the AI bridge is specified in
[spec 004](specs/004-recorder-ai-bridge/spec.md); suites, runs and the CI template are specified in
[spec 005](specs/005-recorder-suites-and-runs/spec.md); the editor and manual cases are specified in
[spec 006](specs/006-recorder-local-ui-and-manual-cases/spec.md).

## Install the extension ("Load unpacked")

The extension is not on the Chrome Web Store ([ADR 0005](adr/0005-distribution-without-web-store.md)).

```bash
npx @salexcarvalho/qasquad install-extension          # copies it to ~/.qa-squad/recorder-extension
npx @salexcarvalho/qasquad install-extension --dest ~/tools/qa-recorder
```

From a clone of this repository you can also load the `extension/` folder directly.

1. Open `chrome://extensions` and turn on **Developer mode**.
2. Choose **Load unpacked** and select the printed folder (Chrome 116 or newer).
3. Pin the "qa-squad recorder" icon to the toolbar.

The extension ID is fixed by the `key` in the manifest: `mohfnagkifebchacloljnlbkllcocpdn`.

## Record

1. Open the page you want to test in a normal tab. Sign in first if the flow starts after login.
2. Click the extension icon. The domain list is pre-filled with the current host; edit it if
   needed. `example.com` allows that host, `*.example.com` allows its subdomains, `localhost:3000`
   pins a port. Only listed domains are ever recorded.
3. Choose the options (all off by default except the masking rules, which are always on):

   | Option | What it does | Risk |
   |---|---|---|
   | Record tab video | WebM of the tab, steps carry `video_offset_ms` (experimental, ADR 0007) | pixels cannot be masked |
   | Capture a screenshot per step | `frames/step-N.jpg`, used as bug evidence | pixels cannot be masked |
   | Capture response bodies (masked) | request and response text bodies in the HAR, JSON keys such as `password`, `token`, `secret`, `authorization` masked, 8000 characters at most | personal data in bodies |
   | Mask every typed value | no typed value is stored at all | tests need parameters for every field |

4. Click **Start recording**. Chrome asks for access to the listed domains (once per domain). A red
   `REC` badge shows on the icon and a small "REC qa-squad" pill appears at the top right of the
   page while recording.
5. Use the application. The popup lists the latest steps and counts console lines and requests.
   Optional assertions: **Assert URL** (current URL), **Assert selected text** (select text on the
   page first) and **Assert element** (then click the element). The recorder also suggests a URL
   assertion after every navigation and a text assertion when the page heading changes.
6. Click **Stop recording**. Closing the recorded tab stops it too.
7. Under **Saved recordings** click **Export ZIP**. The file is `qa-session-<id>.zip`. Export is
   refused when the extension's own self-check still finds an unmasked value.

What is recorded: clicks and double clicks, committed value changes (`change`), Enter, Tab and
Escape, programmatic form submits, page loads and SPA route changes (`pushState`, `replaceState`,
`popstate`, `hashchange`), console output, `window.onerror`, unhandled rejections, and `fetch` and
`XMLHttpRequest` traffic. Not recorded: WebSocket frames, static resources loaded by the browser
(images, scripts, CSS), requests made before the page scripts ran, `input` keystrokes (only the
committed value), shadow DOM `change` events and other tabs or windows. Sub-frames of allowed
domains are recorded; cross-origin frames need their own domain in the list.

## Import and convert

```bash
CLI="python3 <plugin>/bin/qa-cli"      # inside Claude Code: python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli"
$CLI session import qa-session-<id>.zip
$CLI session validate <id> --require-checksums
$CLI session mask-check <id>
$CLI session steps <id>
$CLI session to-bug <id> --step 5 --severity high --expected "Widgets load"
```

Or let the skill do all of it, including the scenario and the Playwright test:

```text
/qa-squad:qa-from-recording qa-session-<id>.zip --step 5
```

| Command | Result |
|---|---|
| `session import <zip\|dir>` | validates and stores `.qa/sessions/<id>/`; the same content again prints `unchanged:<id>`; different content needs `--force` |
| `session validate <id\|dir>` | schema, required fields of element steps, references, video consistency, `SHA256SUMS`; exit 2 on any problem, each message starts with the field path |
| `session mask-check <id>` | independent rescan for unredacted headers, query parameters, body fields, cookies, unmasked password-like steps and secret shapes (JWT, bearer tokens, private keys, formatted CPF); exit 2 when anything is found; values are never printed |
| `session list`, `show`, `steps` | inspect sessions, with `--json` |
| `session to-bug <id> --step N` | refuses invalid or leaking sessions; writes `docs/qa/bugs/BUG-*/` with the reproduction steps, console excerpt, requests (failing first), screenshot and video offset |

An archive is rejected when a member path is absolute or contains `..`, when it holds a symbolic
link or a file that is not part of the format, when it is larger than `--max-mb` (default 500), or
when `SHA256SUMS` is missing or does not match.

`qa-cli init --mode session` opens a run that the Stop hook never gates on coverage, so analysing a
recording does not require the inventory workflow. `qa-cli finish` then closes it without `--force`.

## Manual test checklist

Use the demo application, or any application you are allowed to test. Never record real
credentials or personal data.

```bash
python3 examples/recorder-demo/server.py          # http://localhost:8765/, Ctrl+C to stop
```

1. Load the extension, open `http://localhost:8765/`, start a recording with the domain
   `localhost:8765` and every option on.
2. Sign in with any e-mail and any password, add two items, delete one, click **Load widgets**
   (it fails with HTTP 500 and a console error on purpose), stop and export.
3. In a new folder run `session import`, `session validate` and `session mask-check`: all pass, and
   the password you typed appears nowhere (`grep -r` the extracted ZIP for it).
4. `session steps <id>` shows the failing step with one console error and one HTTP 500.
   `session to-bug <id> --step <that step>` creates a bug whose evidence lists the console excerpt,
   the requests and the screenshot.
5. Import the same ZIP again: `unchanged:<id>`.
6. With video on, open `.qa/sessions/<id>/video.webm` in Chrome: it plays and its length is close
   to the recording. Record for more than five minutes with an idle minute in the middle to check
   that the service worker stopping does not lose steps or video.
7. Run `/qa-squad:qa-from-recording <id>` and run the generated Playwright test against the demo
   application.
8. Start a recording on a domain, then browse to a domain that is not in the list in the same tab:
   no step, console line or request of the second domain appears in the session.

## Privacy and limits

- Masked at the source, before anything is stored: `type=password`, `autocomplete` values for
  passwords, one-time codes and cards, elements inside `data-qa-mask`, fields whose name, id or
  label contains `password`, `secret`, `token`, `otp`, `cvv` and similar, and typed values that
  look like JWTs, card numbers (Luhn) or formatted CPF numbers.
- Redacted in the HAR: `Authorization`, `Cookie`, `Set-Cookie`, `Proxy-Authorization`,
  `X-API-Key`, `X-Auth-*`, `X-CSRF-Token`, URL credentials and query parameters such as `token`,
  `key`, `signature`, `access_token`.
- Video and screenshots show whatever is on screen. Do not record screens with personal data; the
  extension warns about it and only records them on request.
- The MAIN-world wrapper does not see requests the page made before it was installed, WebSocket,
  or resources the browser loads itself ([ADR 0001](adr/0001-network-capture-wrapper-vs-debugger.md)).
  A page that captures `fetch` before the recorder runs, or replaces it later, can hide traffic.
- A recording is stored in the browser's IndexedDB until you delete it from the popup. A session
  that was never stopped (browser closed) is not recoverable in Phase 1.

## AI bridge: daemon, MCP and generated tests

### Daemon (no more ZIP step)

```bash
CLI="python3 <plugin>/bin/qa-cli"
$CLI daemon start        # background, 127.0.0.1:47615; prints a pairing code (valid 5 minutes, single use)
$CLI daemon status       # running or stopped, port, sessions folder, config file mode; never the key
$CLI daemon key --pair   # a new pairing code (12 characters)
$CLI daemon key --rotate # replaces the signing key and prints a new code; extensions must pair again
$CLI daemon stop
```

`start` stores sessions under the project's `.qa/sessions/` (`--sessions-dir` changes it, `--port 0`
picks a free port). The signing key lives in `~/.config/qa-squad/daemon.json` (mode 0600; the
`QA_SQUAD_CONFIG_DIR` environment variable moves the folder), the log in `daemon.log` next to it
(method, path and status only; never headers, bodies or keys).

Pair once: open the extension options page (popup, "Daemon settings"), keep the port, paste the code
and press **Pair**. From then on a finished recording is sent when you stop it, and every saved
recording gets a **Send** button. When the daemon cannot be used (down, signature refused, server error,
or the process on the port cannot prove it is your daemon) the extension downloads the ZIP and the
popup says why. Choose "Export a ZIP only" in the options to turn the daemon mode off, or **Forget
key** to unpair. **Test connection** reports "verified" only when the daemon signs its reply.

How the bridge authenticates (ADR 0008): the extension and the daemon share a 256-bit key that is
never sent. Every request carries `X-QA-Timestamp`, `X-QA-Nonce`, `X-QA-Content-SHA256` and
`X-QA-Signature` (HMAC-SHA256 over method, path and query, timestamp, nonce and body digest), and
every reply carries `X-QA-Response-Signature`. The extension verifies a signed `GET /v1/health`
before it sends anything from a session, so a program that grabbed the port first gets nothing and
the recording is exported as a ZIP. The pairing code is not sent either: the extension sends a proof
of it, the daemon answers with a proof and the key wrapped with the code. There is no Bearer token
and no `curl` shortcut; scripts must sign their requests (`qa_daemon.sign_headers`).

What the daemon refuses (each case has a test in `tests/test_daemon.py`): a request with a missing or
wrong signature, a timestamp more than 120 seconds off, a repeated nonce or a body that differs from
the signed digest (401); a valid signature with an `Origin` other than the extension, including `null` (403); a `Host`
other than `127.0.0.1:<port>` or `localhost:<port>` (403); `..`, encoded separators or backslashes in
a path (400); a body over the limits (413); a bind to anything but the loopback address; a session that
fails validation, checksums or mask-check (422, nothing stored); a second upload of the same id with
different content (409, unless `force`).

### MCP server for agents

The plugin registers `qa-sessions` in `plugins/qa-squad/.mcp.json` (stdio, Python standard library,
reads `.qa/sessions/` from disk, no daemon needed). Set `QA_SESSIONS_DIR` to read another folder.

| Tool | Result |
|---|---|
| `list_sessions` | ids, titles, step counts (paginated) |
| `get_session` | summary with the failure signals |
| `get_steps` | steps with locators, assertions, per-step counts (`step` selects one) |
| `get_network` | requests; filters `status` (`500`, `>=400`, `5xx`), `domain`, `step`; `include_headers`, `include_bodies` are opt-in |
| `get_console` | lines at or above `level`; filter `step` |
| `get_frames` | the screenshot list; one image with `step` and `include_data` (pixels cannot be masked) |
| `create_bug_from_session` | runs `qa-cli session to-bug` (validation and mask-check first) |
| `generate_test` | code for a framework; `write: true` writes inside the project (never through a symbolic link, never outside it; `overwrite` is needed to replace a file) |

Every list has `offset`, `limit` (default 25, at most 100), `total`, `next_offset` and `truncated`;
no response is larger than 60000 characters. A session that fails validation or mask-check is
refused by every tool, and every returned string passes the secret patterns again.

### Generated tests

```bash
$CLI session gen <id> --framework playwright      # also gherkin, cypress, selenium, robot
$CLI session gen <id> --framework robot --out tests/e2e/   # a folder or a file; --out - prints
```

Default location: `tests/qa-recorded/<id>.<ext>`. Locators prefer test id, then role and name, then the
recorded CSS or XPath. Masked values are read from `QA_<FIELD>` environment variables (the header lists
them). A step with `value_template: "{{faker.internet.email}}"` becomes the framework's Faker call; the
header names the library to install in the target project (`@faker-js/faker`, `faker`,
`robotframework-fakerlibrary`). Only assertions with `confirmed: true` become code.

```bash
$CLI session triage <id>                     # finding candidates: failing requests, console errors, slow requests
$CLI session assert <id> --step 5 --type text --expected "Welcome back"   # source ai, confirmed false
$CLI session confirm <id> --step 5 --index 1                                # you accept it
```

`/qa-squad:qa-session-audit <id>` chains triage and the specialist agents (API, security, performance,
resilience, data integrity, accessibility) in session-evidence mode, and `/qa-squad:qa-generate-e2e
--session <id> --framework <name>` generates and reviews a test.

### Manual test checklist (Phase 2)

1. `daemon start`, then `daemon status`: running, mode `0o600`, no key in the output.
2. Load the extension, open its options page, pair with the printed code. A second use of the same code
   must fail.
3. Record on the demo app (`python3 examples/recorder-demo/server.py`), stop: the popup says the session
   was sent, and `session list` shows it. Check `session validate <id> --require-checksums` and that the
   video (when recorded) plays.
4. `daemon stop`, record again, stop: a ZIP is downloaded and the popup explains the fallback.
5. Start the daemon, then rotate the key (`daemon key --rotate`): sending fails over to the ZIP
   until you pair again.
   Port squatting check: stop the daemon, run `python3 -m http.server 47615 --bind 127.0.0.1` in an
   empty folder, press **Test connection** (it must say a process answers but could not prove it is
   your daemon), then record and stop: a ZIP is downloaded, the warning names the unsigned reply and
   the squatter's log shows no request carrying session data.
6. In Claude Code, check `/mcp` lists `qa-sessions`, ask the agent for the failing requests of a
   session and confirm the answer cites the step.
7. `session gen <id> --framework playwright`, set the `QA_` variables, run the test against the demo app.
8. If Chrome asks for local network access for the extension, allow it.

## Suites, runs and CI

A suite is a named list of recorded sessions and committed generated tests, stored in
`.qa/suites/<slug>.json`.

```bash
CLI="python3 <plugin>/bin/qa-cli"
$CLI suite create smoke --title "Smoke" --tag ci       # slug: lowercase letters, digits, hyphens
$CLI suite add smoke sample-login                       # a session you imported
$CLI suite add smoke --test tests/qa-recorded/login.spec.js --tag fast   # a committed Playwright test
$CLI suite list [--tag ci] [--json]
$CLI suite show smoke
$CLI suite remove smoke sample-login                    # one entry; --test PATH for a test
$CLI suite remove smoke --delete-suite                  # the whole suite
```

Paths are checked: project-relative, no `..`, no symbolic link on the way, a name like `x.spec.js`.

```bash
$CLI run smoke [--tag fast] [--base-url http://127.0.0.1:3000] [--video on|off|retain-on-failure] \
               [--trace on|off|retain-on-failure] [--retries 0] [--workers 1] [--timeout 1800]
```

`run` generates a Playwright test for every session of the suite, then runs everything once with the
Playwright Test that your project already has (`npx --no-install playwright test`). It installs
nothing: without `npx`, or without `@playwright/test` in the project, it stops with exit code 3 and
says what to install (`npm i -D @playwright/test`, `npx playwright install chromium`). Set the `QA_<FIELD>`
variables that the generated tests list in their header (masked values are never written). Exit
codes: 0 every item passed, 1 some item failed or was blocked, 2 usage or suite error, 3 runner
unavailable. `QA_BASE_URL` is the default of `--base-url`.

The result is a new folder `docs/qa/executions/<id>/`: `execution.json`, `manifest.json` (schema
`qa-squad/manifest/1`, read by `qa_artifact_report.py`), `scenarios/<item>/result.json`, `tests/` (what
ran), `runner/` (configuration and Playwright JSON report) and `artifacts/` (video, trace, screenshots).
A failed test becomes a `FAIL` item plus a Finding with the cleaned failure message and the evidence
paths. The `.qa/` coverage ledger is not changed ([ADR 0009](adr/0009-run-uses-the-projects-playwright.md)).
Video and trace are binary and are not sanitized: review them before publishing `docs/qa/`, or use
`--video off --trace off`.

```bash
$CLI ci-template github --suite smoke      # writes .github/workflows/qa-squad-e2e.yml
$CLI ci-template github --out - --qasquad-version 0.9.0
```

The workflow runs on `pull_request` and manually, with `contents: read`, actions pinned to a commit
and no secret value. It installs your dependencies, the pinned `@salexcarvalho/qasquad` (no install
scripts) and the Playwright browser, runs the suite with `--trace off --video off` and uploads `docs/qa/executions/` (kept 7 days). Traces and videos record typed values, including secrets, so keep them off in CI: turning them on exposes those values in the downloadable artifact. Set the
repository variable `QA_BASE_URL` and map each `QA_<FIELD>` secret in the `env:` block (a commented
example is there). The repository must contain `.qa/suites/` and the sessions, or, smaller, the
generated tests added with `suite add --test`. Pin a qasquad release that includes `run`.

### Manual test checklist (Phase 3a)

1. In a project with `@playwright/test` installed and the demo app running
   (`python3 examples/recorder-demo/server.py`), import the sample session or record one, then
   `suite create smoke` and `suite add smoke <id>`.
2. `run smoke` with the `QA_` variables set: exit code 0, `docs/qa/executions/<id>/manifest.json`
   exists and `artifacts/` holds a video when you pass `--video on`.
3. Break the app (or change an expected text) and run again: exit code 1, a `FAIL` item, a Finding and a
   video and trace for the failure.
4. Rename `node_modules/@playwright` and run again: exit code 3 and no new execution folder.
5. `ci-template github --suite smoke`, commit the file on a branch and open a pull request: the job
   passes (or fails with a clear Playwright message).

## Local editor

`qa-cli ui` opens an editor for the recordings in `.qa/sessions`. It is a page served by the daemon
at `http://127.0.0.1:PORT/ui`: no CDN, no font, no analytics, no build step (the scripts are in
`plugins/qa-squad/bin/ui/`). It works offline.

```bash
$CLI ui                       # starts the daemon when needed, prints the address and opens the browser
$CLI ui --no-open --ttl-minutes 60
```

The address ends in `#k=<key>&e=<expiry>`. The key is derived from the daemon key and a salt the
daemon makes at start, lasts 1 hour by default (8 at most) and works on the editor only: it cannot stop
the daemon or upload a session ([ADR 0010](adr/0010-ui-session-keys.md)). Treat the address as
private while it is valid; the page removes it from the address bar and keeps the key in memory, so a
reload needs `qa-cli ui` again. `daemon key --rotate` and any daemon restart end every editor key, so
never reopen the address from the browser history; run `qa-cli ui` again. The command refuses to print
an address when the process on the daemon port cannot prove it holds the daemon key. The browser is
started with a short-lived redirect page in `~/.config/qa-squad/ui-open/`, not with the address, so
the key does not show in `ps`; use `--no-open` and paste the address if your browser cannot read it.

What the editor does (each save validates the whole session, refreshes `SHA256SUMS` and puts every
file back if anything fails; a value that looks like a secret is refused):

| Action | Effect on the files |
|---|---|
| Up / Down on a step | reorders `steps.json`; `step_ref` in `console.jsonl`, `network.har` and `manual_case.json` follow the step |
| Use this selector | moves the alternative first and sets `selector_pinned`; the generated test uses it instead of role and name |
| Save value / Apply placeholder | sets `value` or `value_template` (`{{faker.internet.email}}`, resolved by the generated test); masked values cannot be edited |
| Insert assertion | adds `{source: user, confirmed: true}`; the test asserts it |
| Delete step | removes it; references to it become `null` |

The page shows, for each step, its video offset, the console lines and network requests recorded
during it, and the test the generators produce from the current steps (any framework). With a video
(`capture.video`), selecting a step seeks the player to the step's offset and the step at the current
time is highlighted. A session that fails validation or mask-check is not shown.

### Manual cases

The "Manual case" panel writes `manual_case.json` in the session folder: a title, optional
description, steps (action, optional expected result, optional link to a recorded step) and the
expected result. "Draft from recording" fills the steps from the recorded ones. The file follows
[manual-case-1.schema.json](schemas/manual-case-1.schema.json), is part of `SHA256SUMS` and is
validated with the session. `qa-cli suite show <suite>` marks the session entries that have a case.
Do not put passwords or tokens in a case; text that looks like a secret is refused.

### Manual test checklist (Phase 3b)

The step-by-step run with the Playwright MCP is in [tests/e2e/README.md](../tests/e2e/README.md).
In short: `qa-cli ui`, open the address, reorder two steps, pin a selector, apply a Faker placeholder,
insert an assertion, save a manual case, then `session validate <id> --require-checksums` passes and
`session gen <id> --framework playwright` shows every change. For video, record with "Record tab
video", import the session and check the seek and the highlight.
