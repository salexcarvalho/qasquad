/*
 * Bridge to the local qa-squad daemon (ADR 0002, signed requests: ADR 0008). Pure functions over an
 * injected `fetch`, so the same file runs in the popup, the options page and `node --test`. The
 * daemon listens on loopback only; the extension never talks to any other host.
 *
 * Another process could squat on the daemon port, so the shared 256-bit key is never sent: every
 * request carries an HMAC-SHA256 signature, and every reply must carry one back. A reply that is
 * missing or wrong means the peer does not hold the key, and nothing else is sent to it. Pairing
 * does not send the code either: both sides prove they know it and the key arrives wrapped with it.
 * The key lives in chrome.storage.local, which web pages cannot read.
 */
(function (root) {
  "use strict";
  const isNode = typeof module === "object" && module.exports;

  // The daemon binds this address and no other: it is the whole network surface of the bridge.
  const LOOPBACK_HOST = "127.0.0.1";
  const DEFAULT_PORT = 47615;
  const SETTINGS_KEY = "qa.bridge";
  const KEY_PATTERN = /^[0-9a-f]{64}$/;
  const PAIR_PATH = "/v1/pair";
  const HEALTH_PATH = "/v1/health";
  const SERVICE_NAME = "qa-squad-daemon";
  const NONCE_BYTES = 16;
  const HEADER_TIMESTAMP = "X-QA-Timestamp";
  const HEADER_NONCE = "X-QA-Nonce";
  const HEADER_DIGEST = "X-QA-Content-SHA256";
  const HEADER_SIGNATURE = "X-QA-Signature";
  const HEADER_RESPONSE_SIGNATURE = "X-QA-Response-Signature";
  const REQUEST_LABEL = "qa-squad-request-v1";
  const RESPONSE_LABEL = "qa-squad-response-v1";
  const PAIR_CLIENT_LABEL = "qa-squad-pair-client-v1";
  const PAIR_SERVER_LABEL = "qa-squad-pair-server-v1";
  const PAIR_WRAP_LABEL = "qa-squad-pair-wrap-v1";
  const CHUNK_BYTES = 4 * 1024 * 1024;
  const VIDEO_FILE = "video.webm";
  const SUMS_FILE = "SHA256SUMS";
  const JSON_HEADERS = { "Content-Type": "application/json" };
  const FALLBACK_STATUSES = [401, 403];
  const SERVER_ERROR = 500;
  const MODES = ["daemon", "zip"];

  /** The daemon cannot be reached at all: the caller should fall back to the ZIP export. */
  class DaemonDown extends Error {
    constructor(message) {
      super(message);
      this.name = "DaemonDown";
    }
  }

  /** The daemon answered with an error status. */
  class DaemonRejected extends Error {
    constructor(status, message) {
      super(message);
      this.name = "DaemonRejected";
      this.status = status;
    }
  }

  /** The peer on the port did not prove it holds the key (or the pairing code): nothing is sent to it. */
  class DaemonUntrusted extends Error {
    constructor(message) {
      super(message);
      this.name = "DaemonUntrusted";
    }
  }

  function isValidPort(port) {
    return Number.isInteger(port) && port > 0 && port < 65536;
  }

  function baseUrl(port) {
    if (!isValidPort(port)) throw new Error("invalid port");
    return "http://" + LOOPBACK_HOST + ":" + port;
  }

  /** True when a failed send should end in the ZIP download instead of an error. */
  function shouldFallback(error) {
    if (error instanceof DaemonDown || error instanceof DaemonUntrusted) return true;
    return error instanceof DaemonRejected && (FALLBACK_STATUSES.includes(error.status) || error.status >= SERVER_ERROR);
  }

  function sessionPath(id, tail) {
    return "/v1/sessions/" + encodeURIComponent(id) + tail;
  }

  function encodePath(name) {
    return name.split("/").map(encodeURIComponent).join("/");
  }

  // ---------------------------------------------------------------- WebCrypto helpers
  const encoder = new TextEncoder();

  function toHex(bytes) {
    return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  }

  function fromHex(hex) {
    const out = new Uint8Array(hex.length / 2);
    for (let i = 0; i < out.length; i += 1) out[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16);
    return out;
  }

  function randomHex(byteCount) {
    return toHex(globalThis.crypto.getRandomValues(new Uint8Array(byteCount)));
  }

  /** The bytes `fetch` will send for a string or binary body, so the digest matches the wire. */
  function bodyBytes(body) {
    if (body === undefined || body === null || body === "") return new Uint8Array(0);
    if (typeof body === "string") return encoder.encode(body);
    return body instanceof ArrayBuffer ? new Uint8Array(body) : body;
  }

  async function sha256Hex(bytes) {
    return toHex(new Uint8Array(await globalThis.crypto.subtle.digest("SHA-256", bytes)));
  }

  /** HMAC-SHA256 as lowercase hex over the LF-joined parts; `keyBytes` is the raw key. */
  async function hmacBytes(keyBytes, parts) {
    const key = await globalThis.crypto.subtle.importKey("raw", keyBytes, { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
    return new Uint8Array(await globalThis.crypto.subtle.sign("HMAC", key, encoder.encode(parts.join("\n"))));
  }

  async function hmacHex(keyBytes, parts) {
    return toHex(await hmacBytes(keyBytes, parts));
  }

  function sameText(a, b) {
    if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) return false;
    let diff = 0;
    for (let i = 0; i < a.length; i += 1) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
    return diff === 0;
  }

  function normalizeCode(code) {
    return String(code || "").replace(/[\s-]/g, "").toUpperCase();
  }

  async function readReply(reply) {
    const text = await reply.text();
    let data = {};
    try {
      data = text ? JSON.parse(text) : {};
    } catch (_error) {
      data = { error: text.slice(0, 200) };
    }
    return { text, data };
  }

  async function sendRaw(fetchFn, url, init) {
    try {
      return await fetchFn(url, init);
    } catch (error) {
      throw new DaemonDown(String(error && error.message ? error.message : error));
    }
  }

  function createClient(options) {
    const fetchFn = options.fetch || globalThis.fetch.bind(globalThis);
    const base = baseUrl(options.port);
    const keyBytes = KEY_PATTERN.test(options.key || "") ? fromHex(options.key) : null;
    const now = options.now || (() => Date.now());

    async function signHeaders(method, target, bytes) {
      const timestamp = String(Math.floor(now() / 1000));
      const nonce = randomHex(NONCE_BYTES);
      const digest = await sha256Hex(bytes);
      const signature = await hmacHex(keyBytes, [REQUEST_LABEL, method, target, timestamp, nonce, digest]);
      return { nonce, headers: { [HEADER_TIMESTAMP]: timestamp, [HEADER_NONCE]: nonce, [HEADER_DIGEST]: digest, [HEADER_SIGNATURE]: signature } };
    }

    /** True only when the reply carries HMAC(key, request nonce, status, body digest). */
    async function replyIsSigned(reply, nonce, text) {
      const given = reply.headers && reply.headers.get ? reply.headers.get(HEADER_RESPONSE_SIGNATURE) : null;
      if (!given) return false;
      const digest = await sha256Hex(encoder.encode(text));
      return sameText(given, await hmacHex(keyBytes, [RESPONSE_LABEL, nonce, String(reply.status), digest]));
    }

    async function call(method, path, extra) {
      if (!keyBytes) throw new DaemonRejected(401, "not paired with the daemon");
      const body = extra && extra.body;
      const url = base + path;
      const parsed = new URL(url);
      const signed = await signHeaders(method, parsed.pathname + parsed.search, bodyBytes(body));
      const headers = { ...(extra && extra.headers), ...signed.headers };
      const reply = await sendRaw(fetchFn, url, { method, headers, body });
      const { text, data } = await readReply(reply);
      if (await replyIsSigned(reply, signed.nonce, text)) {
        if (!reply.ok) throw new DaemonRejected(reply.status, data.error || "HTTP " + reply.status);
        return data;
      }
      if (reply.status === 401) throw new DaemonRejected(401, "the daemon rejected the signature; pair again");
      throw new DaemonUntrusted("the answering process did not sign its reply, so it is not your daemon");
    }

    const json = (method, path, body) => call(method, path, { headers: JSON_HEADERS, body: JSON.stringify(body || {}) });

    /** A signed health probe: throws DaemonUntrusted unless the peer proves it holds the key. */
    async function verifyDaemon() {
      const data = await call("GET", HEALTH_PATH);
      if (data.service !== SERVICE_NAME) throw new DaemonUntrusted("the answering process is not the qa-squad daemon");
    }

    /** "verified", "unverified" (no key yet), "untrusted" or "down". Never sends session data. */
    async function check() {
      try {
        if (keyBytes) {
          await verifyDaemon();
          return "verified";
        }
        const reply = await sendRaw(fetchFn, base + HEALTH_PATH, { method: "GET" });
        const { data } = await readReply(reply);
        return reply.ok && data.service === SERVICE_NAME ? "unverified" : "down";
      } catch (error) {
        if (error instanceof DaemonUntrusted) return "untrusted";
        if (error instanceof DaemonDown || error instanceof DaemonRejected) return "down";
        throw error;
      }
    }

    /**
     * Exchange the pairing code for the key without sending the code: the request holds a proof of
     * the code, and the reply must prove the daemon knows it too before the key is accepted.
     */
    async function pair(code) {
      const secret = encoder.encode(normalizeCode(code));
      const clientNonce = randomHex(NONCE_BYTES);
      const proof = await hmacHex(secret, [PAIR_CLIENT_LABEL, clientNonce]);
      const reply = await sendRaw(fetchFn, base + PAIR_PATH, {
        method: "POST", headers: JSON_HEADERS, body: JSON.stringify({ client_nonce: clientNonce, proof }),
      });
      const { data } = await readReply(reply);
      if (!reply.ok) throw new DaemonRejected(reply.status, data.error || "HTTP " + reply.status);
      return unwrapKey(secret, clientNonce, data);
    }

    async function unwrapKey(secret, clientNonce, data) {
      const wellFormed = typeof data.server_nonce === "string" && typeof data.wrapped_key === "string" && typeof data.proof === "string";
      const expected = wellFormed ? await hmacHex(secret, [PAIR_SERVER_LABEL, clientNonce, data.server_nonce, data.wrapped_key]) : "";
      if (!wellFormed || !KEY_PATTERN.test(data.wrapped_key) || !sameText(data.proof, expected)) {
        throw new DaemonUntrusted("the answering process does not know the pairing code, so no key was accepted");
      }
      const pad = await hmacBytes(secret, [PAIR_WRAP_LABEL, clientNonce, data.server_nonce]);
      const wrapped = fromHex(data.wrapped_key);
      return toHex(wrapped.map((byte, i) => byte ^ pad[i]));
    }

    async function putChunks(id, bytes, chunkBytes) {
      let index = 0;
      for (let at = 0; at < bytes.length; at += chunkBytes) {
        await call("PUT", sessionPath(id, "/chunks/video?index=" + index), { body: bytes.slice(at, at + chunkBytes) });
        index += 1;
      }
    }

    async function openUpload(id) {
      try {
        return await json("POST", "/v1/sessions", { id });
      } catch (error) {
        if (!(error instanceof DaemonRejected) || error.status !== 409) throw error;
        await abort(id);
        return json("POST", "/v1/sessions", { id });
      }
    }

    function abort(id) {
      return call("DELETE", sessionPath(id, "/upload")).catch(() => undefined);
    }

    /** Upload the files built by session.buildSession and finish; returns {id, status}. */
    async function sendSession(id, files, sendOptions) {
      const opts = sendOptions || {};
      await verifyDaemon(); // nothing of the session leaves before the peer proves it is the daemon
      await openUpload(id);
      try {
        const names = Object.keys(files).filter((n) => n !== VIDEO_FILE && n !== SUMS_FILE).sort();
        for (const name of names) {
          await call("PUT", sessionPath(id, "/files/" + encodePath(name)), { body: files[name] });
        }
        if (files[VIDEO_FILE]) await putChunks(id, files[VIDEO_FILE], opts.chunkBytes || CHUNK_BYTES);
        await call("PUT", sessionPath(id, "/files/" + SUMS_FILE), { body: files[SUMS_FILE] });
        return await json("POST", sessionPath(id, "/finish"), { force: opts.force === true });
      } catch (error) {
        await abort(id);
        throw error;
      }
    }

    return { check, verifyDaemon, pair, sendSession, abort };
  }

  function normalizeSettings(raw) {
    const value = raw && typeof raw === "object" ? raw : {};
    const port = Number(value.port);
    return {
      port: isValidPort(port) ? port : DEFAULT_PORT,
      key: typeof value.key === "string" && KEY_PATTERN.test(value.key) ? value.key : "",
      mode: MODES.includes(value.mode) ? value.mode : "zip",
    };
  }

  async function loadSettings(area) {
    const stored = await area.get(SETTINGS_KEY);
    return normalizeSettings(stored[SETTINGS_KEY]);
  }

  async function saveSettings(area, settings) {
    await area.set({ [SETTINGS_KEY]: normalizeSettings(settings) });
  }

  /** The daemon mode is on only when it is selected and a key was obtained by pairing. */
  function daemonEnabled(settings) {
    return settings.mode === "daemon" && settings.key.length > 0;
  }

  const api = {
    LOOPBACK_HOST, DEFAULT_PORT, SETTINGS_KEY, CHUNK_BYTES, DaemonDown, DaemonRejected, DaemonUntrusted, isValidPort,
    baseUrl, shouldFallback, createClient, normalizeSettings, loadSettings, saveSettings, daemonEnabled,
  };
  if (isNode) {
    module.exports = api;
  } else {
    (root.__qaSquadLibs = root.__qaSquadLibs || {}).bridge = api;
  }
})(globalThis);
