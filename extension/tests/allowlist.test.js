"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const allowlist = require("../src/lib/allowlist.js");

test("entries are validated", () => {
  for (const good of ["example.com", "*.example.com", "localhost:3000", "app.staging.example.com"]) {
    assert.equal(allowlist.isValidEntry(good), true, good);
  }
  for (const bad of ["", "*", "*.", "http://example.com", "exa mple.com", "a..b", "-a.com", "example.com:abc", "ex/ample.com"]) {
    assert.equal(allowlist.isValidEntry(bad), false, bad);
  }
});

test("parseAllowlist splits, lowercases and de-duplicates", () => {
  assert.deepEqual(allowlist.parseAllowlist(" Example.com, *.Example.com\nexample.com "), ["example.com", "*.example.com"]);
  assert.deepEqual(allowlist.invalidEntries(["example.com", "bad host"]), ["bad host"]);
});

test("the domain gate records nothing outside the allowlist", () => {
  const list = ["example.com", "*.staging.example.com", "localhost:3000"];
  assert.equal(allowlist.matchesAllowlist("https://example.com/login", list), true);
  assert.equal(allowlist.matchesAllowlist("http://example.com:8080/", list), true, "no port in the entry means any port");
  assert.equal(allowlist.matchesAllowlist("https://app.staging.example.com/", list), true);
  assert.equal(allowlist.matchesAllowlist("https://staging.example.com/", list), false, "wildcard excludes the apex");
  assert.equal(allowlist.matchesAllowlist("http://localhost:3000/", list), true);
  assert.equal(allowlist.matchesAllowlist("http://localhost:3001/", list), false, "port must match when listed");
  for (const outside of [
    "https://evil.com/", "https://example.com.evil.com/", "https://notexample.com/",
    "https://example.org/", "ftp://example.com/", "chrome://extensions", "about:blank", "file:///etc/passwd", "not a url", "",
  ]) {
    assert.equal(allowlist.matchesAllowlist(outside, list), false, outside);
  }
  assert.equal(allowlist.matchesAllowlist("https://example.com/", []), false, "empty allowlist records nothing");
  assert.equal(allowlist.matchesAllowlist("https://example.com/", ["bad host"]), false, "invalid entries match nothing");
});

test("origin patterns ignore ports and dedupe", () => {
  assert.deepEqual(allowlist.originPatterns(["example.com", "example.com:8080", "*.example.com", "bad host"]), [
    "*://example.com/*", "*://*.example.com/*",
  ]);
});
