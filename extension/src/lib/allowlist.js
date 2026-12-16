/*
 * Domain allowlist: recording happens only on hosts the user approved. Pure functions, shared by
 * the popup (validation and permission patterns), the service worker and the content script.
 *
 * Entry forms: `example.com` (exact host), `*.example.com` (subdomains only), and an optional
 * `:port` suffix (`localhost:3000`). Only http and https pages can be recorded.
 */
(function (root) {
  "use strict";
  const isNode = typeof module === "object" && module.exports;

  const LABEL_RE = /^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$/;
  const PORT_RE = /^\d{1,5}$/;
  const SCHEMES = ["http:", "https:"];

  function normalizeEntry(entry) {
    return String(entry || "").trim().toLowerCase();
  }

  function splitPort(entry) {
    const colon = entry.lastIndexOf(":");
    return colon === -1 ? { host: entry, port: "" } : { host: entry.slice(0, colon), port: entry.slice(colon + 1) };
  }

  function isValidEntry(entry) {
    const text = normalizeEntry(entry);
    if (text.length === 0 || text.length > 253) return false;
    const { host, port } = splitPort(text);
    if (text.includes(":") && !PORT_RE.test(port)) return false;
    const labels = (host.startsWith("*.") ? host.slice(2) : host).split(".");
    return labels.every((label) => LABEL_RE.test(label));
  }

  /** Split user input (commas, spaces or new lines) into normalized unique entries. */
  function parseAllowlist(input) {
    const seen = new Set();
    for (const part of String(input || "").split(/[\s,]+/)) {
      const entry = normalizeEntry(part);
      if (entry) seen.add(entry);
    }
    return [...seen];
  }

  function invalidEntries(allowlist) {
    return (allowlist || []).filter((e) => !isValidEntry(e));
  }

  function entryMatches(entry, hostname, port) {
    const { host, port: wantedPort } = splitPort(entry);
    if (wantedPort && wantedPort !== port) return false;
    if (host.startsWith("*.")) return hostname.endsWith(host.slice(1)) && hostname.length > host.length - 1;
    return hostname === host;
  }

  /** True when `url` is an http(s) page whose host (and port, if listed) is on the allowlist. */
  function matchesAllowlist(url, allowlist) {
    let parsed;
    try {
      parsed = new URL(String(url));
    } catch (_error) {
      return false;
    }
    if (!SCHEMES.includes(parsed.protocol)) return false;
    return (allowlist || []).some((entry) => isValidEntry(entry) && entryMatches(normalizeEntry(entry), parsed.hostname, parsed.port));
  }

  /** Chrome match patterns for `permissions.request` and `registerContentScripts` (ports are ignored by Chrome). */
  function originPatterns(allowlist) {
    const patterns = new Set();
    for (const entry of (allowlist || []).map(normalizeEntry).filter(isValidEntry)) {
      patterns.add("*://" + splitPort(entry).host + "/*");
    }
    return [...patterns];
  }

  const api = { isValidEntry, parseAllowlist, invalidEntries, matchesAllowlist, originPatterns };
  if (isNode) {
    module.exports = api;
  } else {
    (root.__qaSquadLibs = root.__qaSquadLibs || {}).allowlist = api;
  }
})(globalThis);
