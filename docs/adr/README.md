# Architecture decision records

Format: Michael Nygard (Title, Status, Context, Decision, Consequences). Records are numbered and
never rewritten; a changed decision gets a new record that supersedes the old one.

Status "Accepted (recommended default, revisable)" means the maintainer chose the option the roadmap
recommended without a spike or a debate; it can be revisited when new evidence arrives.

| ADR | Decision | Status |
|---|---|---|
| [0001](0001-network-capture-wrapper-vs-debugger.md) | Network and console capture: MAIN-world wrapper by default, `chrome.debugger` opt-in | Accepted |
| [0002](0002-extension-bridge-http-vs-native-messaging.md) | Extension bridge: loopback HTTP daemon with token | Accepted (recommended default, revisable); amended by 0008 |
| [0003](0003-extension-in-monorepo.md) | The extension lives in this repository | Accepted (recommended default, revisable) |
| [0004](0004-no-build-step.md) | No build step, no runtime dependencies | Accepted (recommended default, revisable) |
| [0005](0005-distribution-without-web-store.md) | Distribute without the Chrome Web Store until Phase 3 is stable | Accepted (recommended default, revisable) |
| [0006](0006-editing-ui-served-by-daemon.md) | Editing UI served by the local daemon | Accepted (recommended default, revisable); browser authentication amended by 0010 |
| [0007](0007-video-optional-in-phase-1.md) | Session video is optional in Phase 1 | Accepted (recommended default, revisable) |
| [0008](0008-signed-requests-to-the-daemon.md) | Signed requests: the extension authenticates the daemon (amends 0002) | Accepted (security review decision) |
| [0009](0009-run-uses-the-projects-playwright.md) | `qa-cli run` uses the project's Playwright and keeps its own record | Accepted (recommended default, revisable) |
| [0010](0010-ui-session-keys.md) | The local UI signs with a derived, expiring key valid on UI routes only (amends 0006) | Accepted (recommended default, revisable) |

Context: [docs/specs/001-recorder-roadmap](../specs/001-recorder-roadmap/roadmap.md).
