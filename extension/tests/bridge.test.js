"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");
const { spawn, spawnSync } = require("node:child_process");
const crypto = require("node:crypto");
const http = require("node:http");

const bridge = require("../src/lib/bridge.js");
const zip = require("../src/lib/zip.js");

const ROOT = path.resolve(__dirname, "..", "..");
const CLI = path.join(ROOT, "plugins", "qa-squad", "bin", "qa-cli");
const FIXTURE = path.join(ROOT, "tests", "fixtures", "sessions", "sample-login");
const EXTENSION_ORIGIN = "chrome-extension://mohfnagkifebchacloljnlbkllcocpdn";
const SESSION_ID = "sample-login";
const VIDEO = "video.webm";
const STEPS = "steps.json";

const KEY = "ab".repeat(32);
const OTHER_KEY = "cd".repeat(32);
const SIGNING_HEADERS = ["x-qa-timestamp", "x-qa-nonce", "x-qa-content-sha256", "x-qa-signature"];
const RESPONSE_HEADER = "x-qa-response-signature";
const HEALTH = { ok: true, service: "qa-squad-daemon", api: 1 };

function sha256(data) {
  return crypto.createHash("sha256").update(data).digest("hex");
}

function mac(key, parts) {
  return crypto.createHmac("sha256", Buffer.from(key, "hex")).update(parts.join("\n")).digest("hex");
}

function bodyOf(init) {
  const body = init.body;
  if (body === undefined || body === null) return Buffer.alloc(0);
  return typeof body === "string" ? Buffer.from(body, "utf8") : Buffer.from(body);
}

function plainReply(status, body, headers) {
  const map = new Map(Object.entries(headers || {}).map(([k, v]) => [k.toLowerCase(), v]));
  return { ok: status >= 200 && status < 300, status, headers: { get: (name) => map.get(name.toLowerCase()) ?? null }, text: async () => JSON.stringify(body) };
}

/** A stand-in for the daemon that verifies request signatures and signs its replies like qa_daemon.py. */
function signedReply(key, init, url, status, body) {
  const text = JSON.stringify(body);
  const nonce = init.headers["X-QA-Nonce"];
  const signature = mac(key, ["qa-squad-response-v1", nonce, String(status), sha256(text)]);
  return plainReply(status, body, { "X-QA-Response-Signature": signature });
}

function requestIsSigned(key, init, url) {
  const h = init.headers;
  const target = new URL(url).pathname + new URL(url).search;
  const digest = sha256(bodyOf(init));
  const expected = mac(key, ["qa-squad-request-v1", init.method, target, h["X-QA-Timestamp"], h["X-QA-Nonce"], digest]);
  return h["X-QA-Content-SHA256"] === digest && h["X-QA-Signature"] === expected;
}

function fakeDaemon(handler, key) {
  const calls = [];
  const fetchFn = async (url, init) => {
    const u = new URL(url);
    calls.push({ url: u.pathname + u.search, method: init.method, headers: init.headers, size: bodyOf(init).length });
    if (!requestIsSigned(key || KEY, init, url)) return plainReply(401, { error: "missing or invalid request signature" });
    const [status, body] = handler(init.method + " " + u.pathname, init) || [200, { id: "x" }];
    return signedReply(key || KEY, init, url, status, body);
  };
  return { fetchFn, calls };
}

test("settings are normalized and the daemon mode needs a key", async () => {
  const area = { data: {}, async get(key) { return { [key]: this.data[key] }; }, async set(obj) { Object.assign(this.data, obj); } };
  assert.deepEqual(await bridge.loadSettings(area), { port: bridge.DEFAULT_PORT, key: "", mode: "zip" });
  await bridge.saveSettings(area, { port: 99999, key: KEY, mode: "daemon" });
  const saved = await bridge.loadSettings(area);
  assert.equal(saved.port, bridge.DEFAULT_PORT, "an invalid port falls back to the default");
  assert.equal(bridge.daemonEnabled(saved), true);
  assert.equal(bridge.daemonEnabled({ ...saved, key: "" }), false);
  assert.equal(bridge.daemonEnabled({ ...saved, mode: "zip" }), false);
  await bridge.saveSettings(area, { port: 4000, key: "not-a-key", mode: "daemon" });
  assert.equal((await bridge.loadSettings(area)).key, "", "a malformed key is dropped");
});

