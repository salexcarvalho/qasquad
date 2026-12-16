# Spike: tabCapture + offscreen document + MediaRecorder

Status: code written, measurements pending (manual run required in a real Chrome).

Purpose: measure the main technical risk of Phase 1, video capture, before committing to it
(roadmap section 6, ADR 0007). The spike is a throwaway unpacked MV3 extension in
`spikes/tabcapture/`. It is excluded from the npm package: `package.json` `files` is an allowlist
(`bin`, `.claude-plugin`, `plugins`, README, LICENSE, CHANGELOG) and does not include `spikes/`; a
test in `tests/npm-package.test.js` guards this.

## Questions to answer

1. Does a 5-minute recording finish without lost chunks, and is the downloaded WebM playable?
2. Does recording continue while the service worker is stopped by Chrome (idle for more than
   30 seconds)?
3. Does `getMediaStreamId` work when called from the service worker after a popup click?
4. What are the file size and CPU cost at the default resolution and `timeslice` of 1000 ms?
5. What happens on navigation, tab reload and cross-origin navigation during recording?

## Manual steps

Requirements: Chrome 116 or newer, a page you are allowed to record that contains no credentials or
personal data (for example `https://example.com` or a local test app).

1. Open `chrome://extensions`, enable "Developer mode".
2. Click "Load unpacked" and select the `spikes/tabcapture/` directory of this repository. Pin the
   "qa-squad tabCapture spike" action to the toolbar.
3. Open the page to record in a normal tab and keep it as the active tab.
4. Click the extension action, then "Start". The status shows `"status": "recording"`. If it shows
   an error such as "Extension has not been invoked for the current page", note the exact text:
   it means the capture permission was not granted for that tab and must be solved before Phase 1
   (for example by starting from the action click).
5. Interact with the page for 5 minutes: scroll, click, navigate to another page of the same site,
   reload once. Leave the browser idle for at least 60 seconds in the middle to let the service
   worker stop. Optionally open `chrome://serviceworker-internals` to confirm that the worker was
   stopped while the recording kept running.
6. Open the popup again (the status must still read `recording`, restored from
   `chrome.storage.session`) and click "Stop and download".
7. Chrome downloads `qa-squad-tabcapture-spike-<timestamp>.webm`. Open it in Chrome and in another
   player. Check that it plays from start to end and that the duration is close to 5 minutes.
8. Read the statistics shown in the popup after stopping (`chunks`, `bytes`, `durationMs`,
   `longestChunkGapMs`). Expected for a healthy run: `chunks` close to `durationMs / 1000` and
   `longestChunkGapMs` close to 1000.
9. Repeat once with two tabs: start recording in tab A, switch to tab B, then try to start in tab B.
   Record whether the second start is refused (one stream per tab restriction) and the error text.

## Results template (fill in and append to ADR 0007)

| Item | Result |
|---|---|
| Chrome version and OS | |
| Page recorded | |
| `durationMs` / `chunks` / `bytes` | |
| `longestChunkGapMs` | |
| Playable, duration correct (yes/no) | |
| Recording survived service worker stop (yes/no) | |
| Navigation/reload behavior | |
| Second tab behavior and error text | |
| Observed CPU impact | |
| Decision: video on by default in Phase 1 (yes/no) | |

## Scope and limits

- Video only; tab audio is not captured, because capturing tab audio mutes it for the user unless it
  is routed back, which is a separate concern.
- The spike has no step recording, masking or session format.
- The spike stores no data except the transient recording state in `chrome.storage.session`.
- Delete `spikes/tabcapture/` once the Phase 1 extension contains the proven code.
