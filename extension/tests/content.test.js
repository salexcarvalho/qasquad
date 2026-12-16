"use strict";

// Runs src/content.js in a vm against a tiny fake DOM: it checks the recording wiring (what is
// captured, what is masked, what is ignored) without a browser.

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const SRC = path.resolve(__dirname, "..", "src");
const plain = (value) => JSON.parse(JSON.stringify(value));

class FakeElement {
  constructor(tag, attrs, parent, text) {
    this.tag = tag.toUpperCase();
    this.attrs = attrs || {};
    this.parentElement = parent || null;
    this.children = [];
    this.text = text || "";
    this.nodeType = 1;
    this.labels = [];
    if (parent) parent.children.push(this);
  }
  get tagName() { return this.tag; }
  get id() { return this.attrs.id || ""; }
  get classList() { return (this.attrs.class || "").split(" ").filter(Boolean); }
  get type() { return this.attrs.type || ""; }
  get autocomplete() { return this.attrs.autocomplete || ""; }
  get innerText() { return this.text; }
  hasAttribute(name) { return Object.hasOwn(this.attrs, name); }
  getAttribute(name) { return this.hasAttribute(name) ? this.attrs[name] : null; }
  matches(selector) {
    return selector.split(",").some((part) => {
      const [, tag, attr, value] = /^([a-z]*)(?:\[([\w-]+)(?:=([\w-]+))?\])?$/.exec(part.trim()) || [];
      if (tag && tag.toUpperCase() !== this.tag) return false;
      if (!attr) return Boolean(tag);
      return this.hasAttribute(attr) && (value === undefined || this.attrs[attr] === value);
    });
  }
  closest(selector) {
    for (let node = this; node; node = node.parentElement) if (node.matches(selector)) return node;
    return null;
  }
}

function loadContent(options) {
  const opts = { record: true, ...(options || {}) };
  const sent = [];
  const docListeners = {};
  const runtimeListeners = [];
  const html = new FakeElement("html");
  const body = new FakeElement("body", {}, html);
  const document = {
    title: "Login",
    documentElement: Object.assign(html, { style: {}, append() {} }),
    addEventListener: (type, fn) => { (docListeners[type] = docListeners[type] || []).push(fn); },
    removeEventListener: (type, fn) => { docListeners[type] = (docListeners[type] || []).filter((f) => f !== fn); },
    querySelector: () => null,
    querySelectorAll: () => [],
    getElementById: () => null,
    createElement: () => ({ attachShadow: () => ({ append() {} }), style: {}, remove() {} }),
  };
  const context = vm.createContext({
    document, Node: { TEXT_NODE: 3, ELEMENT_NODE: 1 }, setTimeout, clearTimeout, Date, URL, Promise, console,
    location: { href: "https://example.com/login" },
    chrome: {
      i18n: { getMessage: (key) => key },
      runtime: {
        sendMessage: async (message) => {
          sent.push(plain(message));
          return message.type === "hello" ? { record: opts.record, allowlist: ["example.com"], options: opts.options || {} } : { ok: true };
        },
        onMessage: { addListener: (fn) => runtimeListeners.push(fn), removeListener: (fn) => runtimeListeners.splice(runtimeListeners.indexOf(fn), 1) },
      },
    },
  });
  context.window = context;
  context.top = context;
  context.frames = [];
  context.parent = context;
  context.addEventListener = () => {};
  context.removeEventListener = () => {};
  context.postMessage = () => {};
  context.getSelection = () => "";
  for (const file of ["lib/allowlist.js", "lib/mask.js", "lib/selectors.js", "lib/steps.js", "content.js"]) {
    vm.runInContext(fs.readFileSync(path.join(SRC, file), "utf8"), context, { filename: file });
  }
  const fire = (type, event) => (docListeners[type] || []).forEach((fn) => fn(event));
  return { body, sent, fire, runtimeListeners, docListeners, context };
}

const ready = () => new Promise((resolve) => setImmediate(resolve));
const trusted = (target, extra) => ({ isTrusted: true, target, composedPath: () => [target], ...extra });

test("a tab that is not being recorded captures nothing", async () => {
  const page = loadContent({ record: false });
  await ready();
  assert.deepEqual(page.sent.map((m) => m.type), ["hello"]);
  assert.deepEqual(Object.keys(page.docListeners), [], "no DOM listener is installed");
});