test("the client only builds loopback URLs and rejects invalid ports", () => {
  assert.throws(() => bridge.baseUrl(0));
  assert.throws(() => bridge.baseUrl("47615"));
  assert.equal(bridge.baseUrl(1234), "http://" + bridge.LOOPBACK_HOST + ":1234");
});

test("sendSession verifies the daemon first, uploads in order, signs every request and never sends the key", async () => {
  const daemon = fakeDaemon((where) => (where === "GET /v1/health" ? [200, HEALTH] : [200, { status: "ok", id: "s1" }]));
  const client = bridge.createClient({ fetch: daemon.fetchFn, port: 4000, key: KEY });
  const files = { "meta.json": "{}", [STEPS]: "{}", "frames/step-1.jpg": new Uint8Array(3), [VIDEO]: new Uint8Array(10), SHA256SUMS: "x" };
  await client.sendSession("s1", files, { chunkBytes: 4 });
  assert.deepEqual(daemon.calls.map((c) => c.method + " " + c.url), [
    "GET /v1/health", "POST /v1/sessions", "PUT /v1/sessions/s1/files/frames/step-1.jpg", "PUT /v1/sessions/s1/files/meta.json",
    "PUT /v1/sessions/s1/files/steps.json", "PUT /v1/sessions/s1/chunks/video?index=0",
    "PUT /v1/sessions/s1/chunks/video?index=1", "PUT /v1/sessions/s1/chunks/video?index=2",
    "PUT /v1/sessions/s1/files/SHA256SUMS", "POST /v1/sessions/s1/finish",
  ]);
  assert.deepEqual(daemon.calls.filter((c) => c.url.includes("chunks")).map((c) => c.size), [4, 4, 2]);
  const nonces = new Set();
  for (const call of daemon.calls) {
    const names = Object.keys(call.headers).map((n) => n.toLowerCase());
    for (const required of SIGNING_HEADERS) assert.ok(names.includes(required), call.url + " lacks " + required);
    assert.ok(!names.includes("authorization"), "no Authorization header is ever sent");
    assert.ok(!JSON.stringify(call.headers).includes(KEY), "the key never appears in a header");
    assert.match(call.headers["X-QA-Nonce"], /^[0-9a-f]{32}$/);
    nonces.add(call.headers["X-QA-Nonce"]);
  }
  assert.equal(nonces.size, daemon.calls.length, "every request uses a fresh nonce");
});

test("a failed upload is discarded and a stale open upload is replaced once", async () => {
  let opens = 0;
  const daemon = fakeDaemon((where) => {
    if (where === "GET /v1/health") return [200, HEALTH];
    if (where === "POST /v1/sessions" && opens++ === 0) return [409, { error: "already open" }];
    if (where.includes("/files/steps.json")) return [422, { error: "invalid session" }];
    return [200, { id: "s2" }];
  });
  const client = bridge.createClient({ fetch: daemon.fetchFn, port: 4000, key: KEY });
  await assert.rejects(client.sendSession("s2", { "meta.json": "{}", [STEPS]: "{}", SHA256SUMS: "x" }), (e) => e.status === 422);
  const seen = daemon.calls.map((c) => c.method + " " + c.url);
  assert.equal(seen.filter((s) => s === "DELETE /v1/sessions/s2/upload").length, 2, "the stale upload and the failed one are both discarded");
  assert.equal(opens, 2);
});

test("fetch failures are DaemonDown and fall back to the ZIP; refusals do not, except auth, 5xx and untrusted peers", async () => {
  const closed = await new Promise((resolve) => {
    const server = net.createServer().listen(0, bridge.LOOPBACK_HOST, () => {
      const { port } = server.address();
      server.close(() => resolve(port));
    });
  });
  const client = bridge.createClient({ port: closed, key: KEY });
  assert.equal(await client.check(), "down");
  await assert.rejects(client.sendSession("s3", { SHA256SUMS: "x" }), (e) => e instanceof bridge.DaemonDown && bridge.shouldFallback(e));
  for (const [status, fallback] of [[401, true], [403, true], [500, true], [409, false], [413, false], [422, false]]) {
    assert.equal(bridge.shouldFallback(new bridge.DaemonRejected(status, "x")), fallback, String(status));
  }
  assert.equal(bridge.shouldFallback(new bridge.DaemonUntrusted("x")), true);
});

