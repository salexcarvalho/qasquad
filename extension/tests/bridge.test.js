"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");
const { spawn, spawnSync } = require("node:child_process");

const bridge = require("../src/lib/bridge.js");
const zip = require("../src/lib/zip.js");

const ROOT = path.resolve(__dirname, "..", "..");
const CLI = path.join(ROOT, "plugins", "qa-squad", "bin", "qa-cli");
const FIXTURE = path.join(ROOT, "tests", "fixtures", "sessions", "sample-login");
const EXTENSION_ORIGIN = "chrome-extension://mohfnagkifebchacloljnlbkllcocpdn";
const SESSION_ID = "sample-login";
const VIDEO = "video.webm";
const STEPS = "steps.json";

function reply(status, body) {
  return { ok: status >= 200 && status < 300, status, text: async () => JSON.stringify(body) };
}

test("settings are normalized and the daemon mode needs a token", async () => {
  const area = { data: {}, async get(key) { return { [key]: this.data[key] }; }, async set(obj) { Object.assign(this.data, obj); } };
  assert.deepEqual(await bridge.loadSettings(area), { port: bridge.DEFAULT_PORT, token: "", mode: "zip" });
  await bridge.saveSettings(area, { port: 99999, token: "t", mode: "daemon" });
  const saved = await bridge.loadSettings(area);
  assert.equal(saved.port, bridge.DEFAULT_PORT, "an invalid port falls back to the default");
  assert.equal(bridge.daemonEnabled(saved), true);
  assert.equal(bridge.daemonEnabled({ ...saved, token: "" }), false);
  assert.equal(bridge.daemonEnabled({ ...saved, mode: "zip" }), false);
});

test("the client only builds loopback URLs and rejects invalid ports", () => {
  assert.throws(() => bridge.baseUrl(0));
  assert.throws(() => bridge.baseUrl("47615"));
  assert.equal(bridge.baseUrl(1234), "http://" + bridge.LOOPBACK_HOST + ":1234");
});

test("sendSession opens, uploads files, chunks the video in order and finishes", async () => {
  const calls = [];
  const fetchFn = async (url, init) => {
    calls.push({ url: new URL(url).pathname + new URL(url).search, method: init.method, auth: init.headers.Authorization, size: init.body ? init.body.length : 0 });
    return reply(200, { status: "ok", id: "s1" });
  };
  const client = bridge.createClient({ fetch: fetchFn, port: 4000, token: "tok" });
  const files = { "meta.json": "{}", [STEPS]: "{}", "frames/step-1.jpg": new Uint8Array(3), [VIDEO]: new Uint8Array(10), SHA256SUMS: "x" };
  await client.sendSession("s1", files, { chunkBytes: 4 });
  const sequence = calls.map((c) => c.method + " " + c.url);
  assert.deepEqual(sequence, [
    "POST /v1/sessions", "PUT /v1/sessions/s1/files/frames/step-1.jpg", "PUT /v1/sessions/s1/files/meta.json",
    "PUT /v1/sessions/s1/files/steps.json", "PUT /v1/sessions/s1/chunks/video?index=0",
    "PUT /v1/sessions/s1/chunks/video?index=1", "PUT /v1/sessions/s1/chunks/video?index=2",
    "PUT /v1/sessions/s1/files/SHA256SUMS", "POST /v1/sessions/s1/finish",
  ]);
  assert.deepEqual(calls.filter((c) => c.url.includes("chunks")).map((c) => c.size), [4, 4, 2]);
  assert.ok(calls.every((c) => c.auth === "Bearer tok"));
});

test("a failed upload is discarded and a stale open upload is replaced once", async () => {
  const seen = [];
  let opens = 0;
  const fetchFn = async (url, init) => {
    const where = init.method + " " + new URL(url).pathname;
    seen.push(where);
    if (where === "POST /v1/sessions" && opens++ === 0) return reply(409, { error: "already open" });
    if (where.includes("/files/steps.json")) return reply(422, { error: "invalid session" });
    return reply(200, { id: "s2" });
  };
  const client = bridge.createClient({ fetch: fetchFn, port: 4000, token: "tok" });
  await assert.rejects(client.sendSession("s2", { "meta.json": "{}", [STEPS]: "{}", SHA256SUMS: "x" }), (e) => e.status === 422);
  assert.equal(seen.filter((s) => s === "DELETE /v1/sessions/s2/upload").length, 2, "the stale upload and the failed one are both discarded");
  assert.equal(opens, 2);
});