test("a recorded page reports its load, then clicks with role, name and ranked selectors", async () => {
  const page = loadContent();
  await ready();
  assert.deepEqual(page.sent.map((m) => m.type), ["hello", "page-load"]);
  const form = new FakeElement("form", {}, page.body);
  const button = new FakeElement("button", { type: "submit", "data-testid": "login-submit" }, form, "Sign in");
  page.fire("click", trusted(button));
  const step = page.sent.at(-1).envelope.step;
  assert.equal(page.sent.at(-1).type, "step");
  assert.equal(step.type, "click");
  assert.equal(step.role, "button");
  assert.equal(step.name, "Sign in");
  assert.equal(step.selectors[0][0], '[data-testid="login-submit"]');
  assert.equal(step.video_offset_ms, null);
});

test("untrusted (script generated) clicks are ignored", async () => {
  const page = loadContent();
  await ready();
  const button = new FakeElement("button", {}, page.body, "Go");
  page.fire("click", { isTrusted: false, target: button, composedPath: () => [button] });
  assert.equal(page.sent.filter((m) => m.type === "step").length, 0);
});

test("typed values: passwords are masked, ordinary fields keep the value, nothing else leaks", async () => {
  const page = loadContent();
  await ready();
  const email = Object.assign(new FakeElement("input", { type: "email", name: "email" }, page.body), { value: "ada@example.com" });
  const password = Object.assign(new FakeElement("input", { type: "password", name: "pw", autocomplete: "current-password" }, page.body), { value: "hunter2" });
  email.labels = [new FakeElement("label", {}, null, "Email")];
  password.labels = [new FakeElement("label", {}, null, "Password")];
  page.fire("change", trusted(email));
  page.fire("change", trusted(password));
  const steps = page.sent.filter((m) => m.type === "step").map((m) => m.envelope.step);
  assert.deepEqual(steps.map((s) => [s.type, s.name, s.value]), [["change", "Email", "ada@example.com"], ["change", "Password", "<masked>"]]);
  assert.equal(steps[1].masked, true);
  assert.ok(!JSON.stringify(page.sent).includes("hunter2"), "the typed password never reaches the worker");
});

test("checkboxes record their state, file inputs never record a value", async () => {
  const page = loadContent();
  await ready();
  const check = Object.assign(new FakeElement("input", { type: "checkbox" }, page.body), { checked: true });
  const file = Object.assign(new FakeElement("input", { type: "file" }, page.body), { value: "C:\\fakepath\\secret.pdf" });
  page.fire("change", trusted(check));
  page.fire("change", trusted(file));
  const steps = page.sent.filter((m) => m.type === "step").map((m) => m.envelope.step);
  assert.equal(steps[0].value, "true");
  assert.equal(steps[1].value, "<masked>");
  assert.ok(!JSON.stringify(page.sent).includes("secret.pdf"));
});

test("only Enter, Tab and Escape key presses are recorded, and never in a textarea", async () => {
  const page = loadContent();
  await ready();
  const input = new FakeElement("input", { type: "text" }, page.body);
  const area = new FakeElement("textarea", {}, page.body);
  page.fire("keydown", trusted(input, { key: "a" }));
  page.fire("keydown", trusted(area, { key: "Enter" }));
  page.fire("keydown", trusted(input, { key: "Enter" }));
  const steps = page.sent.filter((m) => m.type === "step").map((m) => m.envelope.step);
  assert.deepEqual(steps.map((s) => [s.type, s.key]), [["keyDown", "Enter"]]);
});

test("a submit that follows a recorded click is not recorded twice", async () => {
  const page = loadContent();
  await ready();
  const form = new FakeElement("form", { name: "login" }, page.body);
  const button = new FakeElement("button", {}, form, "Go");
  page.fire("click", trusted(button));
  page.fire("submit", trusted(form));
  assert.equal(page.sent.filter((m) => m.type === "step").length, 1);
});

test("the stop message removes every listener", async () => {
  const page = loadContent();
  await ready();
  page.runtimeListeners[0]({ type: "stop" }, {}, () => {});
  for (const type of ["click", "change", "keydown", "submit"]) {
    assert.equal((page.docListeners[type] || []).length, 0, type);
  }
});
