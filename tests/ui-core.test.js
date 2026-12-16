"use strict";

// Tests for the local UI scripts (plugins/qa-squad/bin/ui): the signed client against the real
// daemon, and the page logic on a minimal fake DOM that refuses every HTML sink, so a hostile
// session cannot be turned into markup. A real browser run is described in tests/e2e/README.md.

const test = require("node:test");
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { spawnSync } = require("node:child_process");

const ROOT = path.resolve(__dirname, "..");
const BIN = path.join(ROOT, "plugins", "qa-squad", "bin");
const CLI = path.join(BIN, "qa-cli");
const FIXTURE = path.join(ROOT, "tests", "fixtures", "sessions", "sample-login");
const core = require(path.join(BIN, "ui", "core.js"));
const App = require(path.join(BIN, "ui", "app.js"));

const HOSTILE = "<img src=x onerror=alert(1)><script>alert(2)</script>";
const SESSION = "sample-login";
const API = "/v1/ui/sessions";
const ALLOWED_TAGS = new Set(["h1", "h2", "h3", "p", "ol", "ul", "li", "div", "span", "label", "input", "select", "option", "button", "code", "pre", "video", "section"]);
const ALLOWED_ATTRS = new Set(["type", "title", "aria-current", "hidden"]);

function startUi(dir) {
  const env = { ...process.env, QA_SQUAD_CONFIG_DIR: path.join(dir, "config"), CLAUDE_PROJECT_DIR: dir };
  const out = spawnSync("python3", [CLI, "ui", "--no-open", "--port", "0"], { env, encoding: "utf8", timeout: 60000 });
  assert.equal(out.status, 0, out.stderr);
  const found = /^http:\/\/127\.0\.0\.1:(\d+)\/ui(#k=[0-9a-f]{64}&e=\d+)$/.exec(out.stdout.trim());
  assert.ok(found, out.stdout);
  return { env, port: Number(found[1]), hash: found[2] };
}

function stopDaemon(daemon) {
  spawnSync("python3", [CLI, "daemon", "stop"], { env: daemon.env, encoding: "utf8", timeout: 30000 });
}

function sha256(buffer) {
  return crypto.createHash("sha256").update(buffer).digest("hex");
}

function installSession(dir, mutate) {
  const target = path.join(dir, ".qa", "sessions", SESSION);
  fs.cpSync(FIXTURE, target, { recursive: true });
  if (mutate) mutate(target);
  const names = fs.readdirSync(target).filter((n) => n !== "SHA256SUMS").sort();
  fs.writeFileSync(path.join(target, "SHA256SUMS"), names.map((n) => `${sha256(fs.readFileSync(path.join(target, n)))}  ${n}`).join("\n") + "\n");
  return target;
}

function pageFetch(port, { tamper } = {}) {
  const origin = `http://127.0.0.1:${port}`;
  return async (target, init) => {
    const reply = await fetch(origin + target, { ...init, headers: { ...init.headers, Origin: origin } });
    if (!tamper) return reply;
    const body = Buffer.from(await reply.arrayBuffer());
    return { ok: reply.ok, status: reply.status, headers: reply.headers, arrayBuffer: async () => tamper(body) };
  };
}

function makeClient(daemon, extra) {
  const parsed = core.parseFragment(daemon.hash);
  return core.createClient({
    key: parsed.key, expires: parsed.expires, subtle: crypto.webcrypto.subtle,
    randomBytes: (bytes) => crypto.webcrypto.getRandomValues(bytes), fetch: pageFetch(daemon.port, extra),
  });
}

test("the fragment parser accepts only the address qa-cli ui prints", () => {
  assert.deepEqual(core.parseFragment("#k=" + "a".repeat(64) + "&e=1800000000"), { key: "a".repeat(64), expires: 1800000000 });
  for (const bad of ["", "#k=short&e=1", "#k=" + "A".repeat(64) + "&e=1", "#k=" + "a".repeat(64), "#e=1&k=" + "a".repeat(64), "#k=" + "a".repeat(64) + "&e=1;x", undefined]) {
    assert.equal(core.parseFragment(bad), null, String(bad));
  }
});

test("the browser client signs like the daemon expects and rejects unsigned or altered replies", async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "qa-ui-core-"));
  installSession(dir);
  const daemon = startUi(dir);
  try {
    const client = makeClient(daemon);
    const listed = await client.call("GET", API);
    assert.equal(listed.status, 200);
    assert.equal(listed.trusted, true);
    assert.equal(listed.json().sessions[0].id, SESSION);
    const edited = await client.call("POST", `${API}/${SESSION}/edit`, { op: "move", index: 3, to: 2 });
    assert.equal(edited.status, 200);
    assert.equal(edited.json().steps[2].name, "Password");
    const onDisk = JSON.parse(fs.readFileSync(path.join(dir, ".qa", "sessions", SESSION, "steps.json"), "utf8"));
    assert.equal(onDisk.steps[2].name, "Password", "steps.json changed through the signed call");
    const refused = await client.call("POST", `${API}/${SESSION}/edit`, { op: "format" });
    assert.equal(refused.status, 400);
    assert.equal(refused.trusted, true, "an error reply is signed too");

    const forged = makeClient(daemon, { tamper: (body) => Buffer.concat([body, Buffer.from(" ")]) });
    await assert.rejects(forged.call("GET", API), core.UntrustedReply, "a reply altered on the way is refused");

    const stranger = core.createClient({
      key: "cd".repeat(32), expires: core.parseFragment(daemon.hash).expires, subtle: crypto.webcrypto.subtle,
      randomBytes: (bytes) => crypto.webcrypto.getRandomValues(bytes), fetch: pageFetch(daemon.port),
    });
    const denied = await stranger.call("GET", API);
    assert.equal(denied.status, 401);
    assert.equal(denied.trusted, false);

    const replayHeaders = {};
    const spy = core.createClient({
      key: core.parseFragment(daemon.hash).key, expires: core.parseFragment(daemon.hash).expires, subtle: crypto.webcrypto.subtle,
      randomBytes: (bytes) => crypto.webcrypto.getRandomValues(bytes),
      fetch: async (target, init) => { Object.assign(replayHeaders, init.headers); return pageFetch(daemon.port)(target, init); },
    });
    await spy.call("GET", API);
    const again = await pageFetch(daemon.port)(API, { method: "GET", headers: replayHeaders });
    assert.equal(again.status, 401, "a captured request cannot be replayed");
  } finally {
    stopDaemon(daemon);
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------- fake DOM
class FakeNode {
  constructor(tag, doc) {
    this.tag = tag;
    this.doc = doc;
    this.children = [];
    this.attrs = {};
    this.listeners = {};
    this.className = "";
    this.value = "";
    this.currentTime = 0;
    this.own = "";
    doc.created.push(this);
  }
  get textContent() { return this.children.length ? this.children.map((c) => c.textContent).join("") : this.own; }
  set textContent(value) { this.children = []; this.own = String(value); }
  get firstChild() { return this.children[0]; }
  appendChild(child) { this.children.push(child); return child; }
  replaceChildren(...nodes) { this.children = nodes; this.own = ""; }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  removeAttribute(name) { delete this.attrs[name]; }
  addEventListener(name, fn) { (this.listeners[name] ||= []).push(fn); }
  dispatch(name, event) { return Promise.all((this.listeners[name] || []).map((fn) => fn({ target: this, ...event }))); }
  set innerHTML(_v) { throw new Error("innerHTML is an HTML sink"); }
  set outerHTML(_v) { throw new Error("outerHTML is an HTML sink"); }
  insertAdjacentHTML() { throw new Error("insertAdjacentHTML is an HTML sink"); }
  walk(visit) { visit(this); this.children.forEach((c) => c.walk && c.walk(visit)); }
}

class FakeText {
  constructor(text) { this.tag = "#text"; this.text = text; }
  get textContent() { return this.text; }
}

function fakeDocument() {
  const doc = { created: [], ids: {} };
  doc.createElement = (tag) => new FakeNode(tag, doc);
  doc.createTextNode = (text) => new FakeText(text);
  doc.getElementById = (id) => doc.ids[id];
  for (const id of ["session-select", "status", "workspace", "steps", "steps-title", "editor", "manual", "test-code", "video", "framework"]) {
    doc.ids[id] = new FakeNode(id === "session-select" || id === "framework" ? "select" : "div", doc);
  }
  doc.created.length = 0;
  return doc;
}

async function until(check) {
  for (let i = 0; i < 100; i += 1) {
    if (check()) return;
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  throw new Error("timed out waiting for the page");
}

function findButton(root, label) {
  let found = null;
  root.walk((node) => { if (!found && node.tag === "button" && node.textContent === label) found = node; });
  return found;
}

test("a hostile session is shown as text only and the page edits through the daemon", async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "qa-ui-dom-"));
  installSession(dir, (target) => {
    const steps = JSON.parse(fs.readFileSync(path.join(target, "steps.json"), "utf8"));
    steps.steps[2].name = HOSTILE;
    steps.steps[4].selectors[1] = [HOSTILE];
    fs.writeFileSync(path.join(target, "steps.json"), JSON.stringify(steps, null, 2) + "\n");
    const meta = JSON.parse(fs.readFileSync(path.join(target, "meta.json"), "utf8"));
    meta.title = HOSTILE;
    fs.writeFileSync(path.join(target, "meta.json"), JSON.stringify(meta, null, 2) + "\n");
  });
  const daemon = startUi(dir);
  try {
    const doc = fakeDocument();
    const replaced = [];
    const app = App.start({
      document: doc, location: { hash: daemon.hash, pathname: "/ui" }, history: { replaceState: (...args) => replaced.push(args) },
      core, URL: { createObjectURL: () => "blob:x", revokeObjectURL() {} }, Blob, subtle: crypto.webcrypto.subtle,
      randomBytes: (bytes) => crypto.webcrypto.getRandomValues(bytes), fetch: pageFetch(daemon.port), confirm: () => true,
    });
    await app.init();
    assert.deepEqual(replaced, [[null, "", "/ui"]], "the key leaves the address bar at once");
    const select = doc.ids["session-select"];
    await until(() => select.children.length === 2);
    select.value = SESSION;
    await select.dispatch("change", {});
    await until(() => doc.ids.steps.children.length === 6);
    assert.ok(doc.ids["test-code"].textContent.includes("page.goto"), "the generated test is shown");
    assert.ok(doc.ids["steps-title"].textContent.includes(HOSTILE), "the hostile title is text");

    const select2 = findButton(doc.ids.steps, "2. change '" + HOSTILE + "' (textbox)");
    assert.ok(select2, "the hostile step name appears verbatim as a button label");
    await select2.dispatch("click", {});
    const useAlt = findButton(doc.ids.editor, "Use this selector");
    assert.ok(useAlt, "alternatives are offered");

    doc.created.forEach((node) => {
      assert.ok(ALLOWED_TAGS.has(node.tag), `unexpected element <${node.tag}>`);
      Object.keys(node.attrs).forEach((name) => assert.ok(ALLOWED_ATTRS.has(name), `unexpected attribute ${name}`));
      assert.ok(!/^on|^(src|href|srcdoc|style)$/i.test(Object.keys(node.attrs).join(" ")), "no event, URL or style attribute");
    });
    assert.ok(!Object.values(doc.ids["test-code"].attrs).length);

    const down = findButton(doc.ids.steps.children[2], "Down");
    await down.dispatch("click", {});
    await until(() => doc.ids.steps.children[3].textContent.includes(HOSTILE));
    const onDisk = JSON.parse(fs.readFileSync(path.join(dir, ".qa", "sessions", SESSION, "steps.json"), "utf8"));
    assert.equal(onDisk.steps[3].name, HOSTILE, "the move was saved in steps.json");
    assert.match(doc.ids.status.textContent, /Saved/);

    const draft = findButton(doc.ids.manual, "Draft from recording");
    await draft.dispatch("click", {});
    await findButton(doc.ids.manual, "Save manual case").dispatch("click", {});
    await until(() => /Manual case saved|expected_result|must not be empty/.test(doc.ids.status.textContent));
    assert.match(doc.ids.status.textContent, /expected_result: must not be empty/, "the daemon's refusal is shown as text");
  } finally {
    stopDaemon(daemon);
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("h refuses attributes that could run or load something", () => {
  const doc = fakeDocument();
  const app = App.start({ document: doc, core });
  for (const name of ["onclick", "onerror", "href", "src", "srcdoc", "style", "formaction", "xlink:href"]) {
    assert.throws(() => app.h("div", { attrs: { [name]: "x" } }), /not allowed/, name);
  }
  assert.throws(() => { doc.createElement("div").innerHTML = "<b>"; }, /sink/);
});

test("the page without a key asks to be opened with qa-cli ui and makes no request", async () => {
  const doc = fakeDocument();
  const calls = [];
  const app = App.start({ document: doc, location: { hash: "", pathname: "/ui" }, history: { replaceState() {} }, core, fetch: async (...a) => calls.push(a) });
  await app.init();
  assert.match(doc.ids.status.textContent, /qa-cli ui/);
  assert.equal(calls.length, 0);
});
