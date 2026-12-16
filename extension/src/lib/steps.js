/*
 * Step serialization: turns what the content script observed into `steps.json` entries
 * (schema qa-squad/session/1, a superset of the Chrome DevTools Recorder format). Pure functions.
 *
 * Every builder returns {step, tsMs, redactions}. `tsMs` is the epoch time kept next to the step
 * so the session assembler can correlate console and network events; it is never written to disk.
 */
(function (root) {
  "use strict";
  const isNode = typeof module === "object" && module.exports;
  const mask = isNode ? require("./mask.js") : root.__qaSquadLibs.mask;
  const selectorLib = isNode ? require("./selectors.js") : root.__qaSquadLibs.selectors;

  const RELEVANT_KEYS = new Set(["Enter", "Tab", "Escape"]);
  const SUBMIT_DEDUPE_MS = 500;
  const MAX_TEXT_ASSERTION_LENGTH = 120;

  function stamp(ctx) {
    const tsMs = ctx.nowMs === undefined ? Date.now() : ctx.nowMs;
    return { tsMs, ts: new Date(tsMs).toISOString() };
  }

  function frameField(ctx) {
    return Array.isArray(ctx.frame) && ctx.frame.length ? { frame: ctx.frame } : {};
  }

  function elementFields(desc, ctx) {
    const ranked = selectorLib.rankSelectors(desc, { isUnique: ctx.isUnique });
    return { selectors: ranked.selectors, role: ranked.role || "generic", name: ranked.name };
  }

  function elementStep(type, desc, ctx, extra) {
    const { tsMs, ts } = stamp(ctx);
    const step = { type, ts, ...elementFields(desc, ctx), ...frameField(ctx), ...(extra || {}), video_offset_ms: null };
    return { step, tsMs, redactions: 0 };
  }

  function clickStep(desc, ctx, double) {
    return elementStep(double ? "doubleClick" : "click", desc, ctx);
  }

  /** A committed value change. `desc.field` carries the masking facts of the control. */
  function changeStep(desc, rawValue, ctx) {
    const masked = mask.maskValue(rawValue, desc.field, ctx.options);
    const extra = { value: masked.value };
    if (masked.masked) extra.masked = true;
    const built = elementStep("change", desc, ctx, extra);
    built.redactions = masked.count;
    return built;
  }

  function isRelevantKey(key) {
    return RELEVANT_KEYS.has(key);
  }

  function keyStep(desc, key, ctx) {
    return elementStep("keyDown", desc, ctx, { key });
  }

  function navigateStep(url, ctx) {
    const { tsMs, ts } = stamp(ctx);
    const clean = mask.redactUrl(url);
    const step = {
      type: "navigate", ts, url: clean.url, ...frameField(ctx), video_offset_ms: null,
      assertions: [suggestUrlAssertion(clean.url)],
    };
    return { step, tsMs, redactions: clean.count };
  }

  /** A programmatic form submit that no recorded click or Enter key explains. */
  function submitStep(formName, ctx) {
    const { tsMs, ts } = stamp(ctx);
    const step = {
      type: "customStep", ts, name: "submit", parameters: { form: String(formName || "") },
      ...frameField(ctx), video_offset_ms: null,
    };
    return { step, tsMs, redactions: 0 };
  }

  function shouldRecordSubmit(lastActionMs, nowMs) {
    return lastActionMs === undefined || lastActionMs === null || nowMs - lastActionMs > SUBMIT_DEDUPE_MS;
  }

  function shouldRecordRoute(lastUrl, nextUrl) {
    return typeof nextUrl === "string" && nextUrl !== "" && nextUrl !== lastUrl;
  }

  function suggestUrlAssertion(url) {
    return { type: "url", expected: url, source: "auto", confirmed: true };
  }

  /** Suggest a text assertion when the visible heading changed after an action. */
  function suggestTextAssertion(before, after) {
    const next = selectorLib.collapse(after);
    if (!next || next === selectorLib.collapse(before) || next.length > MAX_TEXT_ASSERTION_LENGTH) return null;
    const redacted = mask.redactText(next);
    if (redacted.count > 0) return null;
    return { type: "text", expected: next, source: "auto", confirmed: false };
  }

  function suggestTitleAssertion(before, after) {
    const next = selectorLib.collapse(after);
    if (!next || next === selectorLib.collapse(before) || next.length > MAX_TEXT_ASSERTION_LENGTH) return null;
    return { type: "title", expected: next, source: "auto", confirmed: false };
  }

  /** Assertion created by the user from the popup. Returns null when the input is unusable. */
  function userAssertion(type, expected, selector) {
    const text = typeof expected === "string" ? selectorLib.collapse(expected) : expected;
    if (text === "" || text === undefined || text === null) return null;
    const redacted = typeof text === "string" ? mask.redactText(text) : { text, count: 0 };
    if (redacted.count > 0) return null;
    const assertion = { type, expected: text, source: "user", confirmed: true };
    if (selector) assertion.selector = selector;
    return assertion;
  }

  const api = {
    RELEVANT_KEYS, SUBMIT_DEDUPE_MS, clickStep, changeStep, keyStep, navigateStep, submitStep,
    isRelevantKey, shouldRecordSubmit, shouldRecordRoute, suggestUrlAssertion, suggestTextAssertion,
    suggestTitleAssertion, userAssertion,
  };
  if (isNode) {
    module.exports = api;
  } else {
    (root.__qaSquadLibs = root.__qaSquadLibs || {}).steps = api;
  }
})(globalThis);
