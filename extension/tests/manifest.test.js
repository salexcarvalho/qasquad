"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");

const EXT = path.resolve(__dirname, "..");
const ROOT = path.resolve(EXT, "..");
const read = (...parts) => fs.readFileSync(path.join(EXT, ...parts), "utf8");
const manifest = JSON.parse(read("manifest.json"));
const pkg = JSON.parse(fs.readFileSync(path.join(ROOT, "package.json"), "utf8"));

// Chrome derives the extension id from the `key`; the daemon of Phase 2 pins this Origin.
const EXTENSION_ID = "mohfnagkifebchacloljnlbkllcocpdn";

function walk(dir) {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((e) => (e.isDirectory() ? walk(path.join(dir, e.name)) : [path.join(dir, e.name)]));
}

test("manifest is MV3 with the minimal permission set and no broad host access", () => {
  assert.equal(manifest.manifest_version, 3);
  assert.deepEqual([...manifest.permissions].sort(), ["activeTab", "offscreen", "scripting", "storage", "tabCapture"]);
  assert.equal(manifest.host_permissions, undefined, "host access is requested at runtime, per allowlisted domain");
  assert.deepEqual(manifest.optional_host_permissions, ["http://*/*", "https://*/*"]);
  assert.equal(manifest.content_scripts, undefined, "content scripts are registered only for allowlisted origins");
  assert.equal(manifest.content_security_policy, undefined, "the default MV3 policy stays in force");
  assert.ok(!JSON.stringify(manifest).includes("<all_urls>"));
  for (const forbidden of ["tabs", "cookies", "webRequest", "debugger", "history", "downloads"]) {
    assert.ok(!manifest.permissions.includes(forbidden), forbidden);
  }
});

test("the manifest version follows the package version and the key yields the pinned extension id", () => {
  assert.equal(manifest.version, pkg.version);
  const der = Buffer.from(manifest.key, "base64");
  const hex = crypto.createHash("sha256").update(der).digest("hex").slice(0, 32);
  const id = [...hex].map((c) => String.fromCharCode("a".charCodeAt(0) + parseInt(c, 16))).join("");
  assert.equal(id, EXTENSION_ID);
});

test("every file the manifest, popup, offscreen page and worker reference exists", () => {
  const referenced = new Set([manifest.background.service_worker, manifest.action.default_popup, manifest.options_ui.page, ...Object.values(manifest.icons)]);
  const worker = read("src", "background.js");
  for (const match of worker.matchAll(/"((?:src\/)[\w./-]+\.(?:js|html))"/g)) referenced.add(match[1]);
  for (const match of worker.matchAll(/"(lib\/[\w.-]+\.js)"/g)) referenced.add("src/" + match[1]);
  for (const page of ["popup.html", "offscreen.html", "options.html"]) {
    for (const match of read("src", page).matchAll(/(?:src|href)="([\w./-]+)"/g)) referenced.add("src/" + match[1]);
  }
  assert.ok(referenced.size > 15);
  for (const file of referenced) assert.ok(fs.existsSync(path.join(EXT, file)), `missing ${file}`);
});

test("locales define the same keys and cover every message the code asks for", () => {
  const en = JSON.parse(read("_locales", "en", "messages.json"));
  const pt = JSON.parse(read("_locales", "pt_BR", "messages.json"));
  assert.deepEqual(Object.keys(pt).sort(), Object.keys(en).sort());
  const used = new Set(["extName", "extDescription"]);
  for (const file of ["popup.js", "content.js", "options.js"]) {
    for (const m of read("src", file).matchAll(/(?:\bt|getMessage|showMessage|say)\(\s*"(\w+)"/g)) used.add(m[1]);
  }
  for (const page of ["popup.html", "options.html"]) {
    for (const m of read("src", page).matchAll(/data-i18n="(\w+)"/g)) used.add(m[1]);
  }
  for (const key of used) assert.ok(Object.hasOwn(en, key), `locale key ${key} is used but not defined`);
});

test("source rules: no console.log, eval, remote code, empty catch or placeholder markers", () => {
  const files = walk(path.join(EXT, "src")).filter((f) => f.endsWith(".js") || f.endsWith(".html"));
  for (const file of files) {
    const text = fs.readFileSync(file, "utf8");
    const rel = path.relative(EXT, file);
    assert.ok(!/console\.log\(/.test(text.replace(/CONSOLE_LEVELS|"log"/g, "")), `${rel}: console.log`);
    assert.ok(!/\beval\(|new Function\(|https?:\/\/[^\s"']*\.js\b/.test(text), `${rel}: dynamic or remote code`);
    assert.ok(!/catch\s*(\([^)]*\))?\s*\{\s*\}/.test(text), `${rel}: empty catch`);
    assert.ok(!/\b(TODO|FIXME|XXX)\b/.test(text), `${rel}: placeholder marker`);
    // The loopback address of the daemon bridge lives in one named constant (lib/bridge.js).
    const withoutConstant = text.replace(/const LOOPBACK_HOST = "127\.0\.0\.1";/, "");
    assert.ok(!/\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b/.test(withoutConstant.replace(/0\.7\.0/g, "")), `${rel}: hardcoded address`);
  }
});

test("extension code uses Object.hasOwn instead of hasOwnProperty", () => {
  for (const file of walk(path.join(EXT, "src")).filter((f) => f.endsWith(".js"))) {
    assert.ok(!/hasOwnProperty/.test(fs.readFileSync(file, "utf8")), path.relative(EXT, file));
  }
});

test("the daemon address is one constant in lib/bridge.js and needs no host permission", () => {
  const holders = walk(path.join(EXT, "src")).filter((f) => /const LOOPBACK_HOST = "127\.0\.0\.1";/.test(fs.readFileSync(f, "utf8")));
  assert.deepEqual(holders.map((f) => path.relative(EXT, f)), [path.join("src", "lib", "bridge.js")]);
  assert.equal(manifest.options_ui.page, "src/options.html");
  assert.ok(!JSON.stringify(manifest).includes("127.0.0.1"), "the daemon is reached through its CORS reply, not a host permission");
});
