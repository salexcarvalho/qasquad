#!/usr/bin/env python3
"""Tests for `qa_ci.py` and `qa-cli ci-template github`.

There is no YAML library in the standard library, so the workflow is read by a tiny parser that
supports exactly the subset the template uses (mappings, lists of mappings, scalars and comments).
It is enough to prove the structure, the pinned actions, the least-privilege token and that no
secret value is written. `actionlint` runs too when it is installed.
"""
from __future__ import annotations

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
import qa_ci  # noqa: E402
import qa_redact  # noqa: E402
import qa_suite  # noqa: E402
import test_session as ts  # noqa: E402  (CLI helper)

ACTIONLINT = shutil.which("actionlint")
WORKFLOW = ".github/workflows/qa-squad-e2e.yml"
PINNED_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}")
EXPRESSION_RE = re.compile(r"\$\{\{\s*([^}]*?)\s*\}\}")
ALLOWED_EXPRESSIONS = {"github.ref", "vars.QA_BASE_URL"}
SECRET_SHAPES = re.compile(r"(ghp_|github_pat_|AKIA|xox[bap]-|-----BEGIN|eyJ[A-Za-z0-9_-]{8,}\.)")


class Failure(Exception):
    pass


def check(condition, message):
    if not condition:
        raise Failure(message)


# ------------------------------------------------------------------ a tiny YAML reader
def scalar(text):
    text = re.sub(r"\s+#.*$", "", text).strip()
    return text[1:-1] if len(text) > 1 and text[0] == text[-1] and text[0] in "'\"" else text


def parse_yaml(text):
    """Parse the template's YAML subset into dicts, lists and strings. Raises Failure on anything else."""
    check("\t" not in text, "YAML must not contain tabs")
    rows = []
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        check(indent % 2 == 0, f"line {number}: indentation must be a multiple of 2")
        rows.append([indent, stripped, number])
    value, position = parse_block(rows, 0, rows[0][0])
    check(position == len(rows), f"line {rows[min(position, len(rows) - 1)][2]}: unexpected content")
    return value


def parse_block(rows, position, indent):
    if rows[position][1].startswith("- "):
        return parse_list(rows, position, indent)
    result = {}
    while position < len(rows) and rows[position][0] == indent and not rows[position][1].startswith("- "):
        key, sep, rest = rows[position][1].partition(":")
        check(sep == ":" and key.strip() != "" and (rest == "" or rest.startswith(" ")), f"line {rows[position][2]}: expected 'key: value'")
        position += 1
        if rest.strip():
            result[key.strip()] = scalar(rest)
        elif position < len(rows) and rows[position][0] > indent:
            result[key.strip()], position = parse_block(rows, position, rows[position][0])
        else:
            result[key.strip()] = None
    return result, position


def parse_list(rows, position, indent):
    items = []
    while position < len(rows) and rows[position][0] == indent and rows[position][1].startswith("- "):
        rows[position] = [indent + 2, rows[position][1][2:], rows[position][2]]
        item, position = parse_block(rows, position, indent + 2)
        items.append(item)
    return items, position


def workflow(**kwargs):
    return qa_ci.render(kwargs.pop("suite", "smoke"), kwargs.pop("version", "0.7.0"), **kwargs)


# ------------------------------------------------------------------ tests
def test_the_workflow_has_the_expected_structure():
    doc = parse_yaml(workflow())
    check(doc["name"] == "qa-squad-e2e", "workflow name")
    check(set(doc["on"]) == {"pull_request", "workflow_dispatch"}, f"triggers: {doc['on']}")
    job = doc["jobs"]["e2e"]
    check(job["runs-on"] == "ubuntu-latest" and job["timeout-minutes"] == "30", "job settings")
    names = [step["name"] for step in job["steps"]]
    check(names == ["Check out the repository", "Set up Node.js", "Set up Python", "Install project dependencies",
                    "Install the QA Squad CLI (pinned, no install scripts)", "Install the Playwright browser",
                    "Run the suite", "Upload the executions"], f"steps: {names}")
    run = next(s for s in job["steps"] if s["name"] == "Run the suite")
    check(run["run"] == f"python3 {qa_ci.QA_CLI_PATH} run smoke --trace off --video off", f"run command: {run['run']}")
    check(run["env"] == {"QA_BASE_URL": "${{ vars.QA_BASE_URL }}"}, f"env: {run['env']}")
    upload = job["steps"][-1]
    check(upload["if"] == "always()" and upload["with"]["path"] == "docs/qa/executions/", "executions are always uploaded")
    check(upload["with"]["retention-days"] == "7", f"retention: {upload['with']}")
    check("record typed values" in workflow() and "expose" in workflow(), "the trace/video warning comment")
    install = next(s for s in job["steps"] if "QA Squad CLI" in s["name"])
    check(install["run"] == "npm install --no-save --ignore-scripts @salexcarvalho/qasquad@0.7.0", install["run"])


def test_actions_are_pinned_to_a_commit_and_the_token_is_read_only():
    text = workflow()
    doc = parse_yaml(text)
    check(doc["permissions"] == {"contents": "read"}, f"top-level permissions: {doc['permissions']}")
    check("permissions" not in doc["jobs"]["e2e"], "the job must not widen the permissions")
    uses = [s["uses"] for s in doc["jobs"]["e2e"]["steps"] if "uses" in s]
    check(len(uses) == 4, f"four actions: {uses}")
    for action in uses:
        check(PINNED_RE.fullmatch(action) is not None, f"{action} must be pinned to a 40-character commit")
    check(re.search(r"^\s*uses: .*@v\d", text, re.M) is None, "no mutable tag in a uses line")
    check("pull_request_target" not in text and "write" not in doc["permissions"].values(), "no privileged trigger")
    checkout = doc["jobs"]["e2e"]["steps"][0]
    check(checkout["with"] == {"persist-credentials": "false"}, "the checkout must not keep the token")
    check("sudo" not in text and "curl" not in text and "| sh" not in text and "| bash" not in text, "no download-and-run")