test("an unpaired client refuses to talk to the daemon", async () => {
  const daemon = fakeDaemon(() => [200, HEALTH]);
  const client = bridge.createClient({ fetch: daemon.fetchFn, port: 4000 });
  await assert.rejects(client.sendSession("s4", { SHA256SUMS: "x" }), (e) => e instanceof bridge.DaemonRejected && e.status === 401);
  assert.equal(daemon.calls.length, 0, "no request leaves without a key");
});

// ------------------------------------------------------------------ impostors (port squatting)
function recordingImpostor(respond) {
  const seen = [];
  const fetchFn = async (url, init) => {
    seen.push({ url, method: init.method, headers: init.headers || {}, body: init.body });
    return respond(url, init);
  };
  return { fetchFn, seen };
}

const SESSION_FILES = { "meta.json": "{\"secret\":\"session-data\"}", [STEPS]: "{}", SHA256SUMS: "x" };

test("a fake server that answers 200 without the key gets no session data and the send falls back", async () => {
  const impostor = recordingImpostor(() => plainReply(200, HEALTH));
  const client = bridge.createClient({ fetch: impostor.fetchFn, port: 4000, key: KEY });
  await assert.rejects(client.sendSession("s5", SESSION_FILES), (e) => e instanceof bridge.DaemonUntrusted && bridge.shouldFallback(e));
  assert.equal(await client.check(), "untrusted");
  const bodies = impostor.seen.filter((c) => c.body !== undefined && c.body !== null);
  assert.equal(bodies.length, 0, "no request with a body reaches the impostor");
  assert.ok(impostor.seen.every((c) => c.method === "GET" || c.method === "DELETE"));
  assert.ok(impostor.seen.every((c) => !JSON.stringify(c.headers).includes(KEY)), "the key is never sent to the impostor");
});

test("a fake server that signs with another key or replays a captured reply is untrusted too", async () => {
  const otherKey = async (url, init) => signedReply(OTHER_KEY, init, url, 200, HEALTH);
  await assert.rejects(bridge.createClient({ fetch: otherKey, port: 4000, key: KEY }).verifyDaemon(), (e) => e instanceof bridge.DaemonUntrusted);

  let captured = null;
  const honest = fakeDaemon(() => [200, HEALTH]);
  const record = async (url, init) => { captured = await honest.fetchFn(url, init); return captured; };
  await bridge.createClient({ fetch: record, port: 4000, key: KEY }).verifyDaemon();
  const replayer = bridge.createClient({ fetch: async () => captured, port: 4000, key: KEY });
  await assert.rejects(replayer.verifyDaemon(), (e) => e instanceof bridge.DaemonUntrusted, "a reply signed for another nonce is refused");
});

test("a daemon that turns into an impostor mid-upload stops the transfer", async () => {
  let puts = 0;
  const daemon = fakeDaemon(() => [200, HEALTH]);
  const fetchFn = async (url, init) => {
    if (init.method === "PUT") {
      puts += 1;
      return plainReply(200, { file: "x" });
    }
    return daemon.fetchFn(url, init);
  };
  const client = bridge.createClient({ fetch: fetchFn, port: 4000, key: KEY });
  await assert.rejects(client.sendSession("s6", { "meta.json": "{}", [STEPS]: "{}", SHA256SUMS: "x" }), (e) => e instanceof bridge.DaemonUntrusted);
  assert.equal(puts, 1, "the first unsigned reply ends the upload");
});

test("pairing against an impostor fails and never sends the code", async () => {
  const code = "ABCD-EFGH-JKLM";
  const garbage = recordingImpostor(() => plainReply(200, { server_nonce: "00".repeat(16), wrapped_key: "11".repeat(32), proof: "22".repeat(32) }));
  await assert.rejects(bridge.createClient({ fetch: garbage.fetchFn, port: 4000 }).pair(code), (e) => e instanceof bridge.DaemonUntrusted);
  const old = recordingImpostor(() => plainReply(200, { token: KEY }));
  await assert.rejects(bridge.createClient({ fetch: old.fetchFn, port: 4000 }).pair(code), (e) => e instanceof bridge.DaemonUntrusted);
  for (const impostor of [garbage, old]) {
    const sent = impostor.seen.map((c) => String(c.body) + JSON.stringify(c.headers)).join("");
    assert.ok(!sent.includes("ABCDEFGHJKLM") && !sent.includes("ABCD-EFGH-JKLM"), "the pairing code is never sent");
    const body = JSON.parse(impostor.seen[0].body);
    assert.deepEqual(Object.keys(body).sort(), ["client_nonce", "proof"]);
  }
});

