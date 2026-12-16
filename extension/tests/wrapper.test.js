"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const wrapper = require("../src/lib/wrapper.js");
const harLib = require("../src/lib/har.js");
const { assertHar12, fakeWindow } = require("./helpers.js");

function setup(options) {
  const fake = fakeWindow();
  const events = [];
  const handle = wrapper.installWrappers(fake.win, (e) => events.push(e), { now: () => 1_000, ...options });
  return { ...fake, events, handle };
}

const tick = () => new Promise((resolve) => setImmediate(resolve));

test("fetch is observed, redacted and still returns the response to the page", async () => {
  const { win, events, calls } = setup();
  const response = await win.fetch("/api/login?access_token=abc", {
    method: "POST", headers: { Authorization: "Bearer abc123456", "Content-Type": "application/json" }, body: '{"password":"p"}',
  });
  assert.equal(response.status, 201);
  assert.equal(await response.text(), '{"ok":true,"password":"p"}', "the page must still be able to read the body");
  assert.equal(calls.fetch.length, 1);
  assert.equal(events.length, 1);
  const { entry } = events[0];
  assert.equal(events[0].kind, "net");
  assert.equal(entry.request.url, "https://example.com/api/login?access_token=<redacted>");
  assert.equal(entry.request.method, "POST");
  assert.equal(entry.response.status, 201);
  assert.equal(entry._qa_initiator, "fetch");
  assertHar12(harLib.buildHar([entry], "0.7.0"));
  const text = JSON.stringify(events);
  for (const secret of ["abc123456", "access_token=abc", "sid=1"]) assert.ok(!text.includes(secret), secret);
  assert.equal(entry.request.postData, undefined, "bodies are off by default");
});

test("response bodies are captured only when enabled, and masked", async () => {
  const { win, events } = setup({ captureBodies: true });
  const response = await win.fetch("https://example.com/api/me", { method: "POST", headers: { "Content-Type": "application/json" }, body: '{"password":"p"}' });
  await response.text();
  await tick();
  await tick();
  assert.equal(events.length, 1);
  const { entry } = events[0];
  assert.equal(JSON.parse(entry.response.content.text).password, "<masked>");
  assert.equal(JSON.parse(entry.request.postData.text).password, "<masked>");
});

test("a failing fetch is recorded as status 0 and the error still reaches the page", async () => {
  const fake = fakeWindow();
  fake.win.fetch = () => Promise.reject(new TypeError("Failed to fetch"));
  const events = [];
  wrapper.installWrappers(fake.win, (e) => events.push(e), { now: () => 5 });
  await assert.rejects(fake.win.fetch("https://example.com/x"), /Failed to fetch/);
  assert.equal(events[0].entry.response.status, 0);
  assert.equal(events[0].entry.response.statusText, "Failed to fetch");
});

test("XMLHttpRequest is observed with redacted headers", () => {
  const { win, events, FakeXhr } = setup();
  const xhr = new win.XMLHttpRequest();
  xhr.open("GET", "/api/items?token=zzz");
  xhr.setRequestHeader("Authorization", "Bearer abc123456");
  xhr.send(null);
  xhr.status = 200;
  xhr.statusText = "OK";
  xhr.handlers.loadend();
  assert.ok(xhr instanceof FakeXhr);
  assert.equal(events.length, 1);
  const { entry } = events[0];
  assert.equal(entry._qa_initiator, "xhr");
  assert.equal(entry.request.url, "https://example.com/api/items?token=<redacted>");
  assert.deepEqual(entry.request.headers, [{ name: "Authorization", value: "<redacted>" }]);
  assert.deepEqual(entry.response.headers.map((h) => h.value), ["application/json", "<redacted>"]);
});

test("console output, errors and rejections become console.jsonl lines without secrets", () => {
  const { win, events, listeners } = setup();
  win.console.log("user", { id: 1 }, "token=abcd1234efgh");
  win.console.warn("careful");
  win.console.error(new Error("boom"));
  listeners.error[0]({ message: "Uncaught TypeError: x", filename: "https://example.com/app.js", error: new TypeError("x") });
  listeners.unhandledrejection[0]({ reason: new Error("nope") });
  const lines = events.filter((e) => e.kind === "console").map((e) => e.entry);
  assert.deepEqual(lines.map((l) => [l.level, l.source]), [
    ["log", "console"], ["warn", "console"], ["error", "console"], ["error", "window.onerror"], ["error", "unhandledrejection"],
  ]);
  assert.ok(lines[0].text.includes('{"id":1}') && !lines[0].text.includes("abcd1234efgh"));
  assert.ok(lines[2].stack, "console.error carries a stack");
  assert.equal(lines[3].url, "https://example.com/app.js");
  assert.ok(lines[0].url.includes("access_token=<redacted>"), "page URL is redacted too");
});

test("circular and huge console arguments do not break the page", () => {
  const { win, events } = setup();
  const loop = { name: "a" };
  loop.self = loop;
  win.console.log(loop, "x".repeat(10_000));
  assert.ok(events[0].entry.text.length < 2100);
  assert.ok(events[0].entry.text.includes("[circular]"));
});

test("history routing emits route events, and uninstall restores every original", () => {
  const fake = fakeWindow();
  const originals = { fetch: fake.win.fetch, log: fake.win.console.log, push: fake.win.history.pushState, open: fake.win.XMLHttpRequest.prototype.open };
  const events = [];
  const handle = wrapper.installWrappers(fake.win, (e) => events.push(e), { now: () => 1 });
  fake.win.location.href = "https://example.com/next";
  fake.win.history.pushState({}, "", "/next");
  fake.listeners.popstate[0]();
  assert.deepEqual(events.filter((e) => e.kind === "route").map((e) => e.url), ["https://example.com/next", "https://example.com/next"]);
  handle.uninstall();
  assert.equal(fake.win.fetch, originals.fetch);
  assert.equal(fake.win.console.log, originals.log);
  assert.equal(fake.win.history.pushState, originals.push);
  assert.equal(fake.win.XMLHttpRequest.prototype.open, originals.open);
  assert.equal((fake.listeners.error || []).length, 0);
});

test("a throwing consumer never breaks the page", async () => {
  const fake = fakeWindow();
  const handle = wrapper.installWrappers(fake.win, () => { throw new Error("sink down"); }, { now: () => 1 });
  fake.win.console.log("still works");
  await fake.win.fetch("https://example.com/x");
  assert.ok(handle.failures() >= 2);
});
