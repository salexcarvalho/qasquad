# Threat model (short): recorder, daemon and recorded data

Scope: the planned MV3 extension, the local daemon, the MCP server and the data they store. This is
a Phase 0 summary; each later spec refines it. Method: list assets, then threats per component with
the planned control and the test that proves it.

## Assets

- Recorded secrets: passwords, tokens, cookies, personal data on screen or in requests.
- Integrity of evidence used in bug reports.
- The user's machine and browser (the daemon is a local network service).

## Trust boundaries

1. Web page (untrusted) to extension content script and MAIN-world wrapper.
2. Extension to daemon over loopback HTTP.
3. Daemon/MCP to disk (`.qa/sessions/`, `docs/qa/`).
4. Session data to agents (LLM context) and to published reports.

## Threats and controls

| ID | Threat | Component | Control | Verified by |
|---|---|---|---|---|
| T1 | A page reads or tampers with recorder state | MAIN-world wrapper | Wrapper only posts events through a one-way channel with a per-session nonce; the page never gets recorder APIs | extension unit tests (F1) |
| T2 | Sensitive value stored in steps, HAR or console | Content script, wrapper | Masking at the source, header/query redaction, fail-closed `session mask-check` | `tests/test_session.py` (F1) |
| T3 | Sensitive value visible in the video | tabCapture | Allowlist, "pause video" control, documented accepted risk | manual checklist (F1) |
| T4 | A web page calls the local daemon (CSRF, DNS rebinding) | Daemon | Loopback bind only, HMAC-signed requests (256-bit key), fixed extension Origin, Host check, restricted CORS | `tests/test_daemon.py` (F2) |
| T5 | Path traversal or arbitrary file access through the daemon | Daemon | Paths confined to the sessions directory, no listing endpoint, size limits | `tests/test_daemon.py` (F2) |
| T6 | Key theft from disk | Daemon config | File mode 0600, constant-time comparison, rotation command; the key is never printed or sent | `tests/test_daemon.py` (F2) |
| T7 | Secrets leak to an agent or published report | MCP, report generator | Responses always masked and paginated; sessions reach `docs/qa/` only after `mask-check` | `tests/test_mcp.py` (F2) |
| T8 | Malicious or malformed imported ZIP (zip slip, huge files) | `session import` | Reject absolute/parent paths, enforce size limits, validate against the schema before use | `tests/test_session.py` (F1) |
| T9 | Over-broad extension permissions | Manifest | Minimal permissions, `optional_*` for webRequest/debugger/hosts, default MV3 CSP | manifest review in each PR |
| T10 | Supply-chain compromise of the extension | Release | No runtime npm dependencies, `SHA256SUMS` of the ZIP, npm provenance | release checklist |
| T11 | Tampered evidence | Session folder | `SHA256SUMS` checked on import and before bug conversion | `tests/test_session.py` (F1) |
| T12 | Port squatting: another local process answers on the daemon port to collect the credential and the recordings | Extension bridge, daemon | No credential on the wire: every request is HMAC-signed (timestamp window, single-use nonce, body digest) and every reply must be signed back; a signed `GET /v1/health` is verified before any session data is sent; pairing never sends the code and the daemon must prove it knows it before the key is accepted; an untrusted peer ends in the ZIP fallback with a warning (ADR 0008) | `tests/test_daemon.py`, `extension/tests/bridge.test.js` (impostor server, impostor pairing) |
| T13 | An MCP `generate_test` write follows a symlink or a hard link, or leaves the project, and overwrites another file | MCP server | `directory` resolved and required inside the project, plain file names only, symlink targets refused, `O_NOFOLLOW`, `O_EXCL` without `overwrite`, multi-link files never truncated | `tests/test_mcp.py` (F2) |

## Accepted risks

- A process running as the same user can read `daemon.json` (the signing key) and `pairing.json`
  (the code while it is valid); it can already read the recordings. Loopback traffic is not
  encrypted, but it carries no credential and every request is bound to its signature (ADR 0008).

- Pixels in a recorded video cannot be masked in Phase 1.
- The wrapper can be bypassed by a page that captures `fetch` before it is installed; the coverage
  gap is documented per capture mode (ADR 0001).

## Out of scope

- Hosted storage, multi-tenant access control and any cloud component.
