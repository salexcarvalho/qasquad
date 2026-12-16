# Session recorder

The `qa-squad-recorder` Chrome extension records a browsing session in your real Chrome and exports
it as a ZIP. `qa-cli session ...` and the `/qa-squad:qa-from-recording` skill turn that ZIP into a
bug report with evidence, a test scenario and a Playwright test. Everything stays on your machine:
the extension has no server, no analytics and no network access of its own.

Phase 1 (this document) has no daemon and no editing UI. The ZIP is the bridge. The plan is in
[the roadmap](specs/001-recorder-roadmap/roadmap.md); the extension design is in
[spec 003](specs/003-recorder-extension/spec.md) and the file format in
[spec 002](specs/002-session-format/spec.md).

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
