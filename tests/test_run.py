#!/usr/bin/env python3
"""Tests for `qa_run.py` and `qa-cli run <suite>`.

No browser and no Playwright are needed: the runner is replaced by a fake that writes a Playwright
JSON report (in process) or by a fake `npx` executable on PATH (through the CLI). The real process
helper is checked with plain Python commands. Running real Playwright against the demo app needs a
browser and stays in the manual checklist of docs/recorder.md.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

PKG = Path(__file__).resolve().parents[1]
BIN = PKG / "plugins" / "qa-squad" / "bin"
sys.path.insert(0, str(BIN))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import qa_jsonschema  # noqa: E402
import qa_run  # noqa: E402
import qa_scope  # noqa: E402
import qa_suite  # noqa: E402
import test_session as ts  # noqa: E402  (fixture helpers)

SMOKE = "smoke"
SESSION_ID = ts.SESSION_ID
SPEC_PATH = "tests/qa-recorded/extra.spec.js"
FAILING_PATH = "tests/qa-recorded/failing.spec.js"
ESC = "\x1b"
FAKE_TOKEN = "token: hunter2hunter2"
NODE = shutil.which("node")
MANIFEST_SCHEMA = json.loads((BIN / "templates" / "manifest-1.schema.json").read_text(encoding="utf-8"))
META = {"project": "demo", "scope": qa_scope.full_scope(), "scope_ids": [], "branch": "main", "commit": "abc123"}


class Failure(Exception):
    pass


def check(condition, message):
    if not condition:
        raise Failure(message)


def schema_errors(value, name):
    return qa_jsonschema.validate_def(MANIFEST_SCHEMA, value, name)


def project(root, extra_tests=True):
    """A project with the sample session, two committed tests (one named failing) and a suite."""
    root = Path(root).resolve()
    check(ts.run(root, "session", "import", str(ts.FIXTURE)).returncode == 0, "session import")
    for rel in (SPEC_PATH, FAILING_PATH) if extra_tests else ():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("// committed test\n", encoding="utf-8")
    ts.run(root, "suite", "create", SMOKE, "--tag", "ci")
    ts.run(root, "suite", "add", SMOKE, SESSION_ID)
    if extra_tests:
        ts.run(root, "suite", "add", SMOKE, "--test", SPEC_PATH, "--tag", "extra")
        ts.run(root, "suite", "add", SMOKE, "--test", FAILING_PATH, "--tag", "extra")
    return root


# ------------------------------------------------------------------ a fake Playwright
def report_for(root, config_text, filters, plan):
    """Build a Playwright JSON report for the files named by the filters. `plan` maps a substring to a state."""
    config = json.loads(config_text[config_text.index("{"):config_text.rindex("}") + 1])
    output = Path(config["outputDir"])
    suites = []
    for pattern in filters:
        absolute = Path(re.sub(r"\\(.)", r"\1", pattern))
        rel = absolute.relative_to(config["testDir"]).as_posix()
        state = next((v for k, v in plan.items() if k in rel), "passed")
        suites.append({"title": rel, "file": rel, "specs": [spec_for(rel, state, output)], "suites": []})
    return config, {"config": {"projects": [{"name": "chromium"}]}, "suites": suites, "errors": []}


def spec_for(rel, state, output):
    attachments = []
    results, status = [{"status": "passed", "attachments": attachments}], "expected"
    if state == "failed":
        output.mkdir(parents=True, exist_ok=True)
        video, trace = output / "failing" / "video.webm", output / "failing" / "trace.zip"
        video.parent.mkdir(parents=True, exist_ok=True)
        video.write_bytes(b"webm")
        trace.write_bytes(b"zip")
        attachments += [{"name": "video", "contentType": "video/webm", "path": str(video)},
                        {"name": "trace", "contentType": "application/zip", "path": str(trace)},
                        {"name": "outside", "contentType": "video/webm", "path": "/etc/hostname"}]
        results = [{"status": "failed", "attachments": attachments, "error": {
            "message": f"{ESC}[31mError: expected visible{ESC}[39m {FAKE_TOKEN}"}}]
        status = "unexpected"
    elif state == "flaky":
        results, status = [{"status": "failed"}, {"status": "passed"}], "flaky"
    elif state == "skipped":
        results, status = [{"status": "skipped"}], "skipped"
    return {"title": "flow", "file": rel, "ok": state != "failed", "tests": [{"status": status, "results": results}]}


class FakeRunner:
    """Replaces `qa_run.run_process`: records every call and writes the report like Playwright would."""

    def __init__(self, plan=None, version_ok=True, returncode=0, write_report=True, timed_out=False):
        self.plan, self.version_ok, self.returncode = plan or {}, version_ok, returncode
        self.write_report, self.timed_out = write_report, timed_out
        self.calls, self.configs = [], []

    def __call__(self, argv, cwd, env, timeout):
        self.calls.append((list(argv), Path(cwd), timeout))
        if "--version" in argv:
            return qa_run.Completed(0 if self.version_ok else 1, "Version 1.99.0\n" if self.version_ok else "", "")
        config_path = Path(argv[argv.index("--config") + 1])
        text = config_path.read_text(encoding="utf-8")
        self.configs.append((config_path, text))
        config, report = report_for(cwd, text, argv[argv.index(str(config_path)) + 1:], self.plan)
        if self.write_report and not self.timed_out:
            Path(config["reporter"][0][1]["outputFile"]).write_text(json.dumps(report), encoding="utf-8")
        return qa_run.Completed(self.returncode, "", "runner stderr", timed_out=self.timed_out)


def run(root, runner, **options):
    suite = qa_suite.load(root, root / ".qa" / "suites", SMOKE)
    with mock.patch("qa_run.shutil.which", return_value="/usr/bin/npx"):
        return qa_run.run_suite(root, suite, root / ".qa" / "sessions", root / "docs" / "qa" / "executions",
                                qa_run.RunOptions(**options), dict(META), runner=runner)


def execution_dir(root, result):
    return root / "docs" / "qa" / "executions" / result["execution_id"]


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


# ------------------------------------------------------------------ tests with the fake runner
def test_a_passing_run_writes_a_valid_execution():
    with tempfile.TemporaryDirectory() as d:
        root = project(d)
        runner = FakeRunner()
        result = run(root, runner, base_url="http://127.0.0.1:3000")
        check(result["exit_code"] == 0 and result["counts"]["PASS"] == 3, f"result: {result['counts']}")
        folder = execution_dir(root, result)
        execution, manifest = read(folder / "execution.json"), read(folder / "manifest.json")
        check(not schema_errors(execution, "execution"), f"execution.json: {schema_errors(execution, 'execution')}")
        check(not schema_errors(manifest, "manifest"), f"manifest.json: {schema_errors(manifest, 'manifest')}")
        check(manifest["schema"] == "qa-squad/manifest/1" and execution["status"] == "COMPLETED", "schema and status")
        check(execution["suite"] == SMOKE and execution["finished_at"] and execution["browser"] == "chromium", f"{execution}")
        check(execution["base_url"] == "http://127.0.0.1:3000" and execution["runner"]["version"] == "Version 1.99.0", "meta")
        check(all(i["origin"] == "qa-cli run" and i["category"] == "scenarios" for i in manifest["items"]), "items")
        for item in manifest["items"]:
            result_file = folder / "scenarios" / qa_run.scenario_dir_name(item["id"]) / "result.json"
            check(read(result_file)["status"] == "PASS", f"{item['id']}: result.json")
        for name in ("scope.json", "environment.json"):
            check((folder / name).is_file(), f"{name} is written like execution-finish does")


def test_the_generated_test_the_config_and_the_command_are_safe():
    with tempfile.TemporaryDirectory() as d:
        root = project(d)
        runner = FakeRunner()
        result = run(root, runner, base_url="http://127.0.0.1:3000", video="on", trace="off", retries=1, workers=2)
        folder = execution_dir(root, result)
        spec = folder / "tests" / "sample-login.spec.js"
        check(spec.is_file() and "QA_PASSWORD" in spec.read_text(encoding="utf-8"), "the session test is generated")
        check("<masked>" not in spec.read_text(encoding="utf-8"), "a masked value is never written")
        check(read(folder / "tests" / "package.json") == {"private": True, "type": "commonjs"}, "tests run as CommonJS")
        argv, cwd, _timeout = runner.calls[1]
        check(argv[1:4] == ["--no-install", "playwright", "test"], f"never an install: {argv}")
        check(cwd == root and runner.calls[0][0][1:] == ["--no-install", "playwright", "--version"], "cwd and preflight")
        check(len(argv) == 6 + 3 and all(not a.startswith("-") for a in argv[6:]), f"one filter per test file: {argv}")
        config_path, text = runner.configs[0]
        config = json.loads(text[text.index("{"):text.rindex("}") + 1])
        check(config_path.name == "playwright.config.cjs" and config["use"] == {
            "video": "on", "trace": "off", "baseURL": "http://127.0.0.1:3000"}, f"config use: {config['use']}")
        check(config["retries"] == 1 and config["workers"] == 2 and config["testDir"] == str(root), "config values")
        check(config["outputDir"] == str(folder / "artifacts"), "video and trace go inside the execution")
        if NODE:
            for target in (spec, config_path):
                proc = subprocess.run([NODE, "--check", str(target)], capture_output=True, text=True)
                check(proc.returncode == 0, f"node --check {target.name}: {proc.stderr[:200]}")


def test_a_failed_test_becomes_a_fail_item_and_a_finding():
    with tempfile.TemporaryDirectory() as d:
        root = project(d)
        result = run(root, FakeRunner(plan={"failing": "failed"}))
        check(result["exit_code"] == 1 and result["counts"]["FAIL"] == 1 and result["counts"]["PASS"] == 2, f"{result['counts']}")
        manifest = read(execution_dir(root, result) / "manifest.json")
        item = next(i for i in manifest["items"] if i["status"] == "FAIL")
        check(item["finding_ids"] and len(manifest["findings"]) == 1, "one finding per failed item")
        finding = manifest["findings"][0]
        check(not schema_errors(finding, "finding"), f"finding: {schema_errors(finding, 'finding')}")
        check(finding["id"] == item["finding_ids"][0] and finding["scenario_id"] == item["id"], "finding links to the item")
        check(finding["severity"] == "high" and finding["severity_code"] == "P1", "severity mapping")
        check(ESC not in item["actual"] and "hunter2" not in item["actual"] and "expected visible" in item["actual"],
              f"colors are stripped and secrets redacted: {item['actual']!r}")
        names = [Path(p).name for p in item["evidence"]]
        check(names == ["video.webm", "trace.zip"], f"video and trace only, nothing outside the execution: {names}")
        check(all(not Path(p).is_absolute() and (root / p).is_file() for p in item["evidence"]), "evidence paths")
        check(item["evidence"][0].startswith(f"docs/qa/executions/{result['execution_id']}/artifacts/"), "inside artifacts")


def test_flaky_and_skipped_results_are_labeled():
    with tempfile.TemporaryDirectory() as d:
        root = project(d)
        result = run(root, FakeRunner(plan={"sample-login": "flaky", "extra": "skipped"}))
        statuses = {i["source"]: i for i in read(execution_dir(root, result) / "manifest.json")["items"]}
        check(statuses[SESSION_ID]["status"] == "PASS" and "flaky" in statuses[SESSION_ID]["actual"], "flaky passes with a note")
        check(statuses[SPEC_PATH]["status"] == "NOT_EXECUTED", "skipped is NOT_EXECUTED")
        check(result["exit_code"] == 1, "a run with anything but PASS is not clean")


def test_an_unusable_session_is_blocked_and_never_run():
    leak = ts.append_console({"ts": "2026-12-15T10:00:09.000Z", "level": "log", "text": f"auth {ts.JWT}", "step_ref": 5})
    with tempfile.TemporaryDirectory() as d:
        root = Path(d).resolve()
        staged = ts.staged(root, leak)
        check(ts.run(root, "session", "import", str(staged)).returncode == 0, "import warns but stores it")
        ts.run(root, "suite", "create", SMOKE)
        ts.run(root, "suite", "add", SMOKE, SESSION_ID)
        runner = FakeRunner()
        result = run(root, runner)
        item = read(execution_dir(root, result) / "manifest.json")["items"][0]
        check(item["status"] == "BLOCKED" and "mask-check" in item["actual"], f"item: {item['status']} {item['actual']}")
        check(len(runner.calls) == 1, "Playwright must not start when no test could be prepared")
        check(read(execution_dir(root, result) / "execution.json")["status"] == "BLOCKED", "nothing ran")
        check(not list((execution_dir(root, result) / "tests").glob("*.spec.js")), "no test file for a leaking session")
        check(jwt_absent_from(execution_dir(root, result)), "the leaked value must not reach the execution folder")


def jwt_absent_from(folder):
    return all(ts.JWT not in p.read_text(encoding="utf-8", errors="replace") for p in Path(folder).rglob("*") if p.is_file())


def test_a_missing_test_file_is_blocked_and_the_rest_still_runs():
    with tempfile.TemporaryDirectory() as d:
        root = project(d)
        (root / SPEC_PATH).unlink()
        result = run(root, FakeRunner())
        counts = result["counts"]
        check(counts["BLOCKED"] == 1 and counts["PASS"] == 2, f"counts: {counts}")


def test_timeout_and_missing_report_are_blocked_with_a_reason():
    with tempfile.TemporaryDirectory() as d:
        root = project(d)
        result = run(root, FakeRunner(timed_out=True), timeout=30)
        items = read(execution_dir(root, result) / "manifest.json")["items"]
        check(all(i["status"] == "BLOCKED" and "30 second" in i["actual"] for i in items), "timeout reason")
        result = run(root, FakeRunner(write_report=False, returncode=1))
        items = read(execution_dir(root, result) / "manifest.json")["items"]
        check(all(i["status"] == "BLOCKED" and "no result" in i["actual"] for i in items), "missing report reason")
        check(result["exit_code"] == 1, "exit code")


def test_a_missing_runner_fails_before_anything_is_written():
    with tempfile.TemporaryDirectory() as d:
        root = project(d)
        suite = qa_suite.load(root, root / ".qa" / "suites", SMOKE)
        args = (root, suite, root / ".qa" / "sessions", root / "docs" / "qa" / "executions", qa_run.RunOptions(), dict(META))
        for patch, runner in ((mock.patch("qa_run.shutil.which", return_value=None), FakeRunner()),
                              (mock.patch("qa_run.shutil.which", return_value="/usr/bin/npx"), FakeRunner(version_ok=False))):
            with patch:
                try:
                    qa_run.run_suite(*args, runner=runner)
                except qa_run.RunError as exc:
                    check(exc.code == qa_run.EXIT_RUNNER and "install" in str(exc), f"{exc}")
                    continue
            raise Failure("a missing npx or Playwright must raise RunError")
        check(not (root / "docs").exists(), "nothing may be written when the runner is missing")


def test_invalid_options_and_empty_selections_are_refused():
    with tempfile.TemporaryDirectory() as d:
        root = project(d)
        for options in ({"video": "always"}, {"trace": "x"}, {"base_url": "ftp://x"}, {"base_url": 'http://a"b'},
                        {"retries": 9}, {"workers": 0}, {"timeout": 1}):
            try:
                run(root, FakeRunner(), **options)
            except qa_run.RunError as exc:
                check(exc.code == qa_run.EXIT_USAGE, f"usage error code: {options}")
                continue
            raise Failure(f"{options} must be refused")
        try:
            run(root, FakeRunner(), tag="nothing")
        except qa_run.RunError as exc:
            check("tagged" in str(exc), f"{exc}")
        else:
            raise Failure("a tag that selects nothing must fail")
        check(not (root / "docs").exists(), "refused runs write nothing")


def test_tag_selects_entries():
    with tempfile.TemporaryDirectory() as d:
        root = project(d)
        result = run(root, FakeRunner(), tag="extra")
        check(sum(result["counts"].values()) == 2, f"only the two tagged tests: {result['counts']}")
        result = run(root, FakeRunner(), tag="ci")
        check(sum(result["counts"].values()) == 3, f"the suite tag selects every entry: {result['counts']}")


def test_two_runs_never_share_a_folder():
    with tempfile.TemporaryDirectory() as d:
        root = project(d)
        ids = {run(root, FakeRunner())["execution_id"] for _ in range(3)}
        check(len(ids) == 3, f"each run gets its own execution: {ids}")


def test_run_process_is_shell_free_and_kills_on_timeout():
    done = qa_run.run_process([sys.executable, "-c", "import sys; print('a b'); sys.exit(3)"], Path.cwd(), dict(os.environ), 20)
    check(done.returncode == 3 and done.stdout.strip() == "a b" and not done.timed_out, f"normal run: {done.returncode}")
    done = qa_run.run_process([sys.executable, "-c", "import time; time.sleep(60)"], Path.cwd(), dict(os.environ), 1)
    check(done.timed_out, "a long command must be stopped")
    done = qa_run.run_process(["/nonexistent/qa-cli-test-binary"], Path.cwd(), dict(os.environ), 5)
    check(done.returncode == 127 and "cannot start" in done.stderr, f"missing binary: {done.stderr}")
    done = qa_run.run_process([sys.executable, "-c", "print('x;echo pwned')"], Path.cwd(), dict(os.environ), 20)
    check(done.stdout.strip() == "x;echo pwned", "arguments are never interpreted by a shell")


def test_execution_finish_manifest_matches_the_same_schema():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        check(ts.run(root, "init", "--goal", "schema").returncode == 0, "init")
        started = ts.run(root, "execution-start")
        execution_id = started.stdout.strip().splitlines()[-1]
        check(ts.run(root, "execution-finish", "--execution", execution_id).returncode == 0, "execution-finish")
        folder = root / "docs" / "qa" / "executions" / execution_id
        check(not schema_errors(read(folder / "manifest.json"), "manifest"), f"{schema_errors(read(folder / 'manifest.json'), 'manifest')}")
        check(not schema_errors(read(folder / "execution.json"), "execution"), "execution.json of execution-finish")


# ------------------------------------------------------------------ the CLI with a fake npx
FAKE_NPX = '''#!{python}
import json, os, re, sys
from pathlib import Path
args = sys.argv[1:]
mode = os.environ.get("FAKE_NPX_MODE", "ok")
if args[:3] != ["--no-install", "playwright", "--version"] and args[:3] != ["--no-install", "playwright", "test"]:
    sys.exit(9)
if "--version" in args:
    if mode == "missing":
        print("npm error npx canceled due to missing packages", file=sys.stderr)
        sys.exit(1)
    print("Version 1.99.0")
    sys.exit(0)
sys.path.insert(0, {tests!r})
import test_run
config_path = Path(args[args.index("--config") + 1])
text = config_path.read_text(encoding="utf-8")
plan = {{"failing": "failed"}} if mode == "fail" else {{}}
config, report = test_run.report_for(os.getcwd(), text, args[args.index(str(config_path)) + 1:], plan)
Path(config["reporter"][0][1]["outputFile"]).write_text(json.dumps(report), encoding="utf-8")
sys.exit(1 if mode == "fail" else 0)
'''


def cli(root, mode, *args, base_url=None):
    fake = Path(root).parent / f"fakebin-{Path(root).name}"
    fake.mkdir(exist_ok=True)
    script = fake / "npx"
    script.write_text(FAKE_NPX.format(python=sys.executable, tests=str(Path(__file__).resolve().parent)), encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(root), PATH=str(fake), FAKE_NPX_MODE=mode)
    if base_url:
        env["QA_BASE_URL"] = base_url
    try:
        return subprocess.run([sys.executable, str(ts.CLI), *args], env=env, text=True, capture_output=True)
    finally:
        shutil.rmtree(fake, ignore_errors=True)


def test_cli_run_exit_codes_and_summary():
    with tempfile.TemporaryDirectory() as d:
        root = project(d)
        ok = cli(root, "ok", "run", SMOKE, "--base-url", "http://127.0.0.1:3000")
        check(ok.returncode == 0 and "PASS=3" in ok.stdout and "suite=smoke" in ok.stdout, f"ok: {ok.returncode} {ok.stdout} {ok.stderr}")
        manifest_path = re.search(r"manifest=(\S+)", ok.stdout).group(1)
        check(not schema_errors(read(root / manifest_path), "manifest"), "the CLI writes a valid manifest")
        bad = cli(root, "fail", "run", SMOKE)
        check(bad.returncode == 1 and "FAIL=1" in bad.stdout and "FAIL:" in bad.stderr, f"fail: {bad.returncode} {bad.stdout} {bad.stderr}")
        check("hunter2" not in bad.stdout + bad.stderr, "secrets never reach the console")
        missing = cli(root, "missing", "run", SMOKE)
        check(missing.returncode == 3 and "not installed" in missing.stderr and "never installs" in missing.stderr, f"{missing.stderr}")
        check(cli(root, "ok", "run", "ghost").returncode == 2, "an unknown suite is a usage error")
        check(cli(root, "ok", "run", SMOKE, "--tag", "nope").returncode == 2, "an empty selection is a usage error")
        check(cli(root, "ok", "run", SMOKE, "--video", "always").returncode == 2, "argparse refuses a bad mode")
        envrun = cli(root, "ok", "run", SMOKE, base_url="http://127.0.0.1:4000")
        folder = root / re.search(r"manifest=(\S+)", envrun.stdout).group(1)
        check(read(folder)["execution"]["base_url"] == "http://127.0.0.1:4000", "QA_BASE_URL is the default base URL")


def test_cli_run_without_npx_on_path_exits_3():
    with tempfile.TemporaryDirectory() as d:
        root = project(d)
        empty = Path(d).parent / f"emptybin-{Path(d).name}"
        empty.mkdir()
        try:
            env = dict(os.environ, CLAUDE_PROJECT_DIR=str(root), PATH=str(empty))
            proc = subprocess.run([sys.executable, str(ts.CLI), "run", SMOKE], env=env, text=True, capture_output=True)
        finally:
            shutil.rmtree(empty, ignore_errors=True)
        check(proc.returncode == 3 and "npx was not found" in proc.stderr, f"{proc.returncode} {proc.stderr}")
        check(not (root / "docs").exists(), "nothing is written")


def test_report_generator_reads_the_run_manifest():
    with tempfile.TemporaryDirectory() as d:
        root = project(d)
        result = cli(root, "fail", "run", SMOKE)
        execution_id = re.search(r"execution (exec-\S+) finished", result.stdout).group(1)
        report = subprocess.run(
            [sys.executable, str(BIN / "qa_artifact_report.py"), "--root", str(root), "--execution", execution_id,
             "--no-artifact", "--json"], text=True, capture_output=True)
        check(report.returncode == 0, f"qa_artifact_report must accept a run manifest: {report.stderr[-300:]}")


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
    print(f"run tests: {len(TESTS) - len(failures)}/{len(TESTS)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
