"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const selectors = require("../src/lib/selectors.js");

const PATH = [
  { tag: "html", id: "", classes: [], nth: 1, siblings: 1 },
  { tag: "body", id: "", classes: [], nth: 1, siblings: 1 },
  { tag: "form", id: "", classes: ["login-form"], nth: 1, siblings: 1 },
  { tag: "button", id: "", classes: ["btn", "css-1x2y3z4"], nth: 2, siblings: 2 },
];

function button(extra) {
  return { tag: "button", id: "", classes: ["btn", "css-1x2y3z4"], attrs: { type: "submit" }, text: "  Sign   in ", path: PATH, ...extra };
}

test("ranking order is test id, aria, css, text, xpath", () => {
  const ranked = selectors.rankSelectors(button({ attrs: { type: "submit", "data-testid": "login-submit" } }), {
    isUnique: (css) => css === 'button[type="submit"]',
  });
  const flat = ranked.selectors.map((s) => s[0]);
  assert.equal(flat[0], '[data-testid="login-submit"]');
  assert.equal(flat[1], 'aria/Sign in[role="button"]');
  assert.equal(flat[2], 'button[type="submit"]');
  assert.equal(flat[3], "text/Sign in");
  assert.equal(flat[4], "xpath//html/body/form/button[2]");
  assert.equal(ranked.role, "button");
  assert.equal(ranked.name, "Sign in");
  assert.equal(ranked.primary, flat[0]);
  assert.ok(ranked.selectors.every((s) => Array.isArray(s) && s.length === 1), "DevTools Recorder format");
});

test("without a test id the accessible name leads", () => {
  const flat = selectors.rankSelectors(button()).selectors.map((s) => s[0]);
  assert.equal(flat[0], 'aria/Sign in[role="button"]');
});

test("generated class names and ids are not used as selectors", () => {
  const desc = button({ id: "react-select-4829-input", classes: ["css-1x2y3z4", "sc-bdVaJa", "jsx-123456"] });
  const flat = selectors.rankSelectors(desc, { isUnique: () => false }).selectors.map((s) => s[0]).join("|");
  assert.ok(!flat.includes("css-1x2y3z4") && !flat.includes("sc-bdVaJa") && !flat.includes("react-select-4829"), flat);
});

test("stable ids win over other css candidates", () => {
  const desc = button({ id: "login-button" });
  const flat = selectors.rankSelectors(desc, { isUnique: () => true }).selectors.map((s) => s[0]);
  assert.ok(flat.includes("#login-button"));
});

test("falls back to a structural path when nothing is unique", () => {
  const flat = selectors.rankSelectors(button({ attrs: {} }), { isUnique: () => false }).selectors.map((s) => s[0]);
  assert.ok(flat.some((s) => s.includes(" > ") && s.includes(":nth-of-type(2)")), flat.join("|"));
});

test("accessible role and name follow the accessible name order", () => {
  assert.equal(selectors.computeRole({ tag: "a", attrs: { href: "/x" } }), "link");
  assert.equal(selectors.computeRole({ tag: "a", attrs: {} }), "");
  assert.equal(selectors.computeRole({ tag: "input", attrs: { type: "checkbox" } }), "checkbox");
  assert.equal(selectors.computeRole({ tag: "input", attrs: { type: "password" } }), "textbox");
  assert.equal(selectors.computeRole({ tag: "select", attrs: {} }), "combobox");
  assert.equal(selectors.computeRole({ tag: "div", attrs: { role: "tab menuitem" } }), "tab");
  assert.equal(selectors.computeRole({ tag: "h2", attrs: {} }), "heading");
  const input = { tag: "input", attrs: { type: "email", placeholder: "you@example.com" }, labelText: "Email" };
  assert.equal(selectors.accessibleName(input), "Email");
  assert.equal(selectors.accessibleName({ tag: "input", attrs: { placeholder: "Search" } }), "Search");
  assert.equal(selectors.accessibleName({ tag: "button", attrs: { "aria-label": "Close" }, text: "x" }), "Close");
  assert.equal(selectors.accessibleName({ tag: "img", attrs: { alt: "Logo" } }), "Logo");
  assert.equal(selectors.accessibleName({ tag: "input", attrs: { type: "submit", value: "Go" } }), "Go");
});

test("long text is not used as a text selector", () => {
  const flat = selectors.rankSelectors(button({ text: "x".repeat(80) })).selectors.map((s) => s[0]);
  assert.ok(!flat.some((s) => s.startsWith("text/")));
});

test("quotes in attribute values are escaped", () => {
  const flat = selectors.rankSelectors({ tag: "input", attrs: { "data-testid": 'a"b' }, path: [] }).selectors.map((s) => s[0]);
  assert.equal(flat[0], '[data-testid="a\\"b"]');
});

test("isStableToken and cssEscape", () => {
  for (const bad of ["css-abc", "sc-bdVaJa", "ember123", "ab12345cd", "deadbeefcafe", ""]) assert.equal(selectors.isStableToken(bad), false, bad);
  for (const good of ["login-form", "btn-primary", "scroll-area", "nav"]) assert.equal(selectors.isStableToken(good), true, good);
  assert.equal(selectors.cssEscape("a:b"), "a\\:b");
  assert.equal(selectors.cssEscape("1a"), "\\31 a");
});
