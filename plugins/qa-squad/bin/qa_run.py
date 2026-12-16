"""Run a suite with the project's own Playwright Test and record the result as an execution.

Only the Python standard library is used. For every session in a suite the test is generated with
`qa_codegen` (Playwright), then everything is run with `npx --no-install playwright test` and the JSON
reporter. The reply is mapped to the existing Result and Finding shapes and written to
`docs/qa/executions/<id>/` (`execution.json`, `manifest.json` with schema `qa-squad/manifest/1`,
`scenarios/<dir>/result.json`, video and trace under `artifacts/`). Nothing is ever installed (spec 005,
FR-005 to FR-011).
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import qa_codegen
import qa_session
import qa_suite
from qa_redact import sanitize_text

MANIFEST_SCHEMA = "qa-squad/manifest/1"
CATEGORY = "scenarios"
NOT_AVAILABLE = "NOT_AVAILABLE"
EXECUTOR = "qa-cli run"
ENCODING = "utf-8"
STATUS = "status"
EVIDENCE = "evidence"
TESTS = "tests"
RETAIN = "retain-on-failure"
VIDEO, TRACE, SCREENSHOT = "video", "trace", "screenshot"
STATE_FAILED, STATE_FLAKY, STATE_SKIPPED, STATE_PASSED = "failed", "flaky", "skipped", "passed"

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_RUNNER = 3

PASS, FAIL, BLOCKED, NOT_EXECUTED = "PASS", "FAIL", "BLOCKED", "NOT_EXECUTED"
STATUS_ORDER = (PASS, FAIL, BLOCKED, NOT_EXECUTED)
ARTIFACT_MODES = ("on", "off", RETAIN)
ARTIFACT_KINDS = (VIDEO, TRACE, SCREENSHOT)
FAILED_RESULTS = frozenset({STATE_FAILED, "timedOut", "interrupted"})

PREFLIGHT_TIMEOUT = 60
DEFAULT_TIMEOUT = 1800
OUTPUT_TAIL = 4000
NOTE_LIMIT = 1500
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
BASE_URL_RE = re.compile(r"https?://[^\s\"'<>]{1,500}")

GENERATED_PACKAGE = {"private": True, "type": "commonjs"}
SUITE_KINDS = {qa_suite.KIND_SESSION: "recorded session", qa_suite.KIND_TEST: "generated test"}


class RunError(Exception):
    """A run problem; `code` is the exit status of `qa-cli run`."""

    def __init__(self, message: str, code: int = EXIT_USAGE):
        super().__init__(message)
        self.code = code


@dataclasses.dataclass
class RunOptions:
    tag: object = None
    base_url: object = None
    video: str = RETAIN
    trace: str = RETAIN
    retries: int = 0
    workers: int = 1
    timeout: int = DEFAULT_TIMEOUT


@dataclasses.dataclass
class Unit:
    """One suite entry on its way to the runner."""

    id: str
    kind: str
    source: str
    label: str
    test: object = None
    steps: list = dataclasses.field(default_factory=list)
    blocked: object = None


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def scenario_dir_name(scenario_id: str) -> str:
    """A filesystem-safe, unique, human-readable folder name for a scenario id."""
    safe = re.sub(r"[^a-zA-Z0-9._-]+", "_", scenario_id)[:120]
    digest = hashlib.sha1(scenario_id.encode("utf-8")).hexdigest()[:8]
    return f"{safe}-{digest}"


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding=ENCODING)
    os.replace(tmp, path)


def clean_text(text: str, limit: int = NOTE_LIMIT) -> str:
    """Strip terminal colors, redact secrets and shorten a message from the runner."""
    text = sanitize_text(ANSI_RE.sub("", text or ""))[0].strip()
    return text if len(text) <= limit else text[:limit] + " [truncated]"


# ------------------------------------------------------------------------------ the runner process
class Completed:
    """What `run_process` returns: the exit code and the tail of both output streams."""

    def __init__(self, returncode: int, stdout: str = "", stderr: str = "", timed_out: bool = False):
        self.returncode = returncode
        self.stdout = stdout[-OUTPUT_TAIL:]
        self.stderr = stderr[-OUTPUT_TAIL:]
        self.timed_out = timed_out


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        if hasattr(os, "killpg"):
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except OSError:
        proc.kill()


def run_process(argv: list, cwd: Path, env: dict, timeout: int) -> Completed:
    """Run `argv` (never through a shell) and kill its whole process group on timeout."""
    kwargs = {"start_new_session": True} if hasattr(os, "killpg") else {}
    try:
        proc = subprocess.Popen(
            argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, errors="replace", **kwargs)
    except OSError as exc:
        return Completed(127, "", f"cannot start {Path(argv[0]).name}: {exc.strerror or exc}")
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        out, err = proc.communicate()
        return Completed(-1, out or "", err or "", timed_out=True)
    return Completed(proc.returncode, out or "", err or "")


def find_npx() -> str:
    npx = shutil.which("npx")
    if npx is None:
        raise RunError(
            "npx was not found on PATH. 'qa-cli run' needs Node.js with npx and Playwright Test in "
            "the project ('npm i -D @playwright/test'); it installs nothing by itself.", EXIT_RUNNER)
    return npx


def preflight(npx: str, root: Path, env: dict, runner) -> str:
    """Check that Playwright Test is already installed in the project; never install it."""
    done = runner([npx, "--no-install", "playwright", "--version"], root, env, PREFLIGHT_TIMEOUT)
    if done.returncode != 0 or done.timed_out:
        raise RunError(
            "Playwright Test is not installed in this project ('npx --no-install playwright --version' "
            "failed). Install it yourself with 'npm i -D @playwright/test' and "
            "'npx playwright install chromium', then run again. qa-cli never installs anything.",
            EXIT_RUNNER)
    return (done.stdout.strip().splitlines() or [NOT_AVAILABLE])[0]


# ------------------------------------------------------------------------------ units to run
def _unit(slug: str, entry: dict) -> Unit:
    kind = entry[qa_suite.KIND]
    source = entry[qa_suite.REF] if kind == qa_suite.KIND_SESSION else entry[qa_suite.PATH]
    return Unit(id=f"scenario:suite:{slug}:{kind}:{source}", kind=f"suite-{kind}", source=source,
                label=f"{SUITE_KINDS[kind]} {source}")


def _session_unit(unit: Unit, root: Path, sessions_dir: Path, tests_dir: Path) -> Unit:
    folder = sessions_dir / unit.source
    try:
        qa_suite.reject_links(root, folder)
    except qa_suite.SuiteError as exc:
        unit.blocked = str(exc)
        return unit
    if not folder.is_dir():
        unit.blocked = f"session '{unit.source}' was not found"
        return unit
    errors = qa_session.validate_session(folder)
    if errors:
        unit.blocked = "the session is invalid: " + "; ".join(errors[:2])
        return unit
    leaks = qa_session.scan_masking(folder)
    if leaks:
        unit.blocked = f"mask-check found {len(leaks)} unmasked value(s) in the session"
        return unit
    session = qa_session.load_session(folder)
    try:
        result = qa_codegen.generate(session, qa_codegen.PLAYWRIGHT)
    except qa_codegen.CodegenError as exc:
        unit.blocked = f"test generation failed: {exc}"
        return unit
    target = tests_dir / result["filename"]
    try:
        with open(target, "x", encoding=ENCODING) as handle:
            handle.write(result["code"])
    except OSError as exc:
        unit.blocked = f"cannot write the generated test {target.name}: {exc.strerror or 'refused'}"
        return unit
    unit.test = target.relative_to(root).as_posix()
    unit.steps = qa_session.reproduction_lines(session["steps"], len(session["steps"]) - 1)
    return unit


def _test_unit(unit: Unit, root: Path) -> Unit:
    try:
        unit.test = qa_suite.check_test_path(root, unit.source)
    except qa_suite.SuiteError as exc:
        unit.blocked = str(exc)
    return unit


def build_units(root: Path, slug: str, entries: list, sessions_dir: Path, tests_dir: Path) -> list:
    units = []
    for entry in entries:
        unit = _unit(slug, entry)
        if entry[qa_suite.KIND] == qa_suite.KIND_SESSION:
            units.append(_session_unit(unit, root, sessions_dir, tests_dir))
        else:
            units.append(_test_unit(unit, root))
    return units


# ------------------------------------------------------------------------------ Playwright config
def render_config(root: Path, exec_dir: Path, report: Path, options: RunOptions) -> str:
    use = dict(video=options.video, trace=options.trace)
    if options.base_url:
        use["baseURL"] = options.base_url
    config = dict(
        testDir=str(root), outputDir=str(exec_dir / "artifacts"),
        reporter=[["json", {"outputFile": str(report)}]], retries=options.retries,
        workers=options.workers, use=use)
    return ("// Written by qa-cli run for this execution only. The project's own Playwright config is not used.\n"
            "module.exports = " + json.dumps(config, indent=2) + ";\n")


def file_filter(root: Path, rel: str) -> str:
    """Playwright takes regular expressions: match exactly this file."""
    return re.escape(str(root / rel))


# ------------------------------------------------------------------------------ the JSON report
def _walk_specs(suites: list, found: dict) -> None:
    for suite in suites:
        for spec in suite.get("specs", []):
            found.setdefault(str(spec.get("file") or suite.get("file") or ""), []).append(spec)
        _walk_specs(suite.get("suites", []), found)


def read_report(path: Path):
    """Return (specs by file, report-level errors, project names) or None when there is no report."""
    try:
        report = json.loads(path.read_text(encoding=ENCODING))
    except (OSError, ValueError):
        return None
    if not isinstance(report, dict):
        return None
    found: dict = {}
    _walk_specs(report.get("suites", []), found)
    errors = [str(e.get("message", "")) for e in report.get("errors", []) if isinstance(e, dict)]
    projects = [str(p.get("name")) for p in (report.get("config") or {}).get("projects", []) if p.get("name")]
    return found, errors, projects


def _attachment_kind(item: dict):
    content = str(item.get("contentType", ""))
    name = str(item.get("name", ""))
    if content.startswith("video/"):
        return VIDEO
    if name == TRACE or content == "application/zip":
        return TRACE
    return SCREENSHOT if content.startswith("image/") else None


def collect_evidence(root: Path, artifacts: Path, specs: list) -> list:
    """Video, trace and screenshot paths (relative to the project) found inside this execution."""
    found = {kind: [] for kind in ARTIFACT_KINDS}
    for spec in specs:
        for test in spec.get(TESTS, []):
            for result in test.get("results", []):
                for item in result.get("attachments", []):
                    kind, raw = _attachment_kind(item), item.get("path")
                    if kind is None or not raw:
                        continue
                    path = Path(raw)
                    try:
                        rel = path.resolve().relative_to(artifacts.resolve()).as_posix()
                    except (OSError, ValueError):
                        continue
                    if path.is_file() and not path.is_symlink():
                        found[kind].append((artifacts / rel).relative_to(root).as_posix())
    return [p for kind in ARTIFACT_KINDS for p in sorted(set(found[kind]))]


def _spec_state(spec: dict) -> str:
    states = {test.get(STATUS) for test in spec.get(TESTS, [])}
    if "unexpected" in states:
        return STATE_FAILED
    if STATE_FLAKY in states:
        return STATE_FLAKY
    return STATE_SKIPPED if states <= {STATE_SKIPPED, None} else STATE_PASSED


def _first_error(specs: list) -> str:
    for spec in specs:
        for test in spec.get(TESTS, []):
            for result in test.get("results", []):
                if result.get(STATUS) in FAILED_RESULTS:
                    err = result.get("error") or (result.get("errors") or [{}])[0]
                    return clean_text(str(err.get("message") or result.get(STATUS)))
    return ""


def judge(unit: Unit, specs: list, report_errors: list, run_tail: str) -> tuple:
    """Return (status, note) for one unit from the specs Playwright reported for its file."""
    if unit.blocked:
        return BLOCKED, unit.blocked
    if not specs:
        detail = clean_text(" ".join(report_errors) or run_tail)
        return BLOCKED, "Playwright reported no result for this file." + (f" {detail}" if detail else "")
    states = [_spec_state(s) for s in specs]
    if STATE_FAILED in states:
        return FAIL, _first_error(specs)
    if all(state == STATE_SKIPPED for state in states):
        return NOT_EXECUTED, "Every test in this file was skipped."
    note = f"{states.count(STATE_FLAKY)} test(s) passed only after a retry (flaky)." if STATE_FLAKY in states else ""
    return PASS, note


# ------------------------------------------------------------------------------ results and findings
def build_finding(unit: Unit, note: str, evidence: list, exec_id: str, slug: str, stamp: str) -> dict:
    digest = hashlib.sha1(f"{exec_id}:{unit.id}".encode(ENCODING)).hexdigest()[:5]
    where = unit.test or unit.source
    return dict(
        id=f"QA-RUN-{exec_id[5:]}-{digest}", title=f"Suite test failed: {unit.label}",
        severity="high", severity_code="P1", category=CATEGORY, profile_id=None,
        location=where, actual=note or "The test failed.",
        expected="The recorded flow replays without errors.",
        reproduction=f"Run 'qa-cli run {slug}' and open {where}.",
        impact="A flow that was recorded as working no longer passes.",
        recommendation="Replay the session, compare it with the evidence and classify the cause "
                       "(product defect, test automation, environment or data).",
        evidence=evidence, created_at=stamp, scenario_id=unit.id)


def build_item(unit: Unit, status: str, note: str, evidence: list, finding_ids: list, stamp: str) -> dict:
    return dict(
        id=unit.id, category=CATEGORY, kind=unit.kind, label=unit.label, status=status,
        profile_id=None, route=None, scope_ids=[], requirement_id=NOT_AVAILABLE, criterion_id=None,
        origin=EXECUTOR, source=unit.source, preconditions="", steps=unit.steps, steps_gherkin=[],
        expected="", actual=note, evidence=evidence, finding_ids=finding_ids, bug_id=None,
        tested_at=stamp, tester=EXECUTOR, orphan=False)


def build_manifest(execution: dict, scope: dict, items: list, findings: list) -> dict:
    return dict(schema=MANIFEST_SCHEMA, generated_at=now(), execution=execution, scope=scope,
                items=items, findings=findings, bugs=[])


def _write_scenario(exec_dir: Path, item: dict) -> None:
    save_json(exec_dir / "scenarios" / scenario_dir_name(item["id"]) / "result.json", dict(
        scenario_id=item["id"], requirement_id=item["requirement_id"], status=item[STATUS],
        kind=item["kind"], label=item["label"], covers=[], evidence=item[EVIDENCE],
        notes=item["actual"], tested_at=item["tested_at"], bug_id=None))


# ------------------------------------------------------------------------------ the run itself
def new_execution_dir(executions_dir: Path) -> tuple:
    executions_dir.mkdir(parents=True, exist_ok=True)
    base = f"exec-{dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    execution_id, n = base, 1
    while True:
        try:
            (executions_dir / execution_id).mkdir()
            return execution_id, executions_dir / execution_id
        except FileExistsError:
            n += 1
            execution_id = f"{base}-{n}"


def _check_options(options: RunOptions) -> None:
    for name in (VIDEO, TRACE):
        if getattr(options, name) not in ARTIFACT_MODES:
            raise RunError(f"--{name} must be one of: {', '.join(ARTIFACT_MODES)}")
    if options.base_url and BASE_URL_RE.fullmatch(options.base_url) is None:
        raise RunError("--base-url must be an http(s) URL without spaces or quotes")
    if not 0 <= options.retries <= 5 or not 1 <= options.workers <= 16 or not 10 <= options.timeout <= 86400:
        raise RunError("--retries must be 0 to 5, --workers 1 to 16 and --timeout 10 to 86400 seconds")


def _execute(root: Path, exec_dir: Path, units: list, options: RunOptions, npx: str, runner) -> tuple:
    """Run Playwright once for every unit that has a test. Returns (report or None, run output tail)."""
    runnable = [u for u in units if u.test]
    if not runnable:
        return None, "No test could be prepared."
    runner_dir = exec_dir / "runner"
    runner_dir.mkdir()
    report = runner_dir / "playwright-report.json"
    config = runner_dir / "playwright.config.cjs"
    config.write_text(render_config(root, exec_dir, report, options), encoding=ENCODING)
    argv = [npx, "--no-install", "playwright", "test", "--config", str(config)]
    argv += [file_filter(root, u.test) for u in runnable]
    done = runner(argv, root, dict(os.environ), options.timeout)
    tail = clean_text((done.stderr or done.stdout), 600)
    if done.timed_out:
        tail = f"The runner exceeded the {options.timeout} second limit and was stopped."
        return None, tail
    return read_report(report), tail


def _judge_all(root: Path, exec_dir: Path, units: list, parsed, tail: str, slug: str, exec_id: str) -> tuple:
    specs_by_file, report_errors = (parsed[0], parsed[1]) if parsed else ({}, [])
    stamp, items, findings = now(), [], []
    for unit in units:
        specs = specs_by_file.get(unit.test or "", [])
        status, note = judge(unit, specs, report_errors, tail)
        evidence = collect_evidence(root, exec_dir / "artifacts", specs) if specs else []
        finding_ids = []
        if status == FAIL:
            finding = build_finding(unit, note, evidence, exec_id, slug, stamp)
            findings.append(finding)
            finding_ids.append(finding["id"])
        items.append(build_item(unit, status, note, evidence, finding_ids, stamp))
    return items, findings


def run_suite(root: Path, suite: dict, sessions_dir: Path, executions_dir: Path, options: RunOptions,
              meta: dict, runner=run_process) -> dict:
    """Run a suite and write the execution. Returns {execution_id, counts, exit_code, manifest}."""
    _check_options(options)
    entries = qa_suite.select_entries(suite, options.tag)
    if not entries:
        raise RunError(f"suite '{suite['slug']}' has no entries" + (f" tagged '{options.tag}'" if options.tag else ""))
    npx = find_npx()
    env = dict(os.environ)
    version = preflight(npx, root, env, runner)
    exec_id, exec_dir = new_execution_dir(executions_dir)
    started = now()
    scope = meta["scope"]
    execution = dict(
        execution_id=exec_id, scope={k: scope.get(k, "") for k in ("type", "id", "title")},
        project=meta["project"], branch=meta["branch"], commit=meta["commit"], environment={},
        base_url=options.base_url or NOT_AVAILABLE, started_at=started, finished_at=None,
        executor=EXECUTOR, test_framework=qa_codegen.PLAYWRIGHT, browser=NOT_AVAILABLE,
        browser_version=NOT_AVAILABLE, status="in_progress", suite=suite["slug"],
        runner={"name": qa_codegen.PLAYWRIGHT, "version": version})
    save_json(exec_dir / "execution.json", execution)
    tests_dir = exec_dir / TESTS
    tests_dir.mkdir()
    save_json(tests_dir / "package.json", GENERATED_PACKAGE)
    units = build_units(root, suite["slug"], entries, sessions_dir, tests_dir)
    parsed, tail = _execute(root, exec_dir, units, options, npx, runner)
    items, findings = _judge_all(root, exec_dir, units, parsed, tail, suite["slug"], exec_id)
    for item in items:
        item["scope_ids"] = list(meta.get("scope_ids", []))
        _write_scenario(exec_dir, item)
    counts = {status: sum(1 for i in items if i[STATUS] == status) for status in STATUS_ORDER}
    if parsed and parsed[2]:
        execution["browser"] = ",".join(parsed[2])
    execution.update(finished_at=now(), counts=counts, status="COMPLETED" if parsed else "BLOCKED")
    save_json(exec_dir / "execution.json", execution)
    save_json(exec_dir / "scope.json", scope)
    save_json(exec_dir / "environment.json", dict(
        branch=meta["branch"], commit=meta["commit"], base_url=execution["base_url"],
        browser=execution["browser"], browser_version=NOT_AVAILABLE, environment={}))
    manifest = build_manifest(execution, scope, items, findings)
    save_json(exec_dir / "manifest.json", manifest)
    clean = counts[PASS] == len(items)
    return dict(
        execution_id=exec_id, counts=counts, exit_code=EXIT_OK if clean else EXIT_FAILED,
        manifest=(exec_dir / "manifest.json").relative_to(root).as_posix(),
        failures=[i for i in items if i[STATUS] != PASS], tail=tail)


def summary_line(result: dict, slug: str) -> str:
    counts = " ".join(f"{k}={v}" for k, v in result["counts"].items())
    return f"execution {result['execution_id']} finished: suite={slug} {counts} manifest={result['manifest']}"


def report_failures(result: dict, stream=None) -> None:
    stream = stream or sys.stderr
    for item in result["failures"]:
        print(f"{item[STATUS]}: {item['label']}: {item['actual'] or 'no detail'}", file=stream)
