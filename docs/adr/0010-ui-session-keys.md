# 0010. The local UI signs with a derived, expiring key

Status: Accepted (recommended default, revisable); amends the browser part of [ADR 0006](0006-editing-ui-served-by-daemon.md) and builds on [ADR 0008](0008-signed-requests-to-the-daemon.md)

## Context

ADR 0006 said the page would get a token in the opening URL and then a `SameSite=Strict` cookie.
ADR 0008 then removed the bearer token: every request carries an HMAC-SHA256 signature and every
reply is signed back, and the key never crosses the wire. A web page cannot sign without a key, and
the daemon key must not end up in the browser history, a bookmark or a page script. The page also
cannot rely on a cookie: a cookie is a bearer credential that a squatting process or a cross-site
request could use, which is the weakness ADR 0008 removed.

Options considered:

- Put the daemon key itself in the address fragment: simple, but the key that can upload sessions,
  stop the daemon and read everything would sit in the history and in page memory for good.
- Keep the cookie of ADR 0006: re-introduces a replayable credential and CSRF surface.
- Pair the page like the extension (code, proofs): a second interactive step for a person who
  already ran a command on the same machine.
- Derive a key from the daemon key for one expiry time and for one daemon run (a random salt kept in
  the daemon's memory), pass it in the fragment, scope it to the UI routes and sign every request
  with it as before.

## Decision

`qa-cli ui` reads the daemon key from the private config file (it never prints it), picks an expiry
(1 hour by default, 8 at most with `--ttl-minutes`) and asks the running daemon for the key with a
signed `POST /v1/ui-key {"expires": N}` (daemon key only; a UI key is refused there). It prints
`http://127.0.0.1:PORT/ui#k=<hex>&e=<expiry>` with
`k = HMAC-SHA256(daemon key, "qa-squad-ui-key-v1" LF expiry LF salt)`, where `salt` is 32 random
bytes generated when the daemon starts and never written anywhere. The key is only ever sent in the
body of a reply the daemon signs, and the command checks that signature before it prints anything, so
a process squatting on the port can neither answer nor learn a key. The fragment is not sent to any
server; the page reads it, removes it from the address bar and keeps it in memory only.

Every request of the page is signed exactly as in ADR 0008 (same canonical string, timestamp window,
single-use nonce, body digest) with `k`, plus the header `X-QA-UI-Expires: <expiry>`. The daemon
recomputes `k` from its key, its salt and that header, so an altered expiry gives a different key and
fails the signature; an expiry in the past or more than 8 hours ahead is refused. Replies are signed with `k`
and the page refuses a 2xx reply whose signature does not verify.

A UI key is accepted on `/v1/ui/` routes only. Health, shutdown, upload and every extension route
answer 403 to it, so a leaked UI key cannot stop the daemon or write a new session; it can read and
edit the stored sessions until it expires. `daemon key --rotate` invalidates every UI key at once,
and so does any daemon restart (a new salt).

### What this guarantees

- The daemon's identity is checked when the address is printed: nothing but a process that holds the
  daemon key can produce a working key. That is the whole guarantee; `/ui` itself is public, so the
  page cannot prove who serves it.
- The residual risk is a later one: if the daemon stops and another process takes the fixed port,
  that process serves its own `/ui` and could read `#k=` when someone reopens the address from the
  browser history. The salt bounds it: after a restart, a rotation or the expiry (1 hour by default)
  the old key opens nothing, and a squatter learns nothing it can use against a new daemon. The
  command says so: do not reopen the address from the history; run `qa-cli ui` again.
- Opening the browser does not put the key in the command line (and so not in `ps`). The command
  writes a page that only redirects to the address (mode 0600, in `ui-open/` of the config folder,
  mode 0700), starts the browser with that page's `file://` path, and a detached helper deletes the page
  after 30 seconds; stale pages (a killed command, a suspended machine) are swept on the next run.
  The page is readable by the same user only, who can read the daemon key file anyway. The address is
  still printed for browsers that cannot read the page (a sandboxed one); `--no-open` skips the page.

The page and its three static files are public (they hold no data) and carry a strict
Content-Security-Policy. Same-origin requests carry the daemon's own `Origin`; under `/v1/ui/` the
daemon requires it on writes, refuses any other origin and any cross-site `Sec-Fetch-Site`, and
refuses the page's origin on the extension's routes. The signature is the CSRF defence; the origin
rules are a second layer.

## Consequences

- No credential that works outside the UI, and none that outlives its expiry, ever reaches the
  browser; the daemon key stays in `~/.config/qa-squad/daemon.json` (mode 0600).
- The address printed by `qa-cli ui` is a secret for its lifetime: it is in the terminal output, and
  in the browser history until it expires or the daemon restarts. The command says so.
- Reloading the page loses the key; run `qa-cli ui` again. A deliberate trade for not keeping a
  credential in `sessionStorage`.
- The extension and the UI cannot call each other's routes even with a valid signature.
- The JavaScript client (`plugins/qa-squad/bin/ui/core.js`) and the daemon must agree on the
  canonical strings; `tests/ui-core.test.js` runs the client against the real daemon.
- Native Messaging or a Web Store extension (ADR 0002, ADR 0005) would be the place to revisit a
  browser-side credential if the editor ever moves into the extension.
