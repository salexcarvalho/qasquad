/*
 * Signed requests for the qa-squad local UI (ADR 0008 and ADR 0010). Pure functions over an injected
 * `fetch` and WebCrypto `subtle`, so the same file runs in the page and under `node --test`.
 *
 * The page holds a key derived from the daemon key for one expiry time. It is read from the address
 * fragment (which is never sent to a server) and kept in memory only. Every request is signed with
 * HMAC-SHA256 exactly like the extension's requests, and a reply that does not carry a valid
 * signature is refused, so a process squatting on the port can neither read nor feed the page.
 */
(function (root) {
  "use strict";

  const REQUEST_LABEL = "qa-squad-request-v1";
  const RESPONSE_LABEL = "qa-squad-response-v1";
  const HASH_FRAGMENT = /^#k=([0-9a-f]{64})&e=([0-9]{1,12})$/;
  const NONCE_BYTES = 16;
  const JSON_TYPE = "application/json";
  const REPLY_SIGNATURE = "X-QA-Response-Signature";

  class UntrustedReply extends Error {}

  function toHex(bytes) {
    return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  }

  function fromHex(text) {
    const out = new Uint8Array(text.length / 2);
    for (let i = 0; i < out.length; i += 1) out[i] = parseInt(text.slice(i * 2, i * 2 + 2), 16);
    return out;
  }

  function utf8(text) {
    return new TextEncoder().encode(text);
  }

  async function sha256Hex(subtle, bytes) {
    return toHex(new Uint8Array(await subtle.digest("SHA-256", bytes)));
  }

  async function macFactory(subtle, keyHex) {
    const key = await subtle.importKey("raw", fromHex(keyHex), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
    return async (parts) => toHex(new Uint8Array(await subtle.sign("HMAC", key, utf8(parts.join("\n")))));
  }

  /** Read `#k=<64 hex>&e=<expiry seconds>` from the address; null when it is anything else. */
  function parseFragment(hash) {
    const found = HASH_FRAGMENT.exec(hash || "");
    return found ? { key: found[1], expires: Number(found[2]) } : null;
  }

  function createClient(options) {
    const subtle = options.subtle;
    const send = options.fetch;
    const randomBytes = options.randomBytes;
    const clock = options.now || (() => Date.now() / 1000);
    const macPromise = macFactory(subtle, options.key);

    async function signedHeaders(method, target, body) {
      const mac = await macPromise;
      const timestamp = String(Math.floor(clock()));
      const nonce = toHex(randomBytes(new Uint8Array(NONCE_BYTES)));
      const digest = await sha256Hex(subtle, body);
      const signature = await mac([REQUEST_LABEL, method, target, timestamp, nonce, digest]);
      return {
        nonce,
        headers: {
          "X-QA-Timestamp": timestamp, "X-QA-Nonce": nonce, "X-QA-Content-SHA256": digest,
          "X-QA-Signature": signature, "X-QA-UI-Expires": String(options.expires),
        },
      };
    }

    async function verified(reply, nonce, bytes) {
      const given = reply.headers.get(REPLY_SIGNATURE);
      if (!given) return false;
      const mac = await macPromise;
      const expected = await mac([RESPONSE_LABEL, nonce, String(reply.status), await sha256Hex(subtle, bytes)]);
      return given === expected;
    }

    /** One signed call. Resolves to {status, ok, bytes, json()}; rejects with UntrustedReply on a bad signature. */
    async function call(method, target, payload) {
      const body = payload === undefined ? new Uint8Array(0) : utf8(JSON.stringify(payload));
      const signed = await signedHeaders(method, target, body);
      const init = { method, headers: signed.headers, cache: "no-store", credentials: "omit", redirect: "error" };
      if (payload !== undefined) {
        init.body = body;
        init.headers = { ...init.headers, "Content-Type": JSON_TYPE };
      }
      const reply = await send(target, init);
      const bytes = new Uint8Array(await reply.arrayBuffer());
      const trusted = await verified(reply, signed.nonce, bytes);
      if (reply.ok && !trusted) throw new UntrustedReply("the reply is not signed by the daemon");
      return {
        status: reply.status, ok: reply.ok, trusted, bytes,
        json() { return JSON.parse(new TextDecoder().decode(bytes)); },
      };
    }

    return { call };
  }

  const api = { createClient, parseFragment, UntrustedReply, toHex, fromHex, sha256Hex };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.QAUICore = api;
})(typeof globalThis === "object" ? globalThis : this);
