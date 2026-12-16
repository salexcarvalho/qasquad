"use strict";

// Drives src/background.js inside a vm with stubbed chrome.* APIs and an in-memory store: it
// checks the wiring of start, content messages, the allowlist gate and stop without a browser.

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { webcrypto } = require("node:crypto");

const SRC = path.resolve(__dirname, "..", "src");
const EXT_ID = "test-extension-id";
const QUIET = { debug() {}, info() {}, warn() {}, error() {}, log() {} };
const plain = (value) => (value === undefined ? undefined : JSON.parse(JSON.stringify(value)));

const FAKE_STORE = `
  (function (root) {
    const tables = { sessions: [], events: [], video: [], frames: [] };
    root.__tables = tables;
    (root.__qaSquadLibs = root.__qaSquadLibs || {}).store = {
      addMany: async (name, rows) => { tables[name].push(...rows); },
      put: async (name, row) => { tables[name].push(row); },
      get: async (name, key) => tables[name].find((r) => r.id === key),
      list: async (name) => tables[name],
      bySession: async (name, id) => tables[name].filter((r) => r.session === id),
    };
  })(globalThis);
`;

function loadWorker(options) {
  const opts = { granted: true, tabUrl: "https://example.com/login", ...(options || {}) };
  const sessionStorage = {};
  const listeners = { message: [], connect: [], removed: [] };
  const registered = [];
  const calls = { injected: [], sentToTab: [], unregistered: 0 };
  const chrome = {
    runtime: {
      id: EXT_ID,
      getManifest: () => ({ version: "0.7.0" }),
      onMessage: { addListener: (fn) => listeners.message.push(fn) },
      onConnect: { addListener: (fn) => listeners.connect.push(fn) },
      sendMessage: async () => ({}),
      getContexts: async () => [],
    },
    storage: {
      session: {
        get: async (key) => (Object.hasOwn(sessionStorage, key) ? { [key]: sessionStorage[key] } : {}),
        set: async (items) => Object.assign(sessionStorage, JSON.parse(JSON.stringify(items))),
        remove: async (key) => { delete sessionStorage[key]; },
      },
    },
    tabs: {
      get: async () => ({ id: 7, windowId: 1, url: opts.tabUrl, width: 1000, height: 700 }),
      sendMessage: async (id, message) => { calls.sentToTab.push([id, message]); return { ok: true }; },
      onRemoved: { addListener: (fn) => listeners.removed.push(fn) },
      captureVisibleTab: async () => { throw new Error("not used"); },
    },
    permissions: { contains: async () => opts.granted },
    scripting: {
      registerContentScripts: async (scripts) => { registered.splice(0, registered.length, ...scripts); },
      getRegisteredContentScripts: async () => registered.map((s) => ({ id: s.id })),
      unregisterContentScripts: async () => { calls.unregistered += 1; registered.length = 0; },
      executeScript: async (details) => { calls.injected.push(details); },
    },
    action: { setBadgeText() {}, setBadgeBackgroundColor() {} },
  };
  const context = vm.createContext({
    chrome, crypto: webcrypto, navigator: { userAgent: "UA" }, console: QUIET, setTimeout, clearTimeout, Date, URL,
    TextEncoder, Promise, fetch: async () => { throw new Error("not used"); },
  });
  const run = (code, name) => vm.runInContext(code, context, { filename: name });
  context.importScripts = (...files) => {
    for (const file of files) {
      run(file === "lib/store.js" ? FAKE_STORE : fs.readFileSync(path.join(SRC, file), "utf8"), file);
    }
  };
  run(fs.readFileSync(path.join(SRC, "background.js"), "utf8"), "background.js");
  const send = (message, sender) => new Promise((resolve) => {
    const handled = listeners.message.map((fn) => fn(message, { id: EXT_ID, ...sender }, (value) => resolve(plain(value)))).some(Boolean);
    if (!handled) resolve(undefined);
  });
  return { send, calls, registered, listeners, tables: () => plain(context.__tables), sessionStorage };
}

const POPUP = {};
const TAB = { tab: { id: 7 }, url: "https://example.com/login", frameId: 0 };
const START = { target: "worker", type: "start", tabId: 7, title: "Login", allowlist: ["example.com"], options: {} };

function stepEnvelope(tsMs) {
  return { step: { type: "click", ts: new Date(tsMs).toISOString(), selectors: [["#go"]], role: "button", name: "Go", video_offset_ms: null }, tsMs, redactions: 0 };
}

test("start registers scripts only for allowlisted origins and injects the current tab", async () => {
  const w = loadWorker();
  const answer = await w.send(START, POPUP);
  assert.equal(answer.ok, true);
  assert.match(answer.id, /^rec-\d{8}-\d{6}-[0-9a-f]{4,8}$/);
  assert.deepEqual(plain(w.registered).map((s) => [s.id, s.world]), [["qa-squad-main", "MAIN"], ["qa-squad-content", "ISOLATED"]]);
  assert.ok(w.registered.every((s) => s.matches.length === 1 && s.matches[0] === "*://example.com/*" && s.allFrames && s.runAt === "document_start"));
  assert.equal(w.calls.injected.length, 2);
});