test("pairing accepts a daemon that proves it knows the code and unwraps the key", async () => {
  const normalized = "ABCDEFGHJKLM";
  const honest = async (url, init) => {
    const { client_nonce: cn } = JSON.parse(init.body);
    const hmac = (parts) => crypto.createHmac("sha256", normalized).update(parts.join("\n")).digest();
    const serverNonce = "5a".repeat(16);
    const pad = hmac(["qa-squad-pair-wrap-v1", cn, serverNonce]);
    const wrapped = Buffer.from(KEY, "hex").map((byte, i) => byte ^ pad[i]).toString("hex");
    const proof = hmac(["qa-squad-pair-server-v1", cn, serverNonce, wrapped]).toString("hex");
    return plainReply(200, { server_nonce: serverNonce, wrapped_key: wrapped, proof });
  };
  assert.equal(await bridge.createClient({ fetch: honest, port: 4000 }).pair("abcd efgh-jklm"), KEY);
  await assert.rejects(bridge.createClient({ fetch: honest, port: 4000 }).pair("ZZZZ-ZZZZ-ZZZZ"), (e) => e instanceof bridge.DaemonUntrusted, "a wrong code cannot validate the daemon proof");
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

test("pairing, signed upload and finish against the real daemon store the session", async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "qa-bridge-"));
  const daemon = await startDaemon(dir);
  try {
    const code = spawnSync("python3", [CLI, "daemon", "key", "--pair"], { env: daemon.env, encoding: "utf8" }).stdout.trim();
    assert.match(code, /^[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}$/);
    const anon = bridge.createClient({ port: daemon.port, fetch: withOrigin(EXTENSION_ORIGIN) });
    assert.equal(await anon.check(), "unverified");
    await assert.rejects(anon.pair("AAAA-AAAA-AAAA"), (e) => e.status === 403);
    const key = await anon.pair(code);
    assert.match(key, /^[0-9a-f]{64}$/);
    assert.equal(JSON.parse(fs.readFileSync(path.join(dir, "config", "daemon.json"), "utf8")).key, key, "the unwrapped key is the daemon key");
    await assert.rejects(anon.pair(code), (e) => e.status === 403, "a pairing code works once");

    const client = bridge.createClient({ port: daemon.port, key, fetch: withOrigin(EXTENSION_ORIGIN) });
    assert.equal(await client.check(), "verified");
    const stranger = bridge.createClient({ port: daemon.port, key: OTHER_KEY, fetch: withOrigin(EXTENSION_ORIGIN) });
    assert.equal(await stranger.check(), "down", "a wrong key is refused with 401");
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

test("a real HTTP server squatting on the port gets no session data and pairing against it fails", async () => {
  const received = [];
  const squatter = http.createServer((req, res) => {
    const chunks = [];
    req.on("data", (c) => chunks.push(c));
    req.on("end", () => {
      received.push({ method: req.method, url: req.url, headers: req.headers, body: Buffer.concat(chunks).toString("utf8") });
      res.setHeader("Content-Type", "application/json");
      res.end(JSON.stringify({ ...HEALTH, token: "x" }));
    });
  });
  await new Promise((resolve) => squatter.listen(0, bridge.LOOPBACK_HOST, resolve));
  const { port } = squatter.address();
  try {
    const client = bridge.createClient({ port, key: KEY });
    await assert.rejects(client.sendSession("s7", SESSION_FILES), (e) => e instanceof bridge.DaemonUntrusted && bridge.shouldFallback(e));
    await assert.rejects(bridge.createClient({ port }).pair("ABCD-EFGH-JKLM"), (e) => e instanceof bridge.DaemonUntrusted);
    const everything = JSON.stringify(received);
    assert.ok(!everything.includes("session-data"), "no session data reached the squatter");
    assert.ok(!everything.includes(KEY), "the key never reached the squatter");
    assert.ok(!everything.toUpperCase().includes("ABCDEFGHJKLM") && !everything.includes("ABCD-EFGH-JKLM"), "the code never reached the squatter");
    assert.ok(received.every((r) => !("authorization" in r.headers)), "no Authorization header is ever sent");
  } finally {
    await new Promise((resolve) => squatter.close(resolve));
  }
});
