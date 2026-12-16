"""Deterministic test generators for recorded sessions (`qa-squad/session/1`).

Only the Python standard library is used. A session is turned into a neutral list of actions once
(`build_plan`), then rendered by one small emitter per framework: Playwright, Gherkin, Cypress,
Selenium (Python) and Robot Framework. Nothing here calls a model: the same session always gives
the same file.

Rules shared by every emitter (see `qa-from-recording` and `docs/recorder.md`):

- Locators prefer `data-testid`, then ARIA role and name, then the recorded CSS or XPath selector.
- A masked value is never written. It is read from an environment variable named after the field
  (`QA_PASSWORD` for a field named "Password").
- A `value_template` such as `{{faker.internet.email}}` becomes the framework's Faker call.
  Faker is a dependency of the TARGET PROJECT and is listed in the generated file header.
- Only assertions with `confirmed: true` become code. The others are emitted as comments.
- Later `navigate` steps that follow an action are consequences, so they become URL assertions.
"""
from __future__ import annotations

import json
import re

PLAYWRIGHT = "playwright"
FRAMEWORKS = (PLAYWRIGHT, "gherkin", "cypress", "selenium", "robot")
MASKED = "<masked>"
OP_EXPECT_URL = "expect_url"
NO_LOCATOR = "a step has no usable locator"
ENV_PREFIX = "QA_"
MAX_VIEWPORT = 100000
VIEWPORT_ERROR = "setViewport width/height must be positive integers"

TESTID_RE = re.compile(r"""^\[data-testid=(?:"([^"]*)"|'([^']*)'|([^\]"']+))\]$""")
FAKER_RE = re.compile(r"^\{\{faker\.([A-Za-z]+)\.([A-Za-z]+)\}\}$")
SLUG_RE = re.compile(r"[^A-Za-z0-9]+")
SESSION_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
ROBOT_BREAKS_RE = re.compile(r"\r\n|[\n\r\x0b\x0c\x1c-\x1e\x85\u2028\u2029]")

QUIET_OPS = frozenset({"note", "assert", OP_EXPECT_URL, "viewport"})
INTERACTIVE = frozenset({"click", "doubleClick", "change", "keyDown", "hover"})
PRESS_KEYS = ("Enter", "Tab", "Escape")
CHECK_ROLES = ("checkbox", "radio", "switch")
SELECT_ROLES = ("combobox", "listbox")

FILE_NAMES = {
    PLAYWRIGHT: "{id}.spec.js", "gherkin": "{id}.feature", "cypress": "{id}.cy.js",
    "selenium": "test_{ident}.py", "robot": "{id}.robot",
}

# faker-js path -> (Python Faker method, FakerLibrary keyword). Anything else is not generated.
FAKER_MAP = {
    ("internet", "email"): ("email", "Email"),
    ("internet", "userName"): ("user_name", "User Name"),
    ("internet", "url"): ("url", "Url"),
    ("person", "firstName"): ("first_name", "First Name"),
    ("person", "lastName"): ("last_name", "Last Name"),
    ("person", "fullName"): ("name", "Name"),
    ("phone", "number"): ("phone_number", "Phone Number"),
    ("location", "city"): ("city", "City"),
    ("lorem", "word"): ("word", "Word"),
    ("lorem", "sentence"): ("sentence", "Sentence"),
    ("string", "uuid"): ("uuid4", "Uuid4"),
}


class CodegenError(Exception):
    """A user-facing failure: the message is printed as is."""


# ------------------------------------------------------------------------------ plan
def slug(text: str, fallback: str = "value") -> str:
    return SLUG_RE.sub("_", str(text or "")).strip("_") or fallback


def env_name(field: str) -> str:
    return ENV_PREFIX + slug(field).upper()


def _text_or_none(value):
    """Session data is untrusted: anything emitted into code is a string first."""
    return None if value is None else str(value)


