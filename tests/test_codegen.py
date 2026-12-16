#!/usr/bin/env python3
"""Tests for `qa_codegen.py`, `qa-cli session gen|assert|confirm` and the assertion helpers.

Generated files are checked for syntax without any browser: `node --check` for Playwright and
Cypress, `compile()` for Selenium, a minimal parser for Gherkin and a structural check for Robot.
Playwright and Cypress runs against the demo app need a browser and stay in the manual checklist.
"""
from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PKG = Path(__file__).resolve().parents[1]
BIN = PKG / "plugins" / "qa-squad" / "bin"
sys.path.insert(0, str(BIN))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import qa_codegen  # noqa: E402
import qa_session  # noqa: E402
import test_session as ts  # noqa: E402  (fixture helpers)

SESSION_ID = ts.SESSION_ID
FIXTURE = ts.FIXTURE
NODE = shutil.which("node")
PLAYWRIGHT = "playwright"
WELCOME = "Welcome back"
FRAMEWORK_FLAG = "--framework"
ASSERT_URL = "https://example.com/dashboard"
EMAIL_TEMPLATE = "{{faker.internet.email}}"
INJECTION = "1); require('child_process').execSync('id'); (1"
VIEWPORT_ERROR = "setViewport width/height must be positive integers"
PAYLOAD = 'q"\'`${x}*/\n\r\u2028\u202e  \t#@{y}%{z}|\\'
HOSTILE = 'Say "hi"\n${x} `t` \\ \'q\' @{list} %{env}'


class Failure(Exception):
    pass


def check(condition, message):
    if not condition:
        raise Failure(message)


def load(mutate=None):
    tmp = tempfile.TemporaryDirectory()
    path = ts.make_session(tmp.name, mutate)
    return tmp, qa_session.load_session(path), path


def generate(framework, mutate=None):
    tmp, session, _path = load(mutate)
    with tmp:
        return qa_codegen.generate(session, framework)


def node_check(code, suffix):
    if NODE is None:
        return
    with tempfile.TemporaryDirectory() as d:
        target = Path(d) / f"generated{suffix}"
        target.write_text(code, encoding="utf-8")
        proc = subprocess.run([NODE, "--check", str(target)], capture_output=True, text=True)
        check(proc.returncode == 0, f"node --check failed: {proc.stderr[:300]}")


