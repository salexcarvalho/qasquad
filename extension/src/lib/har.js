/*
 * HAR 1.2 entries for the session `network.har`, built from the raw request and response data the
 * MAIN-world wrapper observes. Pure functions; redaction happens here, before anything is stored.
 * Extra fields use the `_qa` prefix: `_qa_step_ref`, `_qa_video_offset_ms` (set when the session is
 * assembled) and `_qa_initiator` (`fetch` or `xhr`).
 */
(function (root) {
  "use strict";
  const isNode = typeof module === "object" && module.exports;
  const mask = isNode ? require("./mask.js") : root.__qaSquadLibs.mask;

  const CREATOR_NAME = "qa-squad-recorder";
  const HTTP_VERSION = "HTTP/1.1";
  const TEXT_MIME_RE = /json|text|xml|javascript|x-www-form-urlencoded/i;

  /** Accept a Headers-like iterable, a plain object or a list of {name, value}. */
  function headersToList(headers) {
    if (!headers) return [];
    if (Array.isArray(headers)) {
      return headers.map((h) => (Array.isArray(h) ? { name: String(h[0]), value: String(h[1]) } : { name: String(h.name), value: String(h.value) }));
    }
    if (typeof headers.forEach === "function" && typeof headers.get === "function") {
      const out = [];
      headers.forEach((value, name) => out.push({ name: String(name), value: String(value) }));
      return out;
    }
    return Object.entries(headers).map(([name, value]) => ({ name, value: String(value) }));
  }

  function toIso(ms) {
    return new Date(ms).toISOString();
  }

  function bodyPart(text, mimeType, options) {
    if (!options.captureBodies || typeof text !== "string" || !TEXT_MIME_RE.test(String(mimeType || ""))) {
      return { text: undefined, count: 0 };
    }
    return mask.redactBody(text, mimeType, options.bodyLimit);
  }

  function requestSection(raw, options, tally) {
    const url = mask.redactUrl(raw.url);
    const headers = mask.redactHeaders(headersToList(raw.requestHeaders));
    tally.count += url.count + headers.count;
    const contentType = (headers.headers.find((h) => h.name.toLowerCase() === "content-type") || {}).value || "";
    const body = bodyPart(raw.requestBody, contentType, options);
    tally.count += body.count;
    const section = {
      method: String(raw.method || "GET").toUpperCase(),
      url: url.url,
      httpVersion: HTTP_VERSION,
      cookies: [],
      headers: headers.headers,
      queryString: mask.queryEntries(url.url),
      headersSize: -1,
      bodySize: typeof raw.requestBody === "string" ? raw.requestBody.length : 0,
    };
    if (body.text !== undefined) section.postData = { mimeType: contentType, text: body.text };
    return section;
  }

  function responseSection(raw, options, tally) {
    const headers = mask.redactHeaders(headersToList(raw.responseHeaders));
    tally.count += headers.count;
    const mimeType = String(raw.mimeType || "");
    const body = bodyPart(raw.responseBody, mimeType, options);
    tally.count += body.count;
    const content = { size: Math.max(0, Math.trunc(Number(raw.size) || 0)), mimeType };
    if (body.text !== undefined) content.text = body.text;
    return {
      status: Math.max(0, Math.trunc(Number(raw.status) || 0)),
      statusText: String(raw.statusText || ""),
      httpVersion: HTTP_VERSION,
      cookies: [],
      headers: headers.headers,
      content,
      redirectURL: "",
      headersSize: -1,
      bodySize: content.size,
    };
  }

  /**
   * Build one HAR entry from a raw observation.
   * raw: {method, url, requestHeaders, requestBody, status, statusText, responseHeaders, mimeType,
   *       responseBody, size, startedMs, durationMs, initiator}
   * options: {captureBodies, bodyLimit}. Returns {entry, redactions, startedMs}.
   */
  function buildEntry(raw, options) {
    const opts = { captureBodies: false, ...(options || {}) };
    const tally = { count: 0 };
    const duration = Math.max(0, Math.round((Number(raw.durationMs) || 0) * 10) / 10);
    const entry = {
      startedDateTime: toIso(raw.startedMs),
      time: duration,
      request: requestSection(raw, opts, tally),
      response: responseSection(raw, opts, tally),
      cache: {},
      timings: { send: 0, wait: duration, receive: 0 },
      _qa_step_ref: null,
      _qa_video_offset_ms: null,
    };
    if (raw.initiator) entry._qa_initiator = raw.initiator;
    return { entry, redactions: tally.count, startedMs: raw.startedMs };
  }

  function buildHar(entries, creatorVersion) {
    return {
      log: {
        version: "1.2",
        creator: { name: CREATOR_NAME, version: String(creatorVersion) },
        pages: [],
        entries,
      },
    };
  }

  const api = { CREATOR_NAME, headersToList, toIso, buildEntry, buildHar };
  if (isNode) {
    module.exports = api;
  } else {
    (root.__qaSquadLibs = root.__qaSquadLibs || {}).har = api;
  }
})(globalThis);
