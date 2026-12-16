# Editor end-to-end run (Playwright MCP)

The roadmap asks for an end-to-end run of the editor itself with the Playwright MCP. It drives a
real Chrome, so it is a manual checklist and not part of `tests/run_tests.py` (CI has no browser for
this repository). The headless parts are covered by `tests/test_ui.py` (daemon, security) and
`tests/ui-core.test.js` (signed client and page logic on a fake DOM that refuses every HTML sink).

## Setup

```bash
SANDBOX=$(mktemp -d)
mkdir -p "$SANDBOX/.qa/sessions"
cp -r tests/fixtures/sessions/sample-login "$SANDBOX/.qa/sessions/"
export QA_SQUAD_CONFIG_DIR="$SANDBOX/config" CLAUDE_PROJECT_DIR="$SANDBOX"
python3 plugins/qa-squad/bin/qa-cli ui --no-open --port 0     # prints the address
```

## Steps (browser tools: navigate, select option, click, evaluate)

1. Navigate to the printed address. Expect: page title `qa-squad editor`, no console error except
   the optional favicon request, no request to any host but `127.0.0.1`.
2. Select `sample-login`. Expect six steps, the generated test and no video panel.
3. Click `Down` on step 3 (`Password`). Expect the order of steps 3 and 4 swapped, the status line
   `Saved...`, `steps.json` swapped on disk, `qa-cli session validate sample-login
   --require-checksums` passing and the generated test filling Password before Email.
4. Select step 5 (`Sign in`), click `Use this selector` on `form > button`. Expect
   `page.locator("form > button").click()` in the generated test and `selector_pinned: true`.
5. Select an Email step, choose `{{faker.internet.email}}`, click `Apply placeholder`. Expect
   `faker.internet.email()` in the test.
6. Select the last step, add an assertion of type `title` with `Dashboard`. Expect
   `toHaveTitle("Dashboard")`.
7. Click `Draft from recording`, fill `Expected result`, click `Save manual case`. Expect
   `manual_case.json` inside the session and `qa-cli suite show` listing it once the session is in a
   suite.
8. Reload the page: it must ask to be opened with `qa-cli ui` (the key is not kept).
9. Stop with `python3 plugins/qa-squad/bin/qa-cli daemon stop`.

Not covered by this run: video synchronization with a real `video.webm` (the fixture has none).
Check it by hand: record a session with video, open it, click a step (the player seeks to
`video_offset_ms`) and play (the step at the current time is highlighted).