def _positive_int(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value < MAX_VIEWPORT:
        raise CodegenError(VIEWPORT_ERROR)
    return value


def _url_of(step: dict) -> str:
    url = step.get("url")
    if not isinstance(url, str):
        raise CodegenError("a navigate step needs a string url")
    return url


def _pinned(step: dict) -> list:
    """The first selector alternative, alone, when the editor pinned it and it can be generated; else []."""
    alternatives = step.get("selectors") or []
    if step.get("selector_pinned") is not True or not alternatives:
        return []
    first = alternatives[0]
    usable = isinstance(first, list) and len(first) == 1 and isinstance(first[0], str)
    return [first] if usable and not first[0].startswith(("text/", "pierce/")) else []


def locator_of(step: dict) -> dict:
    """The locator alternatives of a step, as plain data."""
    loc = {"role": _text_or_none(step.get("role")), "name": _text_or_none(step.get("name")),
           "testid": None, "css": None, "xpath": None}
    pinned = _pinned(step)
    if pinned and not pinned[0][0].startswith("aria/"):
        loc["role"] = loc["name"] = None  # a pinned CSS, test id or XPath wins over role and name
    for alternative in pinned or step.get("selectors") or []:
        first = alternative[0] if isinstance(alternative, list) and len(alternative) == 1 else None
        if not isinstance(first, str) or first.startswith(("aria/", "text/", "pierce/")):
            continue
        match = TESTID_RE.match(first)
        if match:
            loc["testid"] = loc["testid"] or next(g for g in match.groups() if g is not None)
        elif first.startswith("xpath/"):
            loc["xpath"] = loc["xpath"] or first[len("xpath/"):]
        else:
            loc["css"] = loc["css"] or first
    return loc


def value_of(step: dict, faker_used: set) -> dict:
    """How a typed value is produced: literal, environment variable or Faker call."""
    value = step.get("value")
    if step.get("masked") is True or value == MASKED:
        return {"kind": "env", "var": env_name(step.get("name") or "value")}
    template = FAKER_RE.match(str(step.get("value_template") or ""))
    if template and tuple(template.groups()) in FAKER_MAP:
        faker_used.add(tuple(template.groups()))
        return {"kind": "faker", "path": tuple(template.groups()), "text": template.group(0)}
    return {"kind": "literal", "text": "" if value is None else str(value)}


def _element_action(step: dict, faker_used: set) -> list:
    kind, loc = step["type"], locator_of(step)
    role = step.get("role")
    if kind == "click":
        return [{"op": "click", "loc": loc}]
    if kind == "doubleClick":
        return [{"op": "dblclick", "loc": loc}]
    if kind == "hover":
        return [{"op": "hover", "loc": loc}]
    if kind == "waitForElement":
        return [{"op": "visible", "loc": loc}]
    if kind == "keyDown":
        key = step.get("key")
        return [{"op": "press", "loc": loc, "key": key}] if key in PRESS_KEYS else []
    if kind == "change":
        value = value_of(step, faker_used)
        if role in CHECK_ROLES:
            on = str(step.get("value", "true")).lower() not in ("false", "off", "0")
            return [{"op": "check" if on else "uncheck", "loc": loc}]
        return [{"op": "select" if role in SELECT_ROLES else "fill", "loc": loc, "value": value,
                 "field": step.get("name") or "value"}]
    return []


def _assertion_actions(step: dict, previous: list) -> list:
    out = []
    already = {a.get("url") for a in previous if a["op"] == OP_EXPECT_URL}
    for assertion in step.get("assertions") or []:
        kind, expected = assertion.get("type"), assertion.get("expected")
        if assertion.get("confirmed") is not True:
            out.append({"op": "note", "text": f"unconfirmed {assertion.get('source')} assertion "
                        f"({kind}: {expected}); accept it with 'qa-cli session confirm' to generate it"})
        elif kind == "url" and expected in already:
            continue
        elif kind in ("url", "title", "text", "element_visible"):
            out.append({"op": "assert", "kind": kind, "expected": str(expected),
                        "selector": _text_or_none(assertion.get("selector"))})
        else:
            out.append({"op": "note", "text": f"assertion {kind} is not generated for this framework"})
    return out


def _step_actions(step: dict, plan: list, faker_used: set) -> list:
    kind = step.get("type")
    if kind == "setViewport":
        return [{"op": "viewport", "width": _positive_int(step.get("width")),
                 "height": _positive_int(step.get("height"))}]
    if kind == "navigate":
        last = next((a for a in reversed(plan) if a["op"] not in QUIET_OPS), None)
        consequence = last is not None and last["op"] != "goto"
        return [{"op": OP_EXPECT_URL if consequence else "goto", "url": _url_of(step)}]
    if kind == "customStep":
        name = step.get("name")
        return [] if name == "submit" else [{"op": "note", "text": f"custom step '{name}' is not generated"}]
    if kind in INTERACTIVE or kind == "waitForElement":
        return _element_action(step, faker_used)
    return []


def build_plan(session: dict) -> dict:
    """Neutral description of the test: title, base URL, actions, env variables, Faker calls."""
    plan: list = []
    faker_used: set = set()
    for step in session["steps"]:
        plan += _step_actions(step, plan, faker_used)
        plan += _assertion_actions(step, plan)
    viewport = next((a for a in plan if a["op"] == "viewport"), None)
    if viewport and any(a["op"] == "goto" for a in plan):
        plan.remove(viewport)
        plan.insert(next(i for i, a in enumerate(plan) if a["op"] == "goto") + 1, viewport)
    if not any(a["op"] == "goto" for a in plan):
        raise CodegenError("the session has no navigate step to start from")
    env = sorted({a["value"]["var"] for a in plan if a.get("value", {}).get("kind") == "env"})
    meta = session["meta"]
    if SESSION_ID_RE.fullmatch(str(meta["id"])) is None:
        raise CodegenError("the session id has characters that are not allowed in a generated file")
    return {"id": meta["id"], "title": str(meta["title"]), "actions": plan, "env": env,
            "faker": sorted(faker_used), "base_url": next(a["url"] for a in plan if a["op"] == "goto")}


# ------------------------------------------------------------------------------ string helpers
def js(text) -> str:
    return json.dumps(str(text))


def printable(text) -> str:
    """Replace control and invisible characters (bidi marks, line separators) by a space."""
    return "".join(c if c.isprintable() else " " for c in str(text))


def one_line(text) -> str:
    return " ".join(printable(text).split())


def xpath_literal(text: str) -> str:
    if "'" not in text:
        return f"'{text}'"
    if '"' not in text:
        return f'"{text}"'
    parts = text.split("'")
    return "concat(" + ", \"'\", ".join(f"'{p}'" for p in parts) + ")"


def label_xpath(name: str) -> str:
    lit = xpath_literal(name)
    return f"//*[@aria-label={lit} or @placeholder={lit} or normalize-space(.)={lit}]"


def header_lines(plan: dict, comment: str, faker_note: str) -> list:
    lines = [f"{comment} Generated by 'qa-cli session gen' from session {plan['id']}.",
             f"{comment} Review the locators and assertions before committing this file."]
    if plan["env"]:
        lines.append(f"{comment} Set these variables before running (masked values are never recorded): "
                     + ", ".join(plan["env"]))
    if plan["faker"]:
        lines.append(f"{comment} {faker_note}")
    return lines


# ------------------------------------------------------------------------------ Playwright
def pw_locator(loc: dict) -> str:
    if loc["testid"]:
        return f"page.getByTestId({js(loc['testid'])})"
    if loc["role"] and loc["name"]:
        return f"page.getByRole({js(loc['role'])}, {{ name: {js(loc['name'])} }})"
    if loc["css"]:
        return f"page.locator({js(loc['css'])})"
    if loc["xpath"]:
        return f"page.locator({js('xpath=' + loc['xpath'])})"
    if loc["name"]:
        return f"page.getByText({js(loc['name'])})"
    raise CodegenError(NO_LOCATOR)


def js_value(value: dict) -> str:
    if value["kind"] == "env":
        return f"requireEnv({js(value['var'])})"
    if value["kind"] == "faker":
        return "faker." + ".".join(value["path"]) + "()"
    return js(value["text"])


def pw_assert(action: dict) -> str:
    kind, expected = action["kind"], action["expected"]
    if kind == "url":
        return f"await expect(page).toHaveURL({js(expected)});"
    if kind == "title":
        return f"await expect(page).toHaveTitle({js(expected)});"
    if kind == "text":
        return f"await expect(page.getByText({js(expected)})).toBeVisible();"
    return f"await expect(page.locator({js(action['selector'] or 'body')})).toBeVisible();"


PW_LINES = {
    "viewport": lambda a: f"await page.setViewportSize({{ width: {a['width']}, height: {a['height']} }});",
    "goto": lambda a: f"await page.goto({js(a['url'])});",
    OP_EXPECT_URL: lambda a: f"await expect(page).toHaveURL({js(a['url'])});",
    "click": lambda a: f"await {pw_locator(a['loc'])}.click();",
    "dblclick": lambda a: f"await {pw_locator(a['loc'])}.dblclick();",
    "hover": lambda a: f"await {pw_locator(a['loc'])}.hover();",
    "visible": lambda a: f"await expect({pw_locator(a['loc'])}).toBeVisible();",
    "press": lambda a: f"await {pw_locator(a['loc'])}.press({js(a['key'])});",
    "check": lambda a: f"await {pw_locator(a['loc'])}.check();",
    "uncheck": lambda a: f"await {pw_locator(a['loc'])}.uncheck();",
    "fill": lambda a: f"await {pw_locator(a['loc'])}.fill({js_value(a['value'])});",
    "select": lambda a: f"await {pw_locator(a['loc'])}.selectOption({js_value(a['value'])});",
    "assert": pw_assert,
    "note": lambda a: f"// {one_line(a['text'])}",
}


def emit_playwright(plan: dict) -> str:
    out = header_lines(plan, "//", "Needs @faker-js/faker in the project: npm i -D @faker-js/faker")
    out += ["const { test, expect } = require('@playwright/test');"]
    if plan["faker"]:
        out += ["const { faker } = require('@faker-js/faker');"]
    if plan["env"]:
        out += ["", "function requireEnv(name) {", "  const value = process.env[name];",
                "  if (!value) throw new Error('Set ' + name + ' before running this test');",
                "  return value;", "}"]
    out += ["", f"test({js(plan['title'])}, async ({{ page }}) => {{"]
    out += ["  " + PW_LINES[a["op"]](a) for a in plan["actions"]]
    return "\n".join(out + ["});", ""])


# ------------------------------------------------------------------------------ Cypress
def cy_get(loc: dict) -> str:
    if loc["testid"]:
        return f"cy.get({js('[data-testid=' + json.dumps(loc['testid']) + ']')})"
    if loc["css"]:
        return f"cy.get({js(loc['css'])})"
    if loc["xpath"]:
        raise CodegenError("Cypress needs a CSS selector or a test id: a step only has XPath")
    if loc["name"]:
        return f"cy.contains({js(loc['name'])})"
    raise CodegenError(NO_LOCATOR)


def cy_value(value: dict) -> str:
    if value["kind"] == "env":
        return f"Cypress.env({js(value['var'])})"
    if value["kind"] == "faker":
        return "faker." + ".".join(value["path"]) + "()"
    return js(value["text"].replace("{", "{{}"))


def cy_assert(action: dict) -> str:
    kind, expected = action["kind"], action["expected"]
    if kind == "url":
        return f"cy.url().should('eq', {js(expected)});"
    if kind == "title":
        return f"cy.title().should('eq', {js(expected)});"
    if kind == "text":
        return f"cy.contains({js(expected)}).should('be.visible');"
    return f"cy.get({js(action['selector'] or 'body')}).should('be.visible');"


def cy_press(action: dict) -> str:
    keys = {"Enter": "{enter}", "Escape": "{esc}"}
    if action["key"] not in keys:
        return f"// press {action['key']}: Cypress cannot type it without a plugin"
    return f"{cy_get(action['loc'])}.type({js(keys[action['key']])});"


CY_LINES = {
    "viewport": lambda a: f"cy.viewport({a['width']}, {a['height']});",
    "goto": lambda a: f"cy.visit({js(a['url'])});",
    OP_EXPECT_URL: lambda a: f"cy.url().should('eq', {js(a['url'])});",
    "click": lambda a: f"{cy_get(a['loc'])}.click();",
    "dblclick": lambda a: f"{cy_get(a['loc'])}.dblclick();",
    "hover": lambda a: "// hover is not available in Cypress without a plugin: " + one_line(a["loc"]["name"] or ""),
    "visible": lambda a: f"{cy_get(a['loc'])}.should('be.visible');",
    "press": cy_press,
    "check": lambda a: f"{cy_get(a['loc'])}.check();",
    "uncheck": lambda a: f"{cy_get(a['loc'])}.uncheck();",
    "fill": lambda a: f"{cy_get(a['loc'])}.clear().type({cy_value(a['value'])});",
    "select": lambda a: f"{cy_get(a['loc'])}.select({cy_value(a['value'])});",
    "assert": cy_assert,
    "note": lambda a: f"// {one_line(a['text'])}",
}


def emit_cypress(plan: dict) -> str:
    out = header_lines(plan, "//", "Needs @faker-js/faker in the project: npm i -D @faker-js/faker")
    if plan["env"]:
        out += ["// Cypress reads environment variables prefixed with CYPRESS_ (for example CYPRESS_QA_PASSWORD)."]
    if plan["faker"]:
        out += ["const { faker } = require('@faker-js/faker');"]
    out += ["", f"describe({js(plan['title'])}, () => {{", f"  it({js(plan['title'])}, () => {{"]
    out += ["    " + CY_LINES[a["op"]](a) for a in plan["actions"]]
    return "\n".join(out + ["  });", "});", ""])


# ------------------------------------------------------------------------------ Selenium
def py_by(loc: dict) -> str:
    if loc["testid"]:
        return f"By.CSS_SELECTOR, {('[data-testid=' + json.dumps(loc['testid']) + ']')!r}"
    if loc["css"]:
        return f"By.CSS_SELECTOR, {loc['css']!r}"
    if loc["xpath"]:
        return f"By.XPATH, {loc['xpath']!r}"
    if loc["name"]:
        return f"By.XPATH, {label_xpath(loc['name'])!r}"
    raise CodegenError(NO_LOCATOR)


def py_value(value: dict) -> str:
    if value["kind"] == "env":
        return f"require_env({value['var']!r})"
    if value["kind"] == "faker":
        return f"self.fake.{FAKER_MAP[value['path']][0]}()"
    return repr(value["text"])


def py_assert(action: dict) -> str:
    kind, expected = action["kind"], action["expected"]
    if kind == "url":
        return f"self.assertEqual(self.driver.current_url, {expected!r})"
    if kind == "title":
        return f"self.assertEqual(self.driver.title, {expected!r})"
    if kind == "text":
        return f"self.assertIn({expected!r}, self.driver.find_element(By.TAG_NAME, 'body').text)"
    return f"self.find(By.CSS_SELECTOR, {(action['selector'] or 'body')!r})"


def py_press(action: dict) -> str:
    return f"self.find({py_by(action['loc'])}).send_keys(Keys.{action['key'].upper()})"


PY_LINES = {
    "viewport": lambda a: f"self.driver.set_window_size({a['width']}, {a['height']})",
    "goto": lambda a: f"self.driver.get({a['url']!r})",
    OP_EXPECT_URL: lambda a: f"self.wait.until(EC.url_to_be({a['url']!r}))",
    "click": lambda a: f"self.clickable({py_by(a['loc'])}).click()",
    "dblclick": lambda a: f"ActionChains(self.driver).double_click(self.clickable({py_by(a['loc'])})).perform()",
    "hover": lambda a: f"ActionChains(self.driver).move_to_element(self.find({py_by(a['loc'])})).perform()",
    "visible": lambda a: f"self.find({py_by(a['loc'])})",
    "press": py_press,
    "check": lambda a: f"self.set_checked({py_by(a['loc'])}, True)",
    "uncheck": lambda a: f"self.set_checked({py_by(a['loc'])}, False)",
    "fill": lambda a: f"self.fill({py_by(a['loc'])}, {py_value(a['value'])})",
    "select": lambda a: f"Select(self.find({py_by(a['loc'])})).select_by_value({py_value(a['value'])})",
    "assert": py_assert,
    "note": lambda a: f"# {one_line(a['text'])}",
}

SELENIUM_PREAMBLE = '''import os
import unittest

from selenium import webdriver
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import Select, WebDriverWait
'''

SELENIUM_HELPERS = '''
TIMEOUT_SECONDS = 10


def require_env(name):
    value = os.environ.get(name)
    if not value:
        raise RuntimeError("Set " + name + " before running this test")
    return value


class RecordedFlow(unittest.TestCase):
    def setUp(self):
        self.driver = webdriver.Chrome()
        self.wait = WebDriverWait(self.driver, TIMEOUT_SECONDS)
{fake_setup}
    def tearDown(self):
        self.driver.quit()

    def find(self, by, value):
        return self.wait.until(EC.visibility_of_element_located((by, value)))

    def clickable(self, by, value):
        return self.wait.until(EC.element_to_be_clickable((by, value)))

    def fill(self, by, value, text):
        field = self.find(by, value)
        field.clear()
        field.send_keys(text)

    def set_checked(self, by, value, wanted):
        box = self.find(by, value)
        if box.is_selected() != wanted:
            box.click()

    def test_recorded_flow(self):
'''


def emit_selenium(plan: dict) -> str:
    out = header_lines(plan, "#", "Needs Faker in the project: pip install faker")
    preamble = SELENIUM_PREAMBLE + ("from faker import Faker\n" if plan["faker"] else "")
    fake_setup = "        self.fake = Faker()\n" if plan["faker"] else ""
    body = [f"        {PY_LINES[a['op']](a)}" for a in plan["actions"]]
    code = "\n".join(out) + "\n" + preamble + SELENIUM_HELPERS.replace("{fake_setup}", fake_setup)
    code += "\n".join(body) + "\n\n\nif __name__ == \"__main__\":\n    unittest.main()\n"
    return code


# ------------------------------------------------------------------------------ Robot Framework
def rb_arg(text) -> str:
    """Escape a value for a Robot Framework argument cell."""
    value = ROBOT_BREAKS_RE.sub(lambda _m: "\\n", str(text).replace("\\", "\\\\"))
    value = re.sub(r"([$@&%])\{", r"\\\1{", printable(value))
    value = re.sub(r" {2,}", " ", value)
    return "\\" + value if value.startswith("#") else value


def rb_test_name(title) -> str:
    """A test name must not start a section (`*`), a comment (`#`) or a pipe-separated row."""
    name = rb_arg(one_line(title)) or "Recorded flow"
    return "\\" + name if name[0] in "*|" else name


def rb_locator(loc: dict) -> str:
    if loc["testid"]:
        return rb_arg("css:[data-testid=" + json.dumps(loc["testid"]) + "]")
    if loc["css"]:
        return rb_arg("css:" + loc["css"])
    if loc["xpath"]:
        return rb_arg("xpath:" + loc["xpath"])
    if loc["name"]:
        return rb_arg("xpath:" + label_xpath(loc["name"]))
    raise CodegenError(NO_LOCATOR)


def rb_value(value: dict) -> str:
    if value["kind"] == "env":
        return "%{" + value["var"] + "}"
    if value["kind"] == "faker":
        return "${" + FAKER_MAP[value["path"]][0] + "}"
    return rb_arg(value["text"])


def rb_fill(action: dict) -> list:
    value = action["value"]
    lines = []
    if value["kind"] == "faker":
        lines.append(f"    ${{{FAKER_MAP[value['path']][0]}}}=    FakerLibrary.{FAKER_MAP[value['path']][1]}")
    keyword = "Input Password" if value["kind"] == "env" else "Input Text"
    return lines + [f"    {keyword}    {rb_locator(action['loc'])}    {rb_value(value)}"]


def rb_assert(action: dict) -> str:
    kind, expected = action["kind"], rb_arg(action["expected"])
    if kind == "url":
        return f"    Location Should Be    {expected}"
    if kind == "title":
        return f"    Title Should Be    {expected}"
    if kind == "text":
        return f"    Page Should Contain    {expected}"
    return f"    Element Should Be Visible    css:{rb_arg(action['selector'] or 'body')}"


def rb_lines(action: dict, state: dict) -> list:
    op = action["op"]
    if op == "goto":
        keyword = "Go To" if state["opened"] else "Open Browser"
        state["opened"] = True
        return [f"    {keyword}    {rb_arg(action['url'])}" + ("" if keyword == "Go To" else "    chrome")]
    simple = {
        "viewport": lambda a: f"    Set Window Size    {a['width']}    {a['height']}",
        OP_EXPECT_URL: lambda a: f"    Location Should Be    {rb_arg(a['url'])}",
        "click": lambda a: f"    Click Element    {rb_locator(a['loc'])}",
        "dblclick": lambda a: f"    Double Click Element    {rb_locator(a['loc'])}",
        "hover": lambda a: f"    Mouse Over    {rb_locator(a['loc'])}",
        "visible": lambda a: f"    Element Should Be Visible    {rb_locator(a['loc'])}",
        "press": lambda a: f"    Press Keys    {rb_locator(a['loc'])}    {a['key'].upper()}",
        "check": lambda a: f"    Select Checkbox    {rb_locator(a['loc'])}",
        "uncheck": lambda a: f"    Unselect Checkbox    {rb_locator(a['loc'])}",
        "select": lambda a: f"    Select From List By Value    {rb_locator(a['loc'])}    {rb_value(a['value'])}",
        "assert": rb_assert,
        "note": lambda a: f"    # {one_line(a['text'])}",
    }
    if op == "fill":
        return rb_fill(action)
    return [simple[op](action)]


def emit_robot(plan: dict) -> str:
    out = header_lines(plan, "#", "Needs robotframework-fakerlibrary in the project: pip install robotframework-fakerlibrary")
    out += ["*** Settings ***", "Library    SeleniumLibrary"]
    if plan["faker"]:
        out += ["Library    FakerLibrary"]
    out += ["", "*** Test Cases ***", rb_test_name(plan["title"])]
    state = {"opened": False}
    for action in plan["actions"]:
        out += rb_lines(action, state)
    return "\n".join(out + ["    [Teardown]    Close Browser", ""])


# ------------------------------------------------------------------------------ Gherkin
def gh_text(text) -> str:
    return one_line(str(text).replace('"', "'"))


def gh_cell(text) -> str:
    return one_line(text).replace("\\", "\\\\").replace("|", "\\|")


def gh_target(loc: dict) -> str:
    name = gh_text(loc["name"] or loc["css"] or loc["testid"] or "element")
    return f'the "{name}" {gh_text(loc["role"] or "element")}'


def gh_assert(action: dict) -> str:
    kind, expected = action["kind"], gh_text(action["expected"])
    if kind == "url":
        return f'Then the URL should be "{expected}"'
    if kind == "title":
        return f'Then the page title should be "{expected}"'
    if kind == "text":
        return f'Then I should see "{expected}"'
    return f'Then the element "{gh_text(action["selector"] or "body")}" should be visible'


def gh_cells(plan: dict) -> tuple:
    """Parameter names and example cells for every typed value (names are made unique)."""
    names, cells = [], []
    for action in plan["actions"]:
        if action["op"] not in ("fill", "select"):
            continue
        base = slug(action["field"]).lower()
        name = base if base not in names else f"{base}_{len(names) + 1}"
        value = action["value"]
        cell = {"env": "${" + value.get("var", "") + "}", "faker": value.get("text", "")}.get(
            value["kind"], value.get("text", ""))
        names.append(name)
        cells.append(gh_cell(cell))
        action["param"] = name
    return names, cells


def gh_step(action: dict, first: bool) -> str:
    op = action["op"]
    prefix = "And"
    lines = {
        "goto": lambda a: f'{"Given" if first else prefix} I open "{gh_text(a["url"])}"',
        "viewport": lambda a: f"{prefix} the viewport is {a['width']} by {a['height']} pixels",
        OP_EXPECT_URL: lambda a: f'Then the URL should be "{gh_text(a["url"])}"',
        "click": lambda a: f"When I click {gh_target(a['loc'])}",
        "dblclick": lambda a: f"When I double click {gh_target(a['loc'])}",
        "hover": lambda a: f"When I hover over {gh_target(a['loc'])}",
        "visible": lambda a: f"Then {gh_target(a['loc'])} should be visible",
        "press": lambda a: f'When I press {a["key"]} on {gh_target(a["loc"])}',
        "check": lambda a: f"When I check {gh_target(a['loc'])}",
        "uncheck": lambda a: f"When I uncheck {gh_target(a['loc'])}",
        "fill": lambda a: f"When I enter <{a['param']}> in {gh_target(a['loc'])}",
        "select": lambda a: f"When I choose <{a['param']}> in {gh_target(a['loc'])}",
        "assert": gh_assert,
        "note": lambda a: f"# {one_line(a['text'])}",
    }
    return lines[op](action)


def emit_gherkin(plan: dict) -> str:
    names, cells = gh_cells(plan)
    out = header_lines(plan, "#", "Example cells holding {{faker...}} are filled by your step definitions.")
    out += [f"Feature: {gh_text(plan['title'])}", ""]
    out += [f"  {'Scenario Outline' if names else 'Scenario'}: {gh_text(plan['title'])}"]
    first = True
    for action in plan["actions"]:
        out.append("    " + gh_step(action, first and action["op"] == "goto"))
        first = first and action["op"] != "goto"
    if names:
        out += ["", "    Examples:", "      | " + " | ".join(names) + " |",
                "      | " + " | ".join(cells) + " |"]
    return "\n".join(out) + "\n"


# ------------------------------------------------------------------------------ entry point
EMITTERS = {
    PLAYWRIGHT: emit_playwright, "gherkin": emit_gherkin, "cypress": emit_cypress,
    "selenium": emit_selenium, "robot": emit_robot,
}


def generate(session: dict, framework: str) -> dict:
    """Return {code, filename, notes} for a loaded, validated and mask-checked session."""
    if framework not in EMITTERS:
        raise CodegenError(f"unknown framework '{framework}'; choose one of {', '.join(FRAMEWORKS)}")
    plan = build_plan(session)
    code = EMITTERS[framework](plan)
    filename = FILE_NAMES[framework].format(id=plan["id"], ident=slug(plan["id"], "session").lower())
    notes = [a["text"] for a in plan["actions"] if a["op"] == "note"]
    if plan["env"]:
        notes.append("set " + ", ".join(plan["env"]) + " before running the test")
    return {"code": code, "filename": filename, "notes": notes}
