/*
 * Masking and redaction rules of the recorder. Pure functions, no DOM and no chrome.* APIs, so the
 * same file runs in the page (MAIN world wrapper), the content script, the service worker and
 * `node --test`. The rules mirror docs/specs/002-session-format/spec.md (FR-010) and are enforced
 * a second time by `qa-cli session mask-check`.
 */
(function (root) {
  "use strict";
  const isNode = typeof module === "object" && module.exports;

  const MASKED = "<masked>";
  const REDACTED = "<redacted>";
  const DEFAULT_BODY_LIMIT = 8000;

  const SENSITIVE_HEADERS = new Set([
    "authorization", "cookie", "set-cookie", "proxy-authorization", "x-api-key",
    "x-csrf-token", "x-xsrf-token", "x-access-token", "x-amz-security-token",
  ]);
  const SENSITIVE_HEADER_PREFIX = "x-auth-";
  const SENSITIVE_QUERY_NAMES = new Set([
    "token", "access_token", "id_token", "refresh_token", "key", "api_key", "apikey", "signature",
    "sig", "secret", "password", "passwd", "auth", "authorization", "session", "sessionid",
  ]);
  const SENSITIVE_QUERY_SUFFIXES = ["token", "secret", "password"];
  const SENSITIVE_BODY_KEYS = ["password", "token", "secret", "authorization"];
  const SENSITIVE_FIELD_HINTS = ["password", "passwd", "passcode", "secret", "otp", "cvv", "cvc", "ssn", "token"];
  const SENSITIVE_AUTOCOMPLETE = ["password", "one-time-code", "cc-", "current-password", "new-password"];
  const MASK_ATTRIBUTE = "data-qa-mask";

  // Linear patterns only: no nested quantifiers, since the input is untrusted page content.
  const JWT_RE = /eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}/g;
  const BEARER_RE = /\bBearer\s+(?=[A-Za-z0-9._~+/=-]*\d)[A-Za-z0-9._~+/=-]{8,}/g;
  const PRIVATE_KEY_RE = /-----BEGIN [A-Z ]{0,30}PRIVATE KEY-----/g;
  const CPF_RE = /(?<!\d)\d{3}\.\d{3}\.\d{3}-\d{2}(?!\d)/g;
  const CARD_RE = /(?<![\d-])\d(?:[ -]?\d){12,18}(?![\d-])/g;
  const EMAIL_RE = /[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,255}\.[A-Za-z]{2,24}/g;
  const KV_RE = /\b(password|passwd|token|api[_-]?key|secret)(\s*[:=]\s*)([^\s,;&"']{4,})/gi;

  function isSafeValue(value) {
    return typeof value === "string" && (value.startsWith(MASKED) || value.startsWith(REDACTED));
  }

  function passesLuhn(digits) {
    let sum = 0;
    let double = false;
    for (let i = digits.length - 1; i >= 0; i -= 1) {
      let n = digits.charCodeAt(i) - 48;
      if (double) {
        n *= 2;
        if (n > 9) n -= 9;
      }
      sum += n;
      double = !double;
    }
    return sum % 10 === 0;
  }

  /** Replace secrets inside free text. Returns {text, count}; never throws on odd input. */
  function redactText(input, options) {
    const opts = options || {};
    if (typeof input !== "string" || input === "") return { text: input === undefined ? "" : String(input), count: 0 };
    let current = input;
    let count = 0;
    const swap = (re, replacement) => {
      current = current.replace(re, (...args) => {
        count += 1;
        return typeof replacement === "function" ? replacement(...args) : replacement;
      });
    };
    swap(JWT_RE, REDACTED);
    swap(BEARER_RE, "Bearer " + REDACTED);
    swap(PRIVATE_KEY_RE, REDACTED);
    swap(CPF_RE, REDACTED);
    current = current.replace(KV_RE, (match, key, sep, value) => {
      if (isSafeValue(value)) return match;
      count += 1;
      return key + sep + REDACTED;
    });
    current = current.replace(CARD_RE, (match) => {
      const digits = match.replace(/[ -]/g, "");
      if (digits.length < 13 || digits.length > 19 || !passesLuhn(digits)) return match;
      count += 1;
      return REDACTED;
    });
    if (opts.maskEmails) swap(EMAIL_RE, REDACTED);
    return { text: current, count };
  }

  function isSensitiveHeader(name) {
    const lowered = String(name || "").toLowerCase();
    return SENSITIVE_HEADERS.has(lowered) || lowered.startsWith(SENSITIVE_HEADER_PREFIX);
  }

  function isSensitiveQueryName(name) {
    const lowered = String(name || "").toLowerCase();
    return SENSITIVE_QUERY_NAMES.has(lowered) || SENSITIVE_QUERY_SUFFIXES.some((s) => lowered.endsWith(s));
  }

  /** Redact sensitive header values. `headers` is a list of {name, value}. */
  function redactHeaders(headers) {
    let count = 0;
    const out = (headers || []).map((h) => {
      if (isSensitiveHeader(h.name) && h.value !== REDACTED) {
        count += 1;
        return { name: h.name, value: REDACTED };
      }
      return { name: h.name, value: String(h.value) };
    });
    return { headers: out, count };
  }

  /** Replace credentials embedded in the authority part (`https://user:pass@host/`). */
  function redactUserInfo(text) {
    const schemeAt = text.indexOf("://");
    if (schemeAt === -1) return { url: text, count: 0 };
    const authorityStart = schemeAt + 3;
    const slash = text.slice(authorityStart).search(/[/?#]/);
    const authorityEnd = slash === -1 ? text.length : authorityStart + slash;
    const at = text.slice(authorityStart, authorityEnd).lastIndexOf("@");
    if (at === -1) return { url: text, count: 0 };
    return { url: text.slice(0, authorityStart) + REDACTED + text.slice(authorityStart + at), count: 1 };
  }

  /** Redact credentials and sensitive query parameters of a URL string (no regex on the URL). */
  function redactUrl(url) {
    const noUser = redactUserInfo(String(url || ""));
    const text = noUser.url;
    const queryAt = text.indexOf("?");
    if (queryAt === -1) return noUser;
    const hashAt = text.indexOf("#", queryAt);
    const query = text.slice(queryAt + 1, hashAt === -1 ? undefined : hashAt);
    let count = noUser.count;
    const parts = query.split("&").map((part) => {
      const eq = part.indexOf("=");
      const name = eq === -1 ? part : part.slice(0, eq);
      let decoded = name;
      try {
        decoded = decodeURIComponent(name);
      } catch (_error) {
        decoded = name;
      }
      if (eq !== -1 && isSensitiveQueryName(decoded) && part.slice(eq + 1) !== REDACTED) {
        count += 1;
        return name + "=" + REDACTED;
      }
      return part;
    });
    const rebuilt = text.slice(0, queryAt + 1) + parts.join("&") + (hashAt === -1 ? "" : text.slice(hashAt));
    return { url: rebuilt, count };
  }

  /** Parse the query string of an (already redacted) URL into HAR queryString entries. */
  function queryEntries(url) {
    const text = String(url || "");
    const queryAt = text.indexOf("?");
    if (queryAt === -1) return [];
    const hashAt = text.indexOf("#", queryAt);
    const query = text.slice(queryAt + 1, hashAt === -1 ? undefined : hashAt);
    if (query === "") return [];
    return query.split("&").map((part) => {
      const eq = part.indexOf("=");
      const raw = (s) => {
        try {
          return decodeURIComponent(s.replace(/\+/g, " "));
        } catch (_error) {
          return s;
        }
      };
      return eq === -1 ? { name: raw(part), value: "" } : { name: raw(part.slice(0, eq)), value: raw(part.slice(eq + 1)) };
    });
  }

  function maskJsonNode(node, counter) {
    if (Array.isArray(node)) return node.map((item) => maskJsonNode(item, counter));
    if (node && typeof node === "object") {
      const out = {};
      for (const [key, value] of Object.entries(node)) {
        const sensitive = SENSITIVE_BODY_KEYS.some((s) => key.toLowerCase().includes(s));
        if (sensitive && value !== null && typeof value !== "object" && !isSafeValue(value)) {
          counter.count += 1;
          out[key] = MASKED;
        } else {
          out[key] = maskJsonNode(value, counter);
        }
      }
      return out;
    }
    return node;
  }

  /** Mask a request or response body: JSON keys, then free-text secrets, then truncate. */
  function redactBody(text, mimeType, limit) {
    if (typeof text !== "string" || text === "") return { text: "", count: 0 };
    const max = limit || DEFAULT_BODY_LIMIT;
    const counter = { count: 0 };
    let body = text;
    if (/json/i.test(String(mimeType || ""))) {
      try {
        body = JSON.stringify(maskJsonNode(JSON.parse(text), counter));
      } catch (_error) {
        body = text;
      }
    }
    const scrubbed = redactText(body);
    const truncated = scrubbed.text.length > max ? scrubbed.text.slice(0, max) : scrubbed.text;
    return { text: truncated, count: counter.count + scrubbed.count };
  }

  /**
   * Should the typed value of this field be masked? `field` is a plain descriptor:
   * {type, autocomplete, name, id, label, hasMaskAttribute}. Default rules follow the roadmap:
   * password inputs, credential or card `autocomplete`, elements marked `data-qa-mask`, and
   * names or labels that look like secrets. `options.maskAll` masks every value.
   */
  function shouldMaskField(field, options) {
    const f = field || {};
    if (options && options.maskAll) return true;
    if (f.hasMaskAttribute) return true;
    if (String(f.type || "").toLowerCase() === "password") return true;
    const autocomplete = String(f.autocomplete || "").toLowerCase();
    if (SENSITIVE_AUTOCOMPLETE.some((a) => autocomplete.includes(a))) return true;
    const hints = [f.name, f.id, f.label].map((s) => String(s || "").toLowerCase()).join(" ");
    return SENSITIVE_FIELD_HINTS.some((h) => hints.includes(h));
  }

  /**
   * Final value written to a step. Returns {value, masked, count}. A masked field never exposes
   * the typed value; other values still pass through the secret shapes (JWT, card numbers, ...).
   */
  function maskValue(rawValue, field, options) {
    if (shouldMaskField(field, options)) return { value: MASKED, masked: true, count: 1 };
    const scrubbed = redactText(String(rawValue === undefined ? "" : rawValue), options);
    if (scrubbed.count > 0) return { value: MASKED, masked: true, count: scrubbed.count };
    return { value: scrubbed.text, masked: false, count: 0 };
  }

  const api = {
    MASKED, REDACTED, DEFAULT_BODY_LIMIT, MASK_ATTRIBUTE, SENSITIVE_HEADERS,
    isSafeValue, passesLuhn, redactText, isSensitiveHeader, isSensitiveQueryName, redactHeaders,
    redactUrl, queryEntries, redactBody, shouldMaskField, maskValue,
  };
  if (isNode) {
    module.exports = api;
  } else {
    (root.__qaSquadLibs = root.__qaSquadLibs || {}).mask = api;
  }
})(globalThis);
