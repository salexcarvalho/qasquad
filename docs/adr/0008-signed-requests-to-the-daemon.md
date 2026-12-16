# 0008. Signed requests: the extension authenticates the daemon

Status: Accepted (security review decision; amends the authentication part of [ADR 0002](0002-extension-bridge-http-vs-native-messaging.md))

## Context

ADR 0002 authenticated the extension to the daemon with a Bearer token. A security review found the
opposite direction was open: the extension sent `Authorization: Bearer <token>` to
`http://127.0.0.1:<port>` without knowing who answered. Any local process that binds the port
before the daemon (port squatting) could read the token and every recorded session, and then
impersonate the extension to the real daemon.

Options considered:

- Keep the Bearer token and ask the daemon for a proof first (challenge/response before sending the
  token): two round trips, and the token still crosses the wire once it is trusted.
- TLS with a pinned certificate: a certificate store and pinning for a loopback service, a new
  moving part per OS.
- Sign every request with a shared secret (HMAC) and require a signed reply: the secret never
  crosses the wire, replay and tampering are covered, and it needs only the standard library on the
  daemon and WebCrypto in the extension (no dependency, no build step: ADR 0004).

## Decision

Replace the Bearer token with a 256-bit shared **key** and an HMAC-SHA256 signature on every request
and every reply. The key never travels in a request.

Request headers (all required on every route except pairing and an unsigned health probe):

| Header | Value |
|---|---|
| `X-QA-Timestamp` | Unix seconds; the daemon accepts +/- 120 s |
| `X-QA-Nonce` | 16 random bytes, hex; a nonce is accepted once inside the window |
| `X-QA-Content-SHA256` | SHA-256 of the body, hex (the empty digest when there is no body) |
| `X-QA-Signature` | `HMAC-SHA256(key, "qa-squad-request-v1" LF method LF target LF timestamp LF nonce LF digest)` |

`target` is the request path with its query string exactly as sent, so `?index=N` cannot be changed.
The daemon verifies the signature first (`hmac.compare_digest`), then the window, then the nonce; a
body that does not match the signed digest is refused with 401 and any partial file is removed. The
daemon streams large bodies, so the digest is checked as the bytes arrive, not buffered.

Reply header on every reply to a verified request: `X-QA-Response-Signature =
HMAC-SHA256(key, "qa-squad-response-v1" LF request nonce LF status LF sha256(reply body))`, exposed
through `Access-Control-Expose-Headers`. Binding the request nonce makes a captured reply useless for
any other request. The extension refuses a missing or wrong reply signature
(`DaemonUntrusted`) and falls back to the ZIP with a warning. Before the first byte of a session
leaves, it sends a signed `GET /v1/health` and verifies the reply; a peer that cannot sign receives
only that probe (a timestamp, a nonce and a signature).

Pairing keeps the short single-use code but never sends it:

1. The extension sends `client_nonce` and `proof = HMAC(code, "qa-squad-pair-client-v1" LF client_nonce)`.
2. The daemon checks the proof against the code it stored (`pairing.json`, mode 0600, 5 minutes, 5
   wrong attempts) and replies `{server_nonce, wrapped_key, proof}` where `wrapped_key = key XOR
   HMAC(code, "qa-squad-pair-wrap-v1" LF client_nonce LF server_nonce)` and `proof =
   HMAC(code, "qa-squad-pair-server-v1" LF client_nonce LF server_nonce LF wrapped_key)`.
3. The extension accepts the key only if the daemon's proof verifies, so an impostor that does not
   know the code cannot hand it a key of its own.

The code grows from 8 to 12 characters (60 bits) because the proof is verifiable material: an
impostor on the port sees the client proof and could try the code offline, and 40 bits would be
cheap to search. Even a recovered code gives the impostor nothing from the real daemon unless it can
also reach it before the code expires.

The CLI never prints the key: `daemon token` becomes `daemon key` (`--pair` prints a pairing code,
`--rotate` replaces the key and prints a new code). `qa-cli daemon stop` signs its shutdown request.
Raw `curl` access with a Bearer token no longer exists; signed requests are the only way in.

## Consequences

- A process squatting on the port learns nothing secret and gets no session data; the extension
  reports it and exports the ZIP.
- Tampering with a path, query, method or body in flight, replaying a request, and replaying a
  reply are all rejected. Clock skew over 120 s breaks signing; the 401 message names the clock.
- The extension and daemon must implement the same canonical strings; `tests/test_daemon.py` and
  `extension/tests/bridge.test.js` pin them, and the latter runs the extension client against the
  real daemon.
- The key and the pairing code are stored in files readable only by the user. A process running as
  the same user can read them; that is outside this threat model (it can also read the recordings).
- Loopback traffic is not encrypted. An attacker who can sniff loopback already runs with elevated
  rights; the signature still prevents injection and replay, and the key is not on the wire.
- Native Messaging (ADR 0002) stays the re-evaluation target before a Chrome Web Store submission.
