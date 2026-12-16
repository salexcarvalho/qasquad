"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { spawnSync } = require("node:child_process");

const session = require("../src/lib/session.js");
const steps = require("../src/lib/steps.js");
const harLib = require("../src/lib/har.js");
const zip = require("../src/lib/zip.js");
const { assertHar12 } = require("./helpers.js");

const ROOT = path.resolve(__dirname, "..", "..");
const CLI = path.join(ROOT, "plugins", "qa-squad", "bin", "qa-cli");
const T0 = Date.UTC(2026, 11, 15, 10, 0, 0);
const at = (seconds) => T0 + seconds * 1000;
const PATH = [{ tag: "html", nth: 1, siblings: 1, classes: [] }, { tag: "body", nth: 1, siblings: 1, classes: [] }, { tag: "button", nth: 1, siblings: 1, classes: [] }];

function input(label, type, name, extra) {
  return { tag: "input", id: "", classes: [], attrs: { type }, labelText: label, field: { type, name }, path: PATH, ...extra };
}

function stepEvent(built, seq) {
  return { kind: "step", seq, tsMs: built.tsMs, step: built.step, redactions: built.redactions };
}

function netEvent(raw) {
  const built = harLib.buildEntry({ method: "GET", requestHeaders: [], responseHeaders: [], size: 10, durationMs: 20, ...raw }, { captureBodies: false });
  return { kind: "net", tsMs: built.startedMs, entry: built.entry, redactions: built.redactions };
}

function consoleEvent(tsMs, level, text) {
  return { kind: "console", tsMs, entry: { ts: new Date(tsMs).toISOString(), level, source: "console", text }, redactions: 0 };
}

function recordedEvents() {
  return [
    stepEvent(steps.navigateStep("https://example.com/login", { nowMs: at(1) }), 1),
    stepEvent(steps.changeStep(input("Email", "text", "email"), "ada@example.com", { nowMs: at(3) }), 2),
    stepEvent(steps.changeStep(input("Password", "password", "pw"), "hunter2", { nowMs: at(5) }), 3),
    stepEvent(steps.clickStep({ tag: "button", id: "", classes: [], attrs: { type: "submit", "data-testid": "login-submit" }, text: "Sign in", path: PATH }, { nowMs: at(7) }), 4),
    netEvent({ url: "https://example.com/api/login", method: "POST", status: 200, statusText: "OK", requestHeaders: [{ name: "Authorization", value: "Bearer abc123456" }], responseHeaders: [{ name: "Set-Cookie", value: "sid=1" }], mimeType: "application/json", startedMs: at(7.1) }),
    netEvent({ url: "https://example.com/api/widgets?access_token=abc", status: 500, statusText: "Server Error", mimeType: "application/json", startedMs: at(8.2) }),
    netEvent({ url: "https://example.com/early.js", status: 200, startedMs: at(0.5), mimeType: "text/javascript" }),
    consoleEvent(at(8.3), "error", "Failed to load widgets: HTTP 500"),
    { kind: "assertion", tsMs: at(9), assertion: { type: "text", expected: "Dashboard", source: "user", confirmed: true } },
  ];
}

function base(extra) {
  return {
    id: "rec-20261215-100000-ab12", title: "Login flow", startUrl: "https://example.com/login", startedMs: T0, endedMs: at(20),
    userAgent: "Mozilla/5.0 Chrome/130", viewport: { width: 1280, height: 720 }, recorderVersion: "0.7.0",
    allowlist: ["example.com"], events: recordedEvents(), video: null, frames: {}, ...extra,
  };
}

test("assembling a session correlates console and requests with the active step", async () => {
  const out = await session.buildSession(base());
  assert.deepEqual(out.leaks, []);
  const doc = JSON.parse(out.files["steps.json"]);
  assert.equal(doc.schema, "qa-squad/session/1");
  assert.deepEqual(doc.steps.map((s) => s.type), ["setViewport", "navigate", "change", "change", "click"]);
  assert.deepEqual(doc.steps[4].assertions, [{ type: "text", expected: "Dashboard", source: "user", confirmed: true }]);
  const har = JSON.parse(out.files["network.har"]);
  assertHar12(har);
  const refs = Object.fromEntries(har.log.entries.map((e) => [new URL(e.request.url).pathname, e._qa_step_ref]));
  assert.deepEqual(refs, { "/early.js": null, "/api/login": 4, "/api/widgets": 4 });
  const consoleLine = JSON.parse(out.files["console.jsonl"].trim());
  assert.equal(consoleLine.step_ref, 4);
  assert.equal(out.stats.requests, 3);
});