test("fetch failures are DaemonDown and fall back to the ZIP; refusals do not, except auth and 5xx", async () => {
  const closed = await new Promise((resolve) => {
    const server = net.createServer().listen(0, bridge.LOOPBACK_HOST, () => {
      const { port } = server.address();
      server.close(() => resolve(port));
    });
  });
  const client = bridge.createClient({ port: closed, token: "tok" });
  assert.equal(await client.health(), false);
  await assert.rejects(client.sendSession("s3", { SHA256SUMS: "x" }), (e) => e instanceof bridge.DaemonDown && bridge.shouldFallback(e));
  for (const [status, fallback] of [[401, true], [403, true], [500, true], [409, false], [413, false], [422, false]]) {
    assert.equal(bridge.shouldFallback(new bridge.DaemonRejected(status, "x")), fallback, String(status));
  }
});

// ------------------------------------------------------------------ against the real daemon
function withOrigin(origin) {
  return (url, init) => fetch(url, { ...init, headers: { ...init.headers, Origin: origin } });
}

function loadFixtureFiles() {
  const files = {};
  for (const name of ["meta.json", STEPS, "network.har", "console.jsonl"]) files[name] = fs.readFileSync(path.join(FIXTURE, name), "utf8");
  return files;
}

async function withSums(files) {
  const lines = [];
  for (const name of Object.keys(files).sort()) lines.push((await zip.sha256Hex(files[name])) + "  " + name);
  return { ...files, SHA256SUMS: lines.join("\n") + "\n" };
}

async function startDaemon(dir) {
  const env = { ...process.env, QA_SQUAD_CONFIG_DIR: path.join(dir, "config"), CLAUDE_PROJECT_DIR: dir };
  const sessions = path.join(dir, ".qa", "sessions");
  const child = spawn("python3", [CLI, "daemon", "start", "--foreground", "--port", "0"], { env, stdio: "ignore" });
  const state = path.join(dir, "config", "daemon.json");
  for (let i = 0; i < 100; i += 1) {
    if (fs.existsSync(state)) {
      const data = JSON.parse(fs.readFileSync(state, "utf8"));
      if (data.pid && data.port) return { child, env, port: data.port, sessions };
    }
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  child.kill();
  throw new Error("the daemon did not start");
}

test("pairing, upload and finish against the real daemon store the session", async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "qa-bridge-"));
  const daemon = await startDaemon(dir);
  try {
    const code = spawnSync("python3", [CLI, "daemon", "token", "--pair"], { env: daemon.env, encoding: "utf8" }).stdout.trim();
    assert.match(code, /^[A-Z2-9]{4}-[A-Z2-9]{4}$/);
    const anon = bridge.createClient({ port: daemon.port, fetch: withOrigin(EXTENSION_ORIGIN) });
    assert.equal(await anon.health(), true);
    await assert.rejects(anon.pair("WRONG-CODE"), (e) => e.status === 403);
    const token = await anon.pair(code);
    assert.match(token, /^[0-9a-f]{64}$/);
    await assert.rejects(anon.pair(code), (e) => e.status === 403, "a pairing code works once");

    const client = bridge.createClient({ port: daemon.port, token, fetch: withOrigin(EXTENSION_ORIGIN) });
    const files = loadFixtureFiles();
    const meta = JSON.parse(files["meta.json"]);
    meta.capture.video = true;
    files["meta.json"] = JSON.stringify(meta, null, 2) + "\n";
    files[VIDEO] = new Uint8Array([1, 2, 3, 4, 5, 6, 7, 8, 9, 10]);
    const result = await client.sendSession(SESSION_ID, await withSums(files), { chunkBytes: 4 });
    assert.equal(result.status, "imported");
    assert.deepEqual(fs.readFileSync(path.join(daemon.sessions, SESSION_ID, VIDEO)), Buffer.from(files[VIDEO]));

    const listed = spawnSync("python3", [CLI, "session", "list", "--json"], { env: daemon.env, encoding: "utf8" });
    assert.deepEqual(JSON.parse(listed.stdout).sessions.map((row) => row.id), [SESSION_ID], "no manual import is needed");
    const validated = spawnSync("python3", [CLI, "session", "validate", path.join(daemon.sessions, SESSION_ID), "--require-checksums"], { env: daemon.env, encoding: "utf8" });
    assert.match(validated.stdout, /PASS/);
  } finally {
    daemon.child.kill();
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