def parse_gherkin(text):
    """A minimal Gherkin check: Feature, one Scenario(Outline), keyword steps, consistent Examples."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    check(lines[0].startswith("Feature:"), "Gherkin must start with Feature")
    check(re.match(r"^Scenario( Outline)?:", lines[1]) is not None, "Gherkin needs a Scenario")
    steps = [ln for ln in lines[2:] if re.match(r"^(Given|When|Then|And|But) ", ln)]
    check(len(steps) >= 3, "Gherkin needs steps")
    params = {m for ln in steps for m in re.findall(r"<(\w+)>", ln)}
    if "Examples:" in lines:
        head = lines.index("Examples:")
        header, row = [c.strip() for c in lines[head + 1].strip("|").split("|")], lines[head + 2]
        check(set(header) == params, f"Examples columns {header} must match placeholders {params}")
        check(len(re.split(r"(?<!\\)\|", row.strip("|"))) == len(header), "Examples row width")
    else:
        check(not params, "placeholders need an Examples table")
    return steps


def test_every_framework_generates_syntactically_valid_files():
    for framework in qa_codegen.FRAMEWORKS:
        result = generate(framework)
        code = result["code"]
        check(SESSION_ID in code and "example.com/login" in code, f"{framework}: session content missing")
        check("QA_PASSWORD" in code, f"{framework}: the masked password must come from QA_PASSWORD")
        check("<masked>" not in code, f"{framework}: a masked value must never be written")
        if framework == PLAYWRIGHT:
            node_check(code, ".js")
            check("getByTestId(\"login-submit\")" in code and "getByRole(\"textbox\"" in code, "playwright locators")
        elif framework == "cypress":
            node_check(code, ".js")
            check("cy.visit(" in code and "Cypress.env(\"QA_PASSWORD\")" in code, "cypress body")
        elif framework == "selenium":
            compile(code, result["filename"], "exec")
            check("os.environ.get(name)" in code and "require_env('QA_PASSWORD')" in code, "selenium env")
        elif framework == "robot":
            check(all(s in code for s in ("*** Settings ***", "*** Test Cases ***", "[Teardown]    Close Browser")), "robot sections")
            check("%{QA_PASSWORD}" in code and "Input Password" in code, "robot env value")
        else:
            steps = parse_gherkin(code)
            check(any("<password>" in s for s in steps) and "${QA_PASSWORD}" in code, "gherkin examples table")


def test_file_names_follow_each_framework():
    names = {f: generate(f)["filename"] for f in qa_codegen.FRAMEWORKS}
    check(names == {PLAYWRIGHT: "sample-login.spec.js", "gherkin": "sample-login.feature",
                    "cypress": "sample-login.cy.js", "selenium": "test_sample_login.py",
                    "robot": "sample-login.robot"}, f"names: {names}")


def test_hostile_text_cannot_break_out_of_generated_code():
    def hostile(path):
        ts.edit_steps(lambda steps: steps[3].update({"name": HOSTILE}) or steps[4].update({"name": HOSTILE}))(path)

    for framework in qa_codegen.FRAMEWORKS:
        code = generate(framework, hostile)["code"]
        if framework in (PLAYWRIGHT, "cypress"):
            node_check(code, ".js")
        elif framework == "selenium":
            compile(code, "generated.py", "exec")
        elif framework == "gherkin":
            parse_gherkin(code)
        else:
            check("\n    ${x}" not in code and "${x}" not in code.replace("\\${x}", ""), "robot variables must be escaped")


def expect_codegen_error(framework, mutate, needle):
    try:
        generate(framework, mutate)
    except qa_codegen.CodegenError as exc:
        check(needle in str(exc), f"{framework}: unexpected message {exc}")
        return
    raise Failure(f"{framework}: a hostile session must be refused")


def test_viewport_values_must_be_positive_integers():
    for bad in (INJECTION, True, 0, -5, 1.5, None, 100000, [1280]):
        def mutate(path, bad=bad):
            ts.edit_steps(lambda steps: steps[0].update({"width": bad}))(path)

        for framework in qa_codegen.FRAMEWORKS:
            tmp, session, _p = load(mutate)
            with tmp:
                session["steps"][0]["width"] = bad
                try:
                    qa_codegen.generate(session, framework)
                except qa_codegen.CodegenError as exc:
                    check(VIEWPORT_ERROR in str(exc), f"{framework}: message {exc}")
                    continue
            raise Failure(f"{framework}: viewport width {bad!r} must be refused")
    tmp, session, _p = load()
    with tmp:
        session["steps"][0]["height"] = INJECTION
        for framework in qa_codegen.FRAMEWORKS:
            try:
                qa_codegen.generate(session, framework)
                raise Failure(f"{framework}: a hostile height must be refused")
            except qa_codegen.CodegenError:
                pass


def test_viewport_numbers_are_the_only_unquoted_values():
    code = generate("robot")["code"]
    check("Set Window Size    1280    720" in code, "robot viewport")
    check("setViewportSize({ width: 1280, height: 720 })" in generate(PLAYWRIGHT)["code"], "playwright viewport")


def test_schema_rejects_a_non_integer_viewport():
    for bad in (INJECTION, 0):
        def mutate(path, bad=bad):
            ts.edit_steps(lambda steps: steps[0].update({"height": bad}))(path)

        tmp = tempfile.TemporaryDirectory()
        with tmp:
            path = ts.make_session(tmp.name, mutate)
            check(qa_session.validate_session(path) != [], f"schema must refuse height {bad!r}")


def test_hostile_fields_never_leave_their_literal_in_any_framework():
    def hostile(path):
        def edit(steps):
            steps[1].update({"url": "https://example.com/" + PAYLOAD})
            steps[2].update({"name": PAYLOAD, "value": PAYLOAD, "selectors": [["css:" + PAYLOAD], [PAYLOAD]]})
            steps[4].update({"name": PAYLOAD, "selectors": [[f"[data-testid={json.dumps(PAYLOAD)}]"]]})
            steps[5].update({"url": PAYLOAD, "assertions": [
                {"type": "text", "expected": PAYLOAD, "source": "user", "confirmed": True},
                {"type": "element_visible", "expected": "x", "selector": PAYLOAD, "source": "user", "confirmed": True},
                {"type": "text", "expected": PAYLOAD, "source": "ai", "confirmed": False}]})
        ts.edit_steps(edit)(path)
        meta = ts.read_json(path / "meta.json")
        meta["title"] = PAYLOAD
        ts.write_json(path / "meta.json", meta)

    for framework in qa_codegen.FRAMEWORKS:
        code = generate(framework, hostile)["code"]
        check("\u2028" not in code and "\u202e" not in code and "\r" not in code, f"{framework}: raw line or bidi characters")
        if framework in (PLAYWRIGHT, "cypress"):
            node_check(code, ".js")
            outside = re.sub(r'"(?:[^"\\\n]|\\.)*"|//[^\n]*', "", code)
            check("${x}" not in outside and "`" not in outside, f"{framework}: the payload stays inside string literals")
        elif framework == "selenium":
            tree = compile(code, "generated.py", "exec", flags=ast.PyCF_ONLY_AST)
            check(any(isinstance(n, ast.Constant) and n.value == PAYLOAD for n in ast.walk(tree)),
                  "selenium: the payload survives only as a string constant")
        elif framework == "robot":
            lines = code.splitlines()
            lines.pop(lines.index("*** Test Cases ***") + 1)
            check(all(ln.startswith(("    ", "*** ", "Library", "#")) or not ln for ln in lines),
                  "robot: every line is a known construct")
            check(code.count("*** ") == 2, "robot: no hostile value opens a section")
            live = "\n".join(ln for ln in lines if not ln.lstrip().startswith("#"))
            check("*** Keywords ***" not in code and "${x}" not in live.replace("\\${x}", ""), "robot: escaped")
        else:
            parse_gherkin(code)
            check(all(ln.lstrip().split(" ")[0] in ("Feature:", "Scenario", "Given", "When", "Then", "And", "Examples:", "|", "#")
                      or not ln.strip() for ln in code.splitlines()), "gherkin: every line is a known construct")


def test_robot_values_cannot_start_cells_comments_or_sections():
    check(qa_codegen.rb_arg("a    b") == "a b", "cell separator collapsed")
    check(qa_codegen.rb_arg("#x").startswith("\\#"), "a leading hash is escaped")
    check(qa_codegen.rb_arg("a\u2028b\x0bc") == "a\\nb\\nc", "line breaks become the escape")
    check(qa_codegen.rb_arg("${x} %{y} @{z} &{w}") == "\\${x} \\%{y} \\@{z} \\&{w}", "variables escaped")
    check(qa_codegen.rb_test_name("*** Keywords ***").startswith("\\*"), "a title cannot open a section")
    check(qa_codegen.rb_test_name("   ") == "Recorded flow", "an empty title gets a name")


def test_faker_placeholders_map_to_each_framework():
    def faker(path):
        ts.edit_steps(lambda steps: steps[2].update({"value_template": EMAIL_TEMPLATE}))(path)

    expected = {
        PLAYWRIGHT: ("faker.internet.email()", "@faker-js/faker"), "cypress": ("faker.internet.email()", "@faker-js/faker"),
        "selenium": ("self.fake.email()", "Faker"), "robot": ("FakerLibrary.Email", "robotframework-fakerlibrary"),
        "gherkin": (EMAIL_TEMPLATE, "step definitions"),
    }
    for framework, (call, dependency) in expected.items():
        code = generate(framework, faker)["code"]
        check(call in code, f"{framework}: faker call {call!r} missing")
        check(dependency in code, f"{framework}: the header must name the dependency {dependency!r}")
        check("user@example.com" not in code, f"{framework}: the recorded value is replaced by the template")
    check("faker" not in generate(PLAYWRIGHT)["code"].lower(), "no faker import without a placeholder")

    def unknown(path):
        ts.edit_steps(lambda steps: steps[2].update({"value_template": "{{faker.nope.thing}}"}))(path)

    check("faker." not in generate(PLAYWRIGHT, unknown)["code"], "an unknown placeholder falls back to the recorded value")


def test_only_confirmed_assertions_become_code():
    def assertions(path):
        ts.edit_steps(lambda steps: steps[5]["assertions"].extend([
            {"type": "title", "expected": "Dashboard", "source": "user", "confirmed": True},
            {"type": "text", "expected": WELCOME, "source": "ai", "confirmed": False},
            {"type": "network_status", "expected": 200, "source": "user", "confirmed": True},
        ]))(path)

    code = generate(PLAYWRIGHT, assertions)["code"]
    check("toHaveTitle(\"Dashboard\")" in code, "a confirmed title assertion becomes code")
    check("// unconfirmed ai assertion (text: Welcome back)" in code and "getByText(\"Welcome back\")" not in code,
          "an unconfirmed assertion is a comment only")
    check(code.count(f"toHaveURL(\"{ASSERT_URL}\")") == 1, "the URL assertion is not duplicated")
    check("network_status is not generated" in code or "assertion network_status" in code, "unsupported assertion noted")
    check("Then the page title should be \"Dashboard\"" in generate("gherkin", assertions)["code"], "gherkin assertion")


def test_generation_needs_a_navigate_step_and_a_known_framework():
    tmp, session, _p = load()
    with tmp:
        try:
            qa_codegen.generate(session, "cobol")
            raise Failure("an unknown framework must fail")
        except qa_codegen.CodegenError:
            pass
        session["steps"] = [s for s in session["steps"] if s["type"] != "navigate"]
        try:
            qa_codegen.generate(session, PLAYWRIGHT)
            raise Failure("a session without navigate must fail")
        except qa_codegen.CodegenError as exc:
            check("navigate" in str(exc), "message names the missing step")


def test_ai_assertions_start_unconfirmed_and_confirm_makes_them_user_owned():
    tmp, _session, path = load()
    with tmp:
        added = qa_session.add_assertion(path, 5, "text", WELCOME, source="ai")
        check(added["confirmed"] is False and added["source"] == "ai", f"ai starts unconfirmed: {added}")
        check(qa_session.validate_session(path, require_checksums=True) == [], "checksums are refreshed")
        done = qa_session.confirm_assertion(path, 5, 1)
        check(done["source"] == "user" and done["confirmed"] is True, f"confirm: {done}")
        check(qa_session.validate_session(path, require_checksums=True) == [], "still valid after confirm")
        before = (path / "steps.json").read_bytes()
        for call in (lambda: qa_session.add_assertion(path, 99, "text", "x"),
                     lambda: qa_session.add_assertion(path, 5, "color", "x"),
                     lambda: qa_session.add_assertion(path, 5, "text", ["not", "scalar"]),
                     lambda: qa_session.confirm_assertion(path, 5, 9)):
            try:
                call()
                raise Failure("an invalid assertion change must fail")
            except qa_session.SessionError:
                pass
        check((path / "steps.json").read_bytes() == before, "a refused change leaves the file untouched")


def test_cli_gen_assert_confirm_flow_and_gates():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        src = ts.staged(root)
        check(ts.run(root, "session", "import", str(src)).returncode == 0, "import")
        added = ts.run(root, "session", "assert", SESSION_ID, "--step", "5", "--type", "text", "--expected", WELCOME)
        check(added.returncode == 0 and "confirmed False" in added.stdout, f"assert: {added.stdout}{added.stderr}")
        out = root / "generated"
        out.mkdir()
        gen = ts.run(root, "session", "gen", SESSION_ID, FRAMEWORK_FLAG, PLAYWRIGHT, "--out", str(out))
        check(gen.returncode == 0, f"gen: {gen.stderr}")
        code = (out / "sample-login.spec.js").read_text(encoding="utf-8")
        check("// unconfirmed ai assertion" in code, "the unconfirmed assertion is a comment")
        check(ts.run(root, "session", "gen", SESSION_ID, FRAMEWORK_FLAG, PLAYWRIGHT, "--out", str(out)).returncode == 2,
              "an existing file is not overwritten")
        check(ts.run(root, "session", "gen", SESSION_ID, FRAMEWORK_FLAG, PLAYWRIGHT, "--out", str(out), "--force").returncode == 0,
              "--force overwrites")
        check(ts.run(root, "session", "confirm", SESSION_ID, "--step", "5", "--index", "1").returncode == 0, "confirm")
        printed = ts.run(root, "session", "gen", SESSION_ID, FRAMEWORK_FLAG, "gherkin", "--out", "-")
        check("Then I should see \"Welcome back\"" in printed.stdout, f"a confirmed assertion appears: {printed.stdout}")
        default = ts.run(root, "session", "gen", SESSION_ID, FRAMEWORK_FLAG, "robot")
        check((root / "tests" / "qa-recorded" / "sample-login.robot").is_file(), f"default location: {default.stdout}")
        bad = ts.run(root, "session", "gen", SESSION_ID, FRAMEWORK_FLAG, "cobol")
        check(bad.returncode != 0, "an unknown framework is rejected by the parser")
        session_dir = root / ".qa" / "sessions" / SESSION_ID
        har = ts.read_json(session_dir / ts.HAR)
        har["log"]["entries"][1]["request"]["headers"].append({"name": "Authorization", "value": "Bearer abc123def456"})
        ts.write_json(session_dir / ts.HAR, har)
        qa_session.write_checksums(session_dir)
        leak = ts.run(root, "session", "gen", SESSION_ID, FRAMEWORK_FLAG, PLAYWRIGHT, "--out", "-")
        check(leak.returncode == 2 and "mask-check" in leak.stderr and not leak.stdout, "a leaking session is refused")
        (session_dir / "meta.json").write_text("{}", encoding="utf-8")
        invalid = ts.run(root, "session", "gen", SESSION_ID, FRAMEWORK_FLAG, PLAYWRIGHT, "--out", "-")
        check(invalid.returncode == 2 and "invalid" in invalid.stderr, "an invalid session is refused")


def test_triage_candidates_are_accepted_by_qa_cli_finding():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        check(ts.run(root, "session", "import", str(ts.staged(root))).returncode == 0, "import")
        triage = ts.run(root, "session", "triage", SESSION_ID, "--json")
        check(triage.returncode == 0, f"triage: {triage.stderr}")
        candidates = json.loads(triage.stdout)["candidates"]
        kinds = {c["category"] for c in candidates}
        check({"api", "functional"} <= kinds and all(c["step"] == 5 for c in candidates), f"candidates: {candidates}")
        check(ts.run(root, "init", "--mode", "session").returncode == 0, "init")
        for candidate in candidates:
            args = ["finding", "--title", candidate["title"], "--severity", candidate["severity"],
                    "--category", candidate["category"], "--actual", candidate["actual"],
                    "--reproduction", candidate["reproduction"], "--impact", candidate["impact"],
                    "--evidence", candidate["evidence"]]
            if candidate["location"]:
                args += ["--location", candidate["location"]]
            check(ts.run(root, *args).returncode == 0, f"qa-cli finding rejected {candidate['title']}")
        check(len(list((root / ".qa" / "findings").glob("*.json"))) == len(candidates), "one finding per candidate")
        clean = ts.run(root, "session", "triage", SESSION_ID)
        check("HTTP 500 on GET /api/widgets" in clean.stdout, "the table lists the failing request")


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]


def main():
    failures = []
    for fn in TESTS:
        try:
            fn()
            print(f"  PASS  {fn.__name__}")
        except Failure as exc:
            failures.append(fn.__name__)
            print(f"  FAIL  {fn.__name__}: {exc}")
        except Exception as exc:  # noqa: BLE001 - surface unexpected errors as failures
            failures.append(fn.__name__)
            print(f"  ERROR {fn.__name__}: {exc!r}")
    print(f"codegen tests: {len(TESTS) - len(failures)}/{len(TESTS)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
