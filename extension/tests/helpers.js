"use strict";

// Shared helpers for the extension tests: a strict HAR 1.2 shape check and a tiny fake window.

const assert = require("node:assert/strict");

function assertHar12(har) {
  assert.equal(har.log.version, "1.2");
  assert.ok(har.log.creator.name && har.log.creator.version);
  assert.ok(Array.isArray(har.log.entries));
  for (const e of har.log.entries) {
    assert.match(e.startedDateTime, /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/);
    assert.equal(typeof e.time, "number");
    for (const key of ["method", "url", "httpVersion", "cookies", "headers", "queryString", "headersSize", "bodySize"]) {
      assert.ok(Object.hasOwn(e.request, key), "request." + key);
    }
    for (const key of ["status", "statusText", "httpVersion", "cookies", "headers", "content", "redirectURL", "headersSize", "bodySize"]) {
      assert.ok(Object.hasOwn(e.response, key), "response." + key);
    }
    assert.ok(Number.isInteger(e.response.content.size) && typeof e.response.content.mimeType === "string");
    assert.ok(e.cache && e.timings);
    for (const h of [...e.request.headers, ...e.response.headers]) {
      assert.equal(typeof h.name, "string");
      assert.equal(typeof h.value, "string");
    }
  }
}

function fakeWindow() {
  const listeners = {};
  const calls = { fetch: [], consoleOut: [] };
  class FakeXhr {
    constructor() {
      this.handlers = {};
      this.status = 0;
      this.statusText = "";
      this.responseType = "";
      this.responseText = "";
    }
    open() { return undefined; }
    setRequestHeader() { return undefined; }
    send() { return undefined; }
    addEventListener(type, handler) { this.handlers[type] = handler; }
    getAllResponseHeaders() { return "Content-Type: application/json\r\nSet-Cookie: sid=abc\r\n"; }
    getResponseHeader(name) { return name.toLowerCase() === "content-length" ? "12" : null; }
  }
  const win = {
    location: { href: "https://example.com/app?access_token=secret123" },
    fetch(input, init) {
      calls.fetch.push([input, init]);
      return Promise.resolve(new Response('{"ok":true,"password":"p"}', { status: 201, statusText: "Created", headers: { "Content-Type": "application/json", "Set-Cookie": "sid=1" } }));
    },
    XMLHttpRequest: FakeXhr,
    console: { debug() {}, log() {}, info() {}, warn() {}, error() {} },
    history: { pushState() {}, replaceState() {} },
    addEventListener(type, handler) { (listeners[type] = listeners[type] || []).push(handler); },
    removeEventListener(type, handler) { listeners[type] = (listeners[type] || []).filter((h) => h !== handler); },
  };
  return { win, listeners, calls, FakeXhr };
}

module.exports = { assertHar12, fakeWindow };
