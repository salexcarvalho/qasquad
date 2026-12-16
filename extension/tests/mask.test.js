"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const mask = require("../src/lib/mask.js");

const JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dBjftJeZ4CVPmB92K27uhbUJU1p1r";

test("password fields never expose the typed value", () => {
  const out = mask.maskValue("hunter2", { type: "password" });
  assert.deepEqual(out, { value: "<masked>", masked: true, count: 1 });
  assert.ok(!JSON.stringify(out).includes("hunter2"));
});

test("sensitive autocomplete, data-qa-mask and secret-like names are masked", () => {
  for (const field of [
    { type: "text", autocomplete: "cc-number" },
    { type: "text", autocomplete: "one-time-code" },
    { type: "text", autocomplete: "new-password" },
    { type: "text", hasMaskAttribute: true },
    { type: "text", name: "user_password" },
    { type: "text", id: "cvv" },
    { type: "text", label: "Security token" },
  ]) {
    assert.equal(mask.maskValue("secret-value-1", field).value, "<masked>", JSON.stringify(field));
  }
});

test("ordinary fields keep their value unless maskAll is on", () => {
  assert.equal(mask.maskValue("Ada", { type: "text", name: "first" }).value, "Ada");
  assert.equal(mask.maskValue("Ada", { type: "text", name: "first" }, { maskAll: true }).value, "<masked>");
});

test("secret shapes inside ordinary values are masked", () => {
  assert.equal(mask.maskValue(JWT, { type: "text" }).masked, true);
  assert.equal(mask.maskValue("4111 1111 1111 1111", { type: "text" }).masked, true);
  assert.equal(mask.maskValue("1234 5678 9012 3456", { type: "text" }).masked, false, "fails Luhn, so not a card");
  assert.equal(mask.maskValue("123.456.789-09", { type: "text" }).masked, true);
});

test("emails are kept by default and masked on request", () => {
  assert.equal(mask.maskValue("ada@example.com", { type: "email" }).value, "ada@example.com");
  assert.equal(mask.maskValue("ada@example.com", { type: "email" }, { maskEmails: true }).value, "<masked>");
});

test("sensitive headers are redacted, others are kept", () => {
  const { headers, count } = mask.redactHeaders([
    { name: "Authorization", value: "Bearer abc123456" },
    { name: "cookie", value: "sid=1" },
    { name: "Set-Cookie", value: "sid=1" },
    { name: "Proxy-Authorization", value: "x" },
    { name: "X-API-Key", value: "k" },
    { name: "X-Auth-Token", value: "t" },
    { name: "Accept", value: "*/*" },
  ]);
  assert.equal(count, 6);
  assert.deepEqual(headers.map((h) => h.value), ["<redacted>", "<redacted>", "<redacted>", "<redacted>", "<redacted>", "<redacted>", "*/*"]);
});

test("redacting headers twice is idempotent", () => {
  const once = mask.redactHeaders([{ name: "Authorization", value: "Bearer abc123456" }]);
  const twice = mask.redactHeaders(once.headers);
  assert.equal(twice.count, 0);
  assert.deepEqual(twice.headers, once.headers);
});

test("sensitive query parameters and URL credentials are redacted", () => {
  const out = mask.redactUrl("https://bob:pw@example.com/p?x=1&access_token=abc&apiKey=2&api_key=3&refresh_token=4&note=hi#frag");
  assert.ok(!out.url.includes("bob") && !out.url.includes("pw@"));
  assert.ok(out.url.includes("x=1") && out.url.includes("note=hi") && out.url.endsWith("#frag"));
  for (const secret of ["=abc", "=2&", "=3&", "=4&"]) assert.ok(!out.url.includes(secret), secret);
  assert.equal(out.count, 5);
  assert.deepEqual(mask.redactUrl("https://example.com/a?token=<redacted>").count, 0);
});

test("urls without a query string are untouched", () => {
  assert.deepEqual(mask.redactUrl("https://example.com/a@b"), { url: "https://example.com/a@b", count: 0 });
});

test("queryEntries decodes pairs", () => {
  assert.deepEqual(mask.queryEntries("https://example.com/?a=1&b=x%20y&c"), [
    { name: "a", value: "1" }, { name: "b", value: "x y" }, { name: "c", value: "" },
  ]);
  assert.deepEqual(mask.queryEntries("https://example.com/"), []);
});

test("JSON bodies mask sensitive keys at any depth and are truncated", () => {
  const body = JSON.stringify({ user: "ada", password: "p", nested: { authToken: "t", list: [{ secret: "s" }] } });
  const out = mask.redactBody(body, "application/json");
  const parsed = JSON.parse(out.text);
  assert.equal(parsed.user, "ada");
  assert.equal(parsed.password, "<masked>");
  assert.equal(parsed.nested.authToken, "<masked>");
  assert.equal(parsed.nested.list[0].secret, "<masked>");
  assert.equal(out.count, 3);
  assert.equal(mask.redactBody("x".repeat(100), "text/plain", 10).text.length, 10);
});

test("free text loses JWTs, bearer tokens, key assignments and CPF", () => {
  const out = mask.redactText(`Authorization: Bearer abc123456789 token=abcd1234 ${JWT} 123.456.789-09 password: hunter22`);
  for (const secret of ["abc123456789", "abcd1234", JWT, "123.456.789-09", "hunter22"]) {
    assert.ok(!out.text.includes(secret), secret);
  }
  assert.ok(out.count >= 5);
});

test("plain words after a key name are still redacted by the recorder (superset of the CLI check)", () => {
  assert.equal(mask.redactText("token: expired").count, 1);
});

test("redactText is idempotent on already redacted text", () => {
  const first = mask.redactText("token=abcd1234");
  assert.equal(mask.redactText(first.text).count, 0);
});

test("redaction survives hostile input without hanging", () => {
  const started = Date.now();
  mask.redactText("Bearer " + "a".repeat(200000));
  mask.redactText("1 ".repeat(100000));
  mask.redactUrl("https://example.com/?" + "a=&".repeat(50000));
  assert.ok(Date.now() - started < 3000, "linear-time patterns expected");
});

test("passesLuhn", () => {
  assert.equal(mask.passesLuhn("4111111111111111"), true);
  assert.equal(mask.passesLuhn("4111111111111112"), false);
});
