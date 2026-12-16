# tabCapture spike (throwaway)

Spike for roadmap Phase 0: records the active tab to WebM using `chrome.tabCapture`, an offscreen
document and `MediaRecorder`, then downloads the file. It exists to measure the main technical risk
of Phase 1 (video). It is NOT part of the product, is not shipped in the npm package (`package.json`
`files` is an allowlist and does not include `spikes/`), and may be deleted once the numbers are in
[the spike notes](../../docs/specs/001-recorder-roadmap/spike-tabcapture.md).

Load it unpacked from `chrome://extensions` (developer mode) and follow the manual steps in the
spike notes. Do not record pages with real credentials or personal data.