test("start is refused for a tab outside the allowlist, a missing permission, or a bad allowlist", async () => {
  assert.equal((await loadWorker({ tabUrl: "https://evil.com/" }).send(START, POPUP)).error, "tab-not-allowlisted");
  assert.equal((await loadWorker({ granted: false }).send(START, POPUP)).error, "permission-missing");
  assert.equal((await loadWorker().send({ ...START, allowlist: [] }, POPUP)).error, "allowlist-empty");
  assert.equal((await loadWorker().send({ ...START, allowlist: ["bad host"] }, POPUP)).error, "allowlist-invalid");
  const w = loadWorker();
  await w.send(START, POPUP);
  assert.equal((await w.send(START, POPUP)).error, "already-recording");
});

test("content messages are accepted only from the recorded tab and an allowlisted URL", async () => {
  const w = loadWorker();
  await w.send(START, POPUP);
  assert.equal((await w.send({ type: "hello", top: true }, TAB)).record, true);
  assert.equal((await w.send({ type: "hello", top: true }, { ...TAB, tab: { id: 8 } })).record, false, "other tab");
  assert.equal((await w.send({ type: "hello", top: true }, { ...TAB, url: "https://evil.com/" })).record, false, "other origin");
  assert.equal((await w.send({ type: "step", envelope: stepEnvelope(1) }, { ...TAB, url: "https://evil.com/" })).record, false);
  assert.equal(w.tables().events.length, 0, "nothing is stored for rejected messages");
  assert.equal(await w.send({ type: "hello" }, { id: "someone-else", ...TAB }), undefined, "foreign senders get no answer");
});

test("steps, navigation, console and network events are stored for the session", async () => {
  const w = loadWorker();
  const { id } = await w.send(START, POPUP);
  await w.send({ type: "page-load", url: "https://example.com/login?access_token=abc" }, TAB);
  await w.send({ type: "route", url: "https://example.com/login?access_token=abc" }, TAB);
  await w.send({ type: "route", url: "https://example.com/home" }, TAB);
  await w.send({ type: "route", url: "https://example.com/other" }, { ...TAB, frameId: 3 });
  await w.send({ type: "step", envelope: stepEnvelope(Date.now()) }, TAB);
  await w.send({ type: "events", events: [
    { kind: "console", tsMs: 5, entry: { ts: new Date(5).toISOString(), level: "error", text: "x" }, redactions: 0 },
    { kind: "net", tsMs: 6, entry: { startedDateTime: new Date(6).toISOString() }, redactions: 1 },
    { kind: "evil", tsMs: 7, entry: {} },
  ] }, TAB);
  await w.send({ type: "assertion", assertion: { type: "text", expected: "Hi", source: "auto", confirmed: false } }, TAB);
  const events = w.tables().events.filter((e) => e.session === id);
  assert.deepEqual(events.map((e) => e.kind), ["step", "step", "step", "console", "net", "assertion"]);
  const navigations = events.filter((e) => e.kind === "step" && e.step.type === "navigate");
  assert.equal(navigations.length, 2, "page-load always records; a repeated route does not; sub-frames never navigate");
  assert.ok(navigations[0].step.url.includes("access_token=<redacted>"), "navigation URLs are redacted in the worker too");
  assert.deepEqual(events.filter((e) => e.kind === "step").map((e) => e.seq), [1, 2, 3]);
});

test("stop finalizes the session, removes the scripts and tells the page to stop", async () => {
  const w = loadWorker();
  const { id } = await w.send(START, POPUP);
  const stopped = await w.send({ target: "worker", type: "stop" }, POPUP);
  assert.deepEqual(stopped, { ok: true, id });
  assert.equal(w.registered.length, 0);
  assert.deepEqual(plain(w.calls.sentToTab[0]), [7, { type: "stop" }]);
  const meta = w.tables().sessions[0];
  assert.equal(meta.id, id);
  assert.deepEqual(meta.allowlist, ["example.com"]);
  assert.equal(meta.video, null);
  assert.equal(meta.recorderVersion, "0.7.0");
  assert.equal(Object.keys(w.sessionStorage).length, 0, "recording state is cleared");
  assert.equal((await w.send({ target: "worker", type: "stop" }, POPUP)).error, "not-recording");
  assert.equal((await w.send({ type: "hello" }, TAB)).record, false, "no recording, no capture");
});

test("closing the recorded tab stops the recording", async () => {
  const w = loadWorker();
  await w.send(START, POPUP);
  await w.listeners.removed[0](9);
  assert.equal(w.tables().sessions.length, 0, "another tab closing changes nothing");
  await w.listeners.removed[0](7);
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.equal(w.tables().sessions.length, 1);
});