def test_no_secret_value_and_only_known_expressions():
    text = workflow()
    check(qa_redact.sanitize_text(text)[1] is False, "the file must not match the secret patterns")
    check(SECRET_SHAPES.search(text) is None, "no token shape in the workflow")
    code = "\n".join(line for line in text.splitlines() if not line.strip().startswith("#"))
    check("secrets." not in code, "secrets are only mentioned in comments, never wired in")
    check({m.group(1) for m in EXPRESSION_RE.finditer(code)} == ALLOWED_EXPRESSIONS, "expressions in code")
    check(re.search(r"https?://", text) is None, "no URL is written into the workflow")


def test_values_are_validated_so_nothing_can_inject_yaml_or_shell():
    bad = [
        {"suite": "smoke; curl evil"}, {"suite": "Smoke"}, {"suite": "a\nb"}, {"suite": "../x"},
        {"version": "1.0.0 && id"}, {"version": "latest"}, {"version": "1.0"}, {"version": "1.0.0\n"},
        {"node": "20'"}, {"node": "x"}, {"node": "20\n"}, {"python": "2.7"}, {"python": "3.12; id"},
    ]
    for kwargs in bad:
        try:
            workflow(**kwargs)
        except qa_suite.SuiteError:
            continue
        raise Failure(f"{kwargs} must be refused")
    parse_yaml(workflow(suite="nightly-2", version="1.2.3-rc.1", node="22", python="3.11"))


def test_actionlint_accepts_the_workflow_when_installed():
    if ACTIONLINT is None:
        return
    with tempfile.TemporaryDirectory() as d:
        target = Path(d) / ".github" / "workflows" / "qa-squad-e2e.yml"
        target.parent.mkdir(parents=True)
        target.write_text(workflow(), encoding="utf-8")
        proc = subprocess.run([ACTIONLINT, str(target)], capture_output=True, text=True, timeout=60)
        check(proc.returncode == 0, f"actionlint: {proc.stdout[:300]}")


def test_cli_writes_the_file_and_refuses_to_overwrite():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        result = ts.run(root, "ci-template", "github", "--suite", "smoke")
        check(result.returncode == 0 and result.stdout.strip() == WORKFLOW, f"{result.stdout} {result.stderr}")
        written = (root / WORKFLOW).read_text(encoding="utf-8")
        plugin_version = json.loads((PKG / "plugins" / "qa-squad" / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]
        check(f"@salexcarvalho/qasquad@{plugin_version}" in written, "the pinned version defaults to this plugin's version")
        parse_yaml(written)
        again = ts.run(root, "ci-template", "github")
        check(again.returncode == 2 and "--force" in again.stderr, f"must refuse to overwrite: {again.stderr}")
        (root / WORKFLOW).write_text("old\n", encoding="utf-8")
        check(ts.run(root, "ci-template", "github", "--force", "--qasquad-version", "9.9.9").returncode == 0, "--force")
        check("qasquad@9.9.9" in (root / WORKFLOW).read_text(encoding="utf-8"), "--force replaces the file")
        printed = ts.run(root, "ci-template", "github", "--out", "-", "--suite", "nightly")
        check(printed.stdout.endswith(workflow(suite="nightly", version=plugin_version)), "--out - prints the workflow")
        check(ts.run(root, "ci-template", "github", "--suite", "Bad Name", "--out", "-").returncode == 2, "bad suite")
        check(sorted(p.name for p in (root / ".github" / "workflows").iterdir()) == ["qa-squad-e2e.yml"], "no temporary file")


def test_cli_never_writes_through_a_symlink_or_outside_the_project():
    with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as away:
        root = Path(d)
        (root / ".github").symlink_to(away)
        result = ts.run(root, "ci-template", "github")
        check(result.returncode == 2 and "symbolic link" in result.stderr, f"{result.stderr}")
        check(not list(Path(away).iterdir()), "nothing may be written through a linked folder")
        (root / ".github").unlink()
        (root / ".github" / "workflows").mkdir(parents=True)
        victim = Path(away) / "victim.yml"
        victim.write_text("keep\n", encoding="utf-8")
        (root / WORKFLOW).symlink_to(victim)
        check(ts.run(root, "ci-template", "github", "--force").returncode == 2, "a linked target is refused even with --force")
        check(victim.read_text(encoding="utf-8") == "keep\n", "the link target must not change")
        outside = ts.run(root, "ci-template", "github", "--out", str(Path(away) / "wf.yml"))
        check(outside.returncode == 2 and not (Path(away) / "wf.yml").exists(), "--out must stay inside the project")
        check(ts.run(root, "ci-template", "github", "--out", "../wf.yml").returncode == 2, "no traversal")


def test_the_mini_parser_catches_broken_yaml():
    for broken in ("a: 1\n\tb: 2\n", "a: 1\n   b: 2\n", "a 1\n", "a:1\n"):
        try:
            parse_yaml(broken)
        except Failure:
            continue
        raise Failure(f"parser must reject {broken!r}")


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
    print(f"ci template tests: {len(TESTS) - len(failures)}/{len(TESTS)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
