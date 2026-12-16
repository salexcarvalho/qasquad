"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const steps = require("../src/lib/steps.js");

const NOW = Date.UTC(2026, 11, 15, 10, 0, 5);
const PATH = [{ tag: "html", nth: 1, siblings: 1, classes: [] }, { tag: "body", nth: 1, siblings: 1, classes: [] }, { tag: "input", nth: 1, siblings: 2, classes: [] }];

function field(extra) {
  return {
    tag: "input", id: "", classes: [], attrs: { type: "text", placeholder: "Email" }, labelText: "Email",
    field: { type: "text", name: "email" }, path: PATH, ...extra,
  };
}

test("a change step keeps role, name and ranked selectors, and is schema-shaped", () => {
  const out = steps.changeStep(field(), "ada@example.com", { nowMs: NOW });
  assert.equal(out.step.type, "change");
  assert.equal(out.step.ts, "2026-12-15T10:00:05.000Z");
  assert.equal(out.step.role, "textbox");
  assert.equal(out.step.name, "Email");
  assert.equal(out.step.value, "ada@example.com");
  assert.equal(out.step.video_offset_ms, null);
  assert.ok(out.step.selectors.length >= 2 && out.step.selectors.every((s) => Array.isArray(s)));
  assert.equal(out.tsMs, NOW);
  assert.equal(out.step.masked, undefined);
});

test("a password change step never contains the typed value", () => {
  const desc = field({ attrs: { type: "password" }, labelText: "Password", field: { type: "password", name: "pw" } });
  const out = steps.changeStep(desc, "hunter2", { nowMs: NOW });
  assert.equal(out.step.value, "<masked>");
  assert.equal(out.step.masked, true);
  assert.ok(!JSON.stringify(out).includes("hunter2"));
  assert.equal(out.redactions, 1);
});

test("maskAll masks ordinary values too", () => {
  const out = steps.changeStep(field(), "ada@example.com", { nowMs: NOW, options: { maskAll: true } });
  assert.equal(out.step.value, "<masked>");
});

test("frame paths are kept only for sub-frames", () => {
  assert.equal(steps.clickStep(field(), { nowMs: NOW, frame: [] }).step.frame, undefined);
  assert.deepEqual(steps.clickStep(field(), { nowMs: NOW, frame: [0, 2] }).step.frame, [0, 2]);
});

test("navigate steps redact the URL and suggest a URL assertion", () => {
  const out = steps.navigateStep("https://example.com/cb?access_token=abc#x", { nowMs: NOW });
  assert.equal(out.step.url, "https://example.com/cb?access_token=<redacted>#x");
  assert.deepEqual(out.step.assertions, [{ type: "url", expected: out.step.url, source: "auto", confirmed: true }]);
});

test("only Enter, Tab and Escape are relevant keys", () => {
  for (const key of ["Enter", "Tab", "Escape"]) assert.equal(steps.isRelevantKey(key), true);
  for (const key of ["a", "Shift", "ArrowDown", " "]) assert.equal(steps.isRelevantKey(key), false);
  assert.equal(steps.keyStep(field(), "Enter", { nowMs: NOW }).step.key, "Enter");
});

test("route and submit de-duplication", () => {
  assert.equal(steps.shouldRecordRoute("https://example.com/a", "https://example.com/a"), false);
  assert.equal(steps.shouldRecordRoute("https://example.com/a", "https://example.com/b"), true);
  assert.equal(steps.shouldRecordRoute(undefined, ""), false);
  assert.equal(steps.shouldRecordSubmit(NOW - 100, NOW), false);
  assert.equal(steps.shouldRecordSubmit(NOW - 5000, NOW), true);
  assert.equal(steps.shouldRecordSubmit(undefined, NOW), true);
  const submit = steps.submitStep("login", { nowMs: NOW });
  assert.equal(submit.step.type, "customStep");
  assert.equal(submit.step.name, "submit");
});

test("automatic text assertions are suggestions and never carry secrets", () => {
  assert.deepEqual(steps.suggestTextAssertion("Sign in", "Dashboard"), { type: "text", expected: "Dashboard", source: "auto", confirmed: false });
  assert.equal(steps.suggestTextAssertion("Dashboard", " Dashboard "), null);
  assert.equal(steps.suggestTextAssertion("a", ""), null);
  assert.equal(steps.suggestTextAssertion("a", "Token: abcd12345"), null);
  assert.equal(steps.suggestTitleAssertion("A", "B").type, "title");
});

test("user assertions are confirmed and rejected when empty or secret", () => {
  assert.deepEqual(steps.userAssertion("text", "Welcome back"), { type: "text", expected: "Welcome back", source: "user", confirmed: true });
  assert.equal(steps.userAssertion("text", "   "), null);
  assert.equal(steps.userAssertion("text", "password=hunter22"), null);
  assert.deepEqual(steps.userAssertion("element_visible", true, "#ok"), { type: "element_visible", expected: true, source: "user", confirmed: true, selector: "#ok" });
});