test("no output contains a typed password or a redacted header value", async () => {
  const out = await session.buildSession(base());
  for (const [name, content] of Object.entries(out.files)) {
    const text = typeof content === "string" ? content : Buffer.from(content).toString("latin1");
    for (const secret of ["hunter2", "Bearer abc123456", "sid=1", "access_token=abc"]) {
      assert.ok(!text.includes(secret), `${secret} leaked into ${name}`);
    }
  }
  const meta = JSON.parse(out.files["meta.json"]);
  assert.equal(meta.masking.applied, true);
  assert.ok(meta.masking.redactions >= 4);
  assert.deepEqual(meta.allowlist, ["example.com"]);
});

test("video offsets follow the video start and frames map to final step indexes", async () => {
  const frame = new Uint8Array([0xff, 0xd8, 0xff]);
  const out = await session.buildSession(base({ video: { startedMs: at(2), bytes: new Uint8Array([1, 2, 3]) }, frames: { 4: frame, 99: frame } }));
  const doc = JSON.parse(out.files["steps.json"]);
  assert.deepEqual(doc.steps.map((s) => s.video_offset_ms), [null, 0, 1000, 3000, 5000]);
  assert.ok(Object.hasOwn(out.files, "video.webm"));
  assert.ok(Object.hasOwn(out.files, "frames/step-4.jpg"));
  assert.ok(!Object.hasOwn(out.files, "frames/step-99.jpg"), "unknown frames are dropped");
  const meta = JSON.parse(out.files["meta.json"]);
  assert.equal(meta.capture.video, true);
  assert.equal(meta.capture.frames, true);
  const har = JSON.parse(out.files["network.har"]);
  assert.ok(har.log.entries.some((e) => e._qa_video_offset_ms === 5100));
});

test("SHA256SUMS lists every other file with the right digest", async () => {
  const out = await session.buildSession(base());
  const lines = out.files["SHA256SUMS"].trim().split("\n");
  assert.deepEqual(lines.map((l) => l.split("  ")[1]), Object.keys(out.files).filter((n) => n !== "SHA256SUMS").sort());
  for (const line of lines) {
    const [digest, name] = line.split("  ");
    assert.equal(digest, await zip.sha256Hex(out.files[name]));
  }
});

test("the self-check refuses a session that still holds a secret", async () => {
  const events = recordedEvents();
  events[4].entry.request.headers.push({ name: "Authorization", value: "Bearer abc123456" });
  events.push(consoleEvent(at(8.4), "log", "debug token=abcd1234efgh"));
  events[1].step.value = "ada@example.com";
  events[2].step.value = "hunter2";
  events[2].step.masked = true;
  const out = await session.buildSession(base({ events }));
  const rules = out.leaks.map((l) => l.rule);
  assert.ok(rules.includes("unredacted-header"), rules.join());
  assert.ok(rules.includes("secret-shape-in-console"), rules.join());
  assert.ok(rules.includes("masked-step-with-value"), rules.join());
});

test("session ids are validated and generated safely", async () => {
  assert.equal(session.isValidId("rec-1"), true);
  for (const bad of ["", "../x", "a/b", "-a", "a".repeat(65)]) assert.equal(session.isValidId(bad), false, bad);
  assert.match(session.newSessionId(T0, "ab12cd34ef"), /^rec-20261215-100000-ab12cd34$/);
  await assert.rejects(session.buildSession(base({ id: "../evil" })), /invalid session id/);
});

function python() {
  const probe = spawnSync("python3", ["--version"], { encoding: "utf8" });
  return probe.status === 0 ? "python3" : null;
}

test("an exported ZIP imports into qa-cli, validates, passes mask-check and converts to a bug", { skip: python() === null }, async () => {
  const out = await session.buildSession(base());
  const archive = zip.createZip(session.zipEntries(base().id, out.files), T0);
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "qa-ext-"));
  try {
    const zipPath = path.join(dir, "qa-session.zip");
    fs.writeFileSync(zipPath, archive);
    const env = { ...process.env, CLAUDE_PROJECT_DIR: dir };
    const run = (...args) => spawnSync("python3", ["-I", CLI, ...args], { env, encoding: "utf8" });
    const imported = run("session", "import", zipPath);
    assert.equal(imported.status, 0, imported.stderr + imported.stdout);
    assert.equal(imported.stdout.trim(), "imported:" + base().id);
    assert.equal(run("session", "import", zipPath).stdout.trim(), "unchanged:" + base().id);
    assert.equal(run("session", "validate", base().id).status, 0);
    assert.equal(run("session", "mask-check", base().id).status, 0);
    const bug = run("session", "to-bug", base().id, "--step", "4", "--severity", "high");
    assert.equal(bug.status, 0, bug.stderr + bug.stdout);
    const report = fs.readFileSync(path.join(dir, "docs", "qa", "bugs", bug.stdout.trim(), "BUG-REPORT.md"), "utf8");
    assert.match(report, /HTTP 500 on GET https:\/\/example\.com\/api\/widgets/);
    assert.ok(!report.includes("hunter2"));
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
