"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const har = require("../src/lib/har.js");
const { assertHar12 } = require("./helpers.js");

const RAW = {
  method: "post",
  url: "https://example.com/api/login?next=%2Fhome&access_token=abc123",
  requestHeaders: [["Content-Type", "application/json"], ["Authorization", "Bearer abc123456"], ["Cookie", "sid=1"]],
  requestBody: '{"user":"ada","password":"hunter2"}',
  status: 200,
  statusText: "OK",
  responseHeaders: { "content-type": "application/json", "set-cookie": "sid=2", "x-request-id": "r1" },
  mimeType: "application/json",
  responseBody: '{"token":"t-123","name":"Ada"}',
  size: 31,
  startedMs: Date.UTC(2026, 11, 15, 10, 0, 7, 100),
  durationMs: 140.55,
  initiator: "fetch",
};

test("a built entry is valid HAR 1.2 and carries the _qa fields", () => {
  const { entry, redactions } = har.buildEntry(RAW, { captureBodies: true });
  assertHar12(har.buildHar([entry], "0.7.0"));
  assert.equal(entry.startedDateTime, "2026-12-15T10:00:07.100Z");
  assert.equal(entry.request.method, "POST");
  assert.equal(entry.time, 140.6);
  assert.equal(entry._qa_step_ref, null);
  assert.equal(entry._qa_video_offset_ms, null);
  assert.equal(entry._qa_initiator, "fetch");
  assert.ok(redactions >= 5);
});

test("no secret survives in the serialized entry", () => {
  const text = JSON.stringify(har.buildEntry(RAW, { captureBodies: true }).entry);
  for (const secret of ["abc123456", "access_token=abc123", "sid=1", "sid=2", "hunter2", "t-123"]) {
    assert.ok(!text.includes(secret), secret);
  }
  assert.ok(text.includes("<redacted>") && text.includes("<masked>"));
  assert.ok(text.includes("x-request-id"), "harmless headers are kept");
});

test("bodies are off by default", () => {
  const { entry } = har.buildEntry(RAW);
  assert.equal(entry.request.postData, undefined);
  assert.equal(entry.response.content.text, undefined);
});

test("queryString lists redacted pairs", () => {
  const { entry } = har.buildEntry(RAW);
  assert.deepEqual(entry.request.queryString, [
    { name: "next", value: "/home" }, { name: "access_token", value: "<redacted>" },
  ]);
});

test("non-text bodies are never captured and failures become status 0", () => {
  const image = har.buildEntry({ ...RAW, mimeType: "image/png", responseBody: "binary", requestBody: null }, { captureBodies: true });
  assert.equal(image.entry.response.content.text, undefined);
  const failed = har.buildEntry({ method: "GET", url: "https://example.com/x", status: 0, statusText: "Failed to fetch", startedMs: 0, durationMs: 5 });
  assert.equal(failed.entry.response.status, 0);
  assertHar12(har.buildHar([failed.entry], "0.7.0"));
});

test("headersToList accepts every input shape", () => {
  const headers = new Headers({ A: "1" });
  assert.deepEqual(har.headersToList(headers), [{ name: "a", value: "1" }]);
  assert.deepEqual(har.headersToList({ B: 2 }), [{ name: "B", value: "2" }]);
  assert.deepEqual(har.headersToList([{ name: "C", value: "3" }, ["D", "4"]]), [{ name: "C", value: "3" }, { name: "D", value: "4" }]);
  assert.deepEqual(har.headersToList(undefined), []);
});
