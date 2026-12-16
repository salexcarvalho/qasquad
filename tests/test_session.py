#!/usr/bin/env python3
"""Behavioral tests for `qa-cli session ...` and the `qa_session` module.

Covers import (ZIP and folder, idempotency, hostile archives), validation, the mask-check gate
(including secret-leak cases) and the step to bug conversion. Fixtures are synthetic and use
`example.com` only. Failures are reported with explicit checks, not bare `assert`.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

PKG = Path(__file__).resolve().parents[1]
BIN = PKG / "plugins" / "qa-squad" / "bin"
CLI = BIN / "qa-cli"
FIXTURE = PKG / "tests" / "fixtures" / "sessions" / "sample-login"
sys.path.insert(0, str(BIN))
import qa_session  # noqa: E402

STEPS = "steps.json"
HAR = "network.har"
CONSOLE = "console.jsonl"
SESSION_ID = "sample-login"
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dBjftJeZ4CVPmB92K27uhbUJU1p1r"


class Failure(Exception):
    pass


def check(condition, message):
    if not condition:
        raise Failure(message)


def run(root, *args):
    env = dict(os.environ)
    env["CLAUDE_PROJECT_DIR"] = str(root)
    return subprocess.run([sys.executable, str(CLI), *args], env=env, text=True, capture_output=True)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, data):
    Path(path).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def make_session(parent, mutate=None, name=SESSION_ID):
    """Copy the fixture to `parent/name`, apply `mutate(path)`, then rewrite SHA256SUMS."""
    dest = Path(parent) / name
    shutil.copytree(FIXTURE, dest)
    if mutate:
        mutate(dest)
    qa_session.write_checksums(dest)
    return dest


def staged(root, mutate=None, sub="src"):
    """Like make_session, inside a fresh sub folder of `root` so it never collides with `.qa`."""
    folder = Path(root) / sub
    folder.mkdir(exist_ok=True)
    return make_session(folder, mutate)


def zip_session(session_dir, zip_path, wrap=True, extra=None):
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for file in sorted(Path(session_dir).rglob("*")):
            if file.is_file():
                rel = file.relative_to(session_dir).as_posix()
                zf.write(file, f"{Path(session_dir).name}/{rel}" if wrap else rel)
        for name, data in (extra or {}).items():
            zf.writestr(name, data)
    return Path(zip_path)


def edit_har(fn):
    def mutate(path):
        har = read_json(path / HAR)
        fn(har["log"]["entries"])
        write_json(path / HAR, har)
    return mutate


def edit_steps(fn):
    def mutate(path):
        doc = read_json(path / STEPS)
        fn(doc["steps"])
        write_json(path / STEPS, doc)
    return mutate


def edit_meta(fn):
    def mutate(path):
        meta = read_json(path / "meta.json")
        fn(meta)
        write_json(path / "meta.json", meta)
    return mutate


def append_console(entry):
    def mutate(path):
        with (path / CONSOLE).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
    return mutate


# ------------------------------------------------------------------ import
def test_import_zip_creates_session_and_is_idempotent():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        archive = zip_session(FIXTURE, root / "qa-session-sample-login.zip")
        first = run(root, "session", "import", str(archive))
        check(first.returncode == 0, f"import failed: {first.stderr}{first.stdout}")
        check(first.stdout.strip() == f"imported:{SESSION_ID}", f"unexpected output {first.stdout!r}")
        check((root / ".qa" / "sessions" / SESSION_ID / "meta.json").exists(), "session not stored")
        check((root / ".qa" / "sessions" / SESSION_ID / "SHA256SUMS").exists(), "checksums missing")
        again = run(root, "session", "import", str(archive))
        check(again.returncode == 0 and again.stdout.strip() == f"unchanged:{SESSION_ID}",
              f"re-import must be idempotent, got {again.stdout!r} {again.stderr}")
        check(run(root, "session", "validate", SESSION_ID).returncode == 0, "imported session must validate")


def test_import_accepts_zip_without_wrapper_folder_and_plain_directory():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        flat = zip_session(FIXTURE, root / "flat.zip", wrap=False)
        check(run(root, "session", "import", str(flat)).returncode == 0, "flat ZIP must import")
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        check(run(root, "session", "import", str(FIXTURE)).returncode == 0, "folder must import")


def test_import_conflicting_content_needs_force():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        run(root, "session", "import", str(FIXTURE))
        changed = staged(root, lambda p: write_json(p / "meta.json", {
            **read_json(p / "meta.json"), "title": "Changed title"}))
        refused = run(root, "session", "import", str(changed))
        check(refused.returncode == 2 and "--force" in refused.stderr, f"must refuse: {refused.stderr}")
        forced = run(root, "session", "import", str(changed), "--force")
        check(forced.stdout.strip() == f"replaced:{SESSION_ID}", f"force must replace: {forced.stdout}")
        meta = read_json(root / ".qa" / "sessions" / SESSION_ID / "meta.json")
        check(meta["title"] == "Changed title", "replacement content not stored")


def test_import_rejects_hostile_archives():
    cases = {
        "parent traversal": {"../evil.txt": "x"},
        "absolute path": {"/etc/evil.txt": "x"},
        "backslash path": {"..\\evil.txt": "x"},
        "unexpected file": {f"{SESSION_ID}/run.sh": "echo hi"},
        "bad frame name": {f"{SESSION_ID}/frames/shell.sh": "x"},
    }
    for label, extra in cases.items():
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            archive = zip_session(staged(root), root / "bad.zip", extra=extra)
            result = run(root, "session", "import", str(archive))
            check(result.returncode == 2, f"{label}: hostile archive must be refused, got {result.stdout}")
            check(not (root / ".qa" / "sessions" / SESSION_ID).exists(), f"{label}: nothing may be stored")
            leftovers = [p.name for p in (root / ".qa" / "sessions").iterdir()] if (root / ".qa" / "sessions").exists() else []
            check(not leftovers, f"{label}: staging folder must be cleaned up, found {leftovers}")


def test_import_rejects_symlink_member_and_oversize_and_garbage():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        link = zipfile.ZipInfo(f"{SESSION_ID}/frames/step-1.png")
        link.external_attr = (0o120777 << 16)
        archive = root / "link.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr(link, "/etc/passwd")
        check(run(root, "session", "import", str(archive)).returncode == 2, "symlink member must be refused")
        good = zip_session(FIXTURE, root / "good.zip")
        big = run(root, "session", "import", str(good), "--max-mb", "0")
        check(big.returncode == 2 and "larger" in big.stderr, f"size limit must apply: {big.stderr}")
        junk = root / "junk.zip"
        junk.write_bytes(b"not a zip")
        check(run(root, "session", "import", str(junk)).returncode == 2, "garbage must be refused")
        missing = run(root, "session", "import", str(root / "nope.zip"))
        check(missing.returncode == 2, "missing source must be refused")


def test_import_rejects_tampered_or_unlisted_content():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        src = staged(root)
        archive = zip_session(src, root / "t.zip")
        tampered = root / "tampered.zip"
        with zipfile.ZipFile(archive) as zin, zipfile.ZipFile(tampered, "w") as zout:
            for info in zin.infolist():
                data = zin.read(info.filename)
                if info.filename.endswith("console.jsonl"):
                    data += b'{"ts": "2026-12-15T10:00:09.000Z", "level": "log", "text": "late"}\n'
                zout.writestr(info.filename, data)
        result = run(root, "session", "import", str(tampered))
        check(result.returncode == 2 and "checksum mismatch" in result.stderr, f"got {result.stderr}")
        nosums = root / "nosums.zip"
        with zipfile.ZipFile(archive) as zin, zipfile.ZipFile(nosums, "w") as zout:
            for info in zin.infolist():
                if not info.filename.endswith("SHA256SUMS"):
                    zout.writestr(info.filename, zin.read(info.filename))
        result = run(root, "session", "import", str(nosums))
        check(result.returncode == 2 and "SHA256SUMS" in result.stderr, "ZIP without SHA256SUMS must be refused")


def test_import_warns_but_stores_session_with_unmasked_values():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        leaky = staged(root, append_console({"ts": "2026-12-15T10:00:09.000Z", "level": "log",
                                             "text": f"auth {JWT}", "step_ref": 5}))
        result = run(root, "session", "import", str(leaky))
        check(result.returncode == 0 and "warning" in result.stderr, f"must warn: {result.stderr}")
        check(run(root, "session", "mask-check", SESSION_ID).returncode == 2, "mask-check must fail")


# ------------------------------------------------------------------ validate
def validate_errors(mutate, **kwargs):
    with tempfile.TemporaryDirectory() as d:
        path = make_session(d, mutate)
        return qa_session.validate_session(path, **kwargs)


def test_validate_passes_for_fixture():
    check(qa_session.validate_session(FIXTURE) == [], "fixture must validate")
    with tempfile.TemporaryDirectory() as d:
        result = run(d, "session", "validate", str(FIXTURE))
        check(result.returncode == 0 and "PASS" in result.stdout, result.stdout)


def test_validate_rejects_missing_required_field_with_path():
    def mutate(path):
        meta = read_json(path / "meta.json")
        del meta["title"]
        write_json(path / "meta.json", meta)
    errors = validate_errors(mutate)
    check(any(e.startswith("meta.json.title:") for e in errors), f"got {errors}")


def test_validate_requires_selectors_role_and_name_on_element_steps():
    def mutate(path):
        steps = read_json(path / STEPS)
        del steps["steps"][4]["selectors"]
        del steps["steps"][4]["name"]
        write_json(path / STEPS, steps)
    errors = validate_errors(mutate)
    check(any("$.steps[4].selectors" in e for e in errors), f"got {errors}")
    check(any("$.steps[4].name" in e for e in errors), f"got {errors}")


def test_validate_rejects_unknown_schema_version_with_clear_message():
    def mutate(path):
        meta = read_json(path / "meta.json")
        meta["schema"] = "qa-squad/session/2"
        write_json(path / "meta.json", meta)
    errors = validate_errors(mutate)
    check(len(errors) == 1 and "unsupported schema version 'qa-squad/session/2'" in errors[0], f"got {errors}")


def test_validate_checks_references_video_and_ai_assertions():
    errors = validate_errors(append_console({"ts": "2026-12-15T10:00:09.000Z", "level": "log",
                                             "text": "x", "step_ref": 99}))
    check(any("step_ref 99 is out of range" in e for e in errors), f"got {errors}")
    errors = validate_errors(edit_har(lambda entries: entries[0].update({"_qa_step_ref": 50})))
    check(any("_qa_step_ref" in e for e in errors), f"got {errors}")

    def video_without_file(path):
        meta = read_json(path / "meta.json")
        meta["capture"]["video"] = True
        write_json(path / "meta.json", meta)
    errors = validate_errors(video_without_file)
    check(any("video.webm" in e for e in errors), f"got {errors}")

    def offset_without_video(steps):
        steps[1]["video_offset_ms"] = 10
    errors = validate_errors(edit_steps(offset_without_video))
    check(any("video_offset_ms" in e for e in errors), f"got {errors}")

    def ai_confirmed(steps):
        steps[5]["assertions"].append({"type": "text", "expected": "Welcome", "source": "ai", "confirmed": True})
    errors = validate_errors(edit_steps(ai_confirmed))
    check(any("must be false for source 'ai'" in e for e in errors), f"got {errors}")


def test_validate_reports_broken_json_and_console_line():
    def mutate(path):
        (path / CONSOLE).write_text("{not json}\n", encoding="utf-8")
        (path / STEPS).write_text("[", encoding="utf-8")
    errors = validate_errors(mutate)
    check(any(e.startswith("console.jsonl line 1: invalid JSON") for e in errors), f"got {errors}")
    check(any(e.startswith("steps.json: invalid JSON") for e in errors), f"got {errors}")


def test_validate_checksums_mismatch_and_require_flag():
    with tempfile.TemporaryDirectory() as d:
        path = make_session(d)
        (path / CONSOLE).write_text((path / CONSOLE).read_text() + "\n", encoding="utf-8")
        errors = qa_session.validate_session(path)
        check(any("console.jsonl: checksum mismatch" in e for e in errors), f"got {errors}")
        (path / "SHA256SUMS").unlink()
        check(qa_session.validate_session(path) == [], "missing SHA256SUMS is fine unless required")
        errors = qa_session.validate_session(path, require_checksums=True)
        check(any("SHA256SUMS" in e for e in errors), f"got {errors}")
        result = run(d, "session", "validate", str(path), "--require-checksums")
        check(result.returncode == 2, "--require-checksums must fail without SHA256SUMS")


# ------------------------------------------------------------------ mask-check
def mask_rules(mutate):
    with tempfile.TemporaryDirectory() as d:
        return [f["rule"] for f in qa_session.scan_masking(make_session(d, mutate))]


def test_mask_check_passes_on_clean_fixture():
    check(qa_session.scan_masking(FIXTURE) == [], "clean fixture must pass")
    with tempfile.TemporaryDirectory() as d:
        result = run(d, "session", "mask-check", str(FIXTURE))
        check(result.returncode == 0 and "PASS" in result.stdout, result.stdout)


def test_mask_check_fails_on_unredacted_authorization_header():
    def mutate(entries):
        entries[1]["request"]["headers"].append({"name": "Authorization", "value": "Bearer abc"})
    with tempfile.TemporaryDirectory() as d:
        path = make_session(d, edit_har(mutate))
        result = run(d, "session", "mask-check", str(path))
        check(result.returncode == 2, "unredacted Authorization must fail the check")
        check("unredacted-header" in result.stdout, result.stdout)
        check("Bearer abc" not in result.stdout, "the report must never print the secret value")


def test_mask_check_detects_each_leak_shape():
    def header(name):
        def mutate(entries):
            entries[0]["response"]["headers"].append({"name": name, "value": "plain-value"})
        return edit_har(mutate)
    for name in ("Cookie", "Set-Cookie", "Proxy-Authorization", "X-API-Key", "X-Auth-Token"):
        check("unredacted-header" in mask_rules(header(name)), f"{name} must be flagged")

    def query(entries):
        entries[0]["request"]["url"] = "https://example.com/login?next=/home&access_token=abc123"
    check("unredacted-query-parameter" in mask_rules(edit_har(query)), "token query must be flagged")

    def redacted_query(entries):
        entries[0]["request"]["url"] = "https://example.com/login?access_token=<redacted>&q=1"
    check(mask_rules(edit_har(redacted_query)) == [], "redacted query must pass")

    def body(entries):
        entries[1]["request"]["postData"] = {"mimeType": "application/json",
                                             "text": json.dumps({"user": "u", "password": "hunter2"})}
    check("unmasked-body-field" in mask_rules(edit_har(body)), "password JSON field must be flagged")

    def masked_body(entries):
        entries[1]["request"]["postData"] = {"mimeType": "application/json",
                                             "text": json.dumps({"password": "<masked>"})}
    check(mask_rules(edit_har(masked_body)) == [], "masked body field must pass")

    def cookie(entries):
        entries[1]["request"]["cookies"] = [{"name": "sid", "value": "abc"}]
    check("unredacted-cookie" in mask_rules(edit_har(cookie)), "cookie value must be flagged")


def test_mask_check_detects_values_in_steps_and_console():
    def password_step(steps):
        steps[3]["value"] = "hunter2"
    rules = mask_rules(edit_steps(password_step))
    check("sensitive-field-value" in rules, f"unmasked password step must be flagged, got {rules}")

    def flagged_but_valued(steps):
        steps[2]["masked"] = True
    check("masked-step-with-value" in mask_rules(edit_steps(flagged_but_valued)), "masked flag with value")

    def jwt_in_value(steps):
        steps[2]["value"] = JWT
    check("jwt" in mask_rules(edit_steps(jwt_in_value)), "JWT in a step value must be flagged")

    leak = {"ts": "2026-12-15T10:00:09.000Z", "level": "error", "text": f"Request failed Authorization: Bearer {JWT}"}
    check("jwt" in mask_rules(append_console(leak)), "JWT in console must be flagged")
    assign = {"ts": "2026-12-15T10:00:09.000Z", "level": "log", "text": "debug password=hunter2xyz9"}
    check("secret-assignment" in mask_rules(append_console(assign)), "password assignment must be flagged")
    benign = {"ts": "2026-12-15T10:00:09.000Z", "level": "log", "text": "Invalid token: expired"}
    check(mask_rules(append_console(benign)) == [], "plain words after a key must not be flagged")


def test_mask_check_decodes_query_names_and_flags_url_userinfo():
    def encoded(entries):
        entries[0]["request"]["url"] = "https://example.com/login?%74oken=abc123secret&q=1"
    check("unredacted-query-parameter" in mask_rules(edit_har(encoded)), "encoded token name must be flagged")

    def encoded_listed(entries):
        entries[0]["request"]["queryString"] = [{"name": "access%5Ftoken", "value": "abc123secret"}]
    check("unredacted-query-parameter" in mask_rules(edit_har(encoded_listed)), "encoded queryString name")

    def encoded_safe(entries):
        entries[0]["request"]["url"] = "https://example.com/login?%74oken=%3Credacted%3E"
    check(mask_rules(edit_har(encoded_safe)) == [], "encoded redacted value must pass")

    def step_query(steps):
        steps[1]["url"] = "https://example.com/login?%74oken=abc123secret"
    rules = mask_rules(edit_steps(step_query))
    check("unredacted-query-parameter" in rules, f"step.url query must be flagged, got {rules}")

    def step_userinfo(steps):
        steps[1]["url"] = "https://admin:hunter2@example.com/login"
    check("url-userinfo" in mask_rules(edit_steps(step_userinfo)), "step.url userinfo must be flagged")

    def start_userinfo(meta):
        meta["start_url"] = "https://admin:hunter2@example.com/login"
    check("url-userinfo" in mask_rules(edit_meta(start_userinfo)), "meta.start_url userinfo must be flagged")

    def start_query(meta):
        meta["start_url"] = "https://example.com/login?%61pi_key=abc123secret"
    check("unredacted-query-parameter" in mask_rules(edit_meta(start_query)), "meta.start_url query")

    def har_userinfo(entries):
        entries[0]["request"]["url"] = "https://admin:hunter2@example.com/login"
    check("url-userinfo" in mask_rules(edit_har(har_userinfo)), "HAR url userinfo must be flagged")


def test_to_bug_refuses_userinfo_url_in_step_and_start_url():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        def leak(steps):
            steps[1]["url"] = "https://admin:hunter2@example.com/login"
        run(root, "session", "import", str(staged(root, edit_steps(leak))))
        check(run(root, "session", "mask-check", SESSION_ID).returncode == 2, "mask-check must fail")
        refused = run(root, "session", "to-bug", SESSION_ID, "--step", "5")
        check(refused.returncode == 2 and not bug_dirs(root), f"to-bug must refuse: {refused.stderr}")


def test_to_bug_sanitizes_summary_and_reproduction_lines():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        run(root, "session", "import", str(FIXTURE))
        result = run(root, "session", "to-bug", SESSION_ID, "--step", "5",
                     "--summary", "Login fails with password=hunter2xyz9 in the form")
        check(result.returncode == 0, f"to-bug failed: {result.stderr}")
        bug = read_json(root / "docs" / "qa" / "bugs" / result.stdout.strip() / "bug.json")
        check("hunter2xyz9" not in bug["summary"] and "***REDACTED***" in bug["summary"], bug["summary"])
        check("hunter2xyz9" not in json.dumps(bug), "secret must not reach bug.json")


def symlink_session(root):
    """Import the fixture, then plant `frames/step-5.png` as a link to a file outside the session."""
    run(root, "session", "import", str(FIXTURE))
    session = Path(root) / ".qa" / "sessions" / SESSION_ID
    (session / "frames").mkdir()
    link = session / "frames" / "step-5.png"
    try:
        os.symlink("/etc/hostname", link)
    except (AttributeError, NotImplementedError, OSError):
        return None
    return session


def test_symlinked_screenshot_is_refused():
    if not hasattr(os, "symlink"):
        return
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        session = symlink_session(root)
        if session is None:
            return
        check(qa_session.frame_for_step(session, 5) is None, "frame_for_step must not return a symlink")
        check(any("symbolic link" in e for e in qa_session.validate_session(session)),
              "validate_session must flag the symlink")
        for args in (("show", SESSION_ID), ("steps", SESSION_ID)):
            out = run(root, "session", *args)
            check(out.returncode != 0, f"session {args[0]} must refuse a session with a symlink")
        refused = run(root, "session", "to-bug", SESSION_ID, "--step", "5")
        check(refused.returncode == 2 and not bug_dirs(root), f"to-bug must refuse: {refused.stderr}")
        check(not (root / "docs" / "qa" / "evidence").exists(), "nothing may be copied out")


def test_import_rejects_symlinked_screenshot_in_directory():
    if not hasattr(os, "symlink"):
        return
    with tempfile.TemporaryDirectory() as d:
        src = staged(Path(d))
        (src / "frames").mkdir()
        try:
            os.symlink("/etc/hostname", src / "frames" / "step-5.png")
        except (NotImplementedError, OSError):
            return
        out = run(d, "session", "import", str(src))
        check(out.returncode != 0 and "symbolic link" in out.stderr + out.stdout, "import must refuse symlink")


# ------------------------------------------------------------------ list, show, steps
def test_list_show_steps_commands():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        empty = run(root, "session", "list")
        check(empty.returncode == 0 and "No sessions" in empty.stdout, empty.stdout)
        run(root, "session", "import", str(FIXTURE))
        listed = json.loads(run(root, "session", "list", "--json").stdout)
        check(listed["total"] == 1 and listed["sessions"][0]["steps"] == 6, f"got {listed}")
        shown = json.loads(run(root, "session", "show", SESSION_ID, "--json").stdout)
        check(shown["requests"] == 4 and len(shown["failure_signals"]) == 2, f"got {shown}")
        steps = json.loads(run(root, "session", "steps", SESSION_ID, "--json").stdout)["steps"]
        check(steps[5]["failures"] == 2 and steps[2]["console"] == 1, f"got {steps}")
        missing = run(root, "session", "show", "nope")
        check(missing.returncode != 0, "unknown session must fail")


# ------------------------------------------------------------------ to-bug
def bug_dirs(root):
    base = Path(root) / "docs" / "qa" / "bugs"
    return sorted(base.iterdir()) if base.exists() else []


def test_to_bug_creates_bug_with_evidence_and_valid_listing():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        def add_frame(path):
            (path / "frames").mkdir()
            (path / "frames" / "step-5.png").write_bytes(b"\x89PNG fake")
        run(root, "session", "import", str(staged(root, add_frame)))
        result = run(root, "session", "to-bug", SESSION_ID, "--step", "5", "--severity", "high",
                     "--expected", "Widgets load")
        check(result.returncode == 0, f"to-bug failed: {result.stderr}{result.stdout}")
        bug_id = result.stdout.strip()
        bug = read_json(root / "docs" / "qa" / "bugs" / bug_id / "bug.json")
        check(bug["severity"] == "high" and bug["source"]["step"] == 5, f"bug fields wrong: {bug}")
        evidence = bug["evidence"]
        check(any("/console/" in e for e in evidence), f"console excerpt missing: {evidence}")
        check(any("/network/" in e for e in evidence), f"requests missing: {evidence}")
        check(any("/screenshots/" in e for e in evidence), f"screenshot missing: {evidence}")
        for rel in evidence:
            check((root / rel).exists(), f"evidence file not written: {rel}")
        requests = read_json(root / [e for e in evidence if "/network/" in e][0])
        check(requests[0]["status"] == 500, "failing request must come first")
        report = (root / "docs" / "qa" / "bugs" / bug_id / "BUG-REPORT.md").read_text(encoding="utf-8")
        for needle in ("## Recorded session", "[step 5]", "Widgets load", "HTTP 500 on GET"):
            check(needle in report, f"BUG-REPORT.md lacks {needle!r}")
        check("<masked>" in report and "hunter" not in report, "masked value must stay masked")
        listing = run(root, "bugs-list", "--format", "json")
        check(json.loads(listing.stdout)["total"] == 1, "bug must show up in bugs-list")
        retest = run(root, "retest", "--bug", bug_id, "--execution", "exec-1", "--result", "PASS")
        check(retest.returncode == 0, f"retest must work on session bugs: {retest.stderr}")


def test_to_bug_refuses_leaky_invalid_and_out_of_range():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        run(root, "session", "import", str(FIXTURE))
        out = run(root, "session", "to-bug", SESSION_ID, "--step", "99")
        check(out.returncode != 0 and "does not exist" in (out.stderr + out.stdout), "bad step must fail")
        check(not bug_dirs(root), "no bug may be created for a bad step")
        session = root / ".qa" / "sessions" / SESSION_ID
        har = read_json(session / HAR)
        har["log"]["entries"][1]["request"]["headers"].append({"name": "Authorization", "value": "Bearer abc"})
        write_json(session / HAR, har)
        qa_session.write_checksums(session)
        refused = run(root, "session", "to-bug", SESSION_ID, "--step", "5")
        check(refused.returncode == 2 and "mask-check" in refused.stderr, f"leak must block: {refused.stderr}")
        check(not bug_dirs(root), "a leaky session must not produce a bug")
        (session / "meta.json").write_text("{}", encoding="utf-8")
        invalid = run(root, "session", "to-bug", SESSION_ID, "--step", "5")
        check(invalid.returncode == 2 and "invalid" in invalid.stderr, "invalid session must block")


def test_events_attributed_by_time_when_step_ref_is_missing():
    with tempfile.TemporaryDirectory() as d:
        path = make_session(d, append_console({"ts": "2026-12-15T10:00:09.500Z", "level": "error",
                                               "text": "late error without step"}))
        session = qa_session.load_session(path)
        console, _entries = qa_session.events_for_step(session, 5)
        check(any(c["text"] == "late error without step" for c in console), "time window must attribute it")
        console, _entries = qa_session.events_for_step(session, 1)
        check(not any(c["text"] == "late error without step" for c in console), "wrong step must not get it")


# ------------------------------------------------------------------ init --mode session
def test_init_mode_session_is_recorded_and_complete():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        check(run(root, "init", "--mode", "session").returncode == 0, "init --mode session must work")
        state = read_json(root / ".qa" / "run-state.json")
        check(state["mode"] == "session" and state["status"] == "active", f"state wrong: {state}")
        status = json.loads(run(root, "status", "--json").stdout)
        check(status["complete"] is True, "session mode must not be gated on coverage")
        check(run(root, "validate").returncode == 0, "validate must pass in session mode")
        check(run(root, "finish").returncode == 0, "finish must not need --force in session mode")
        bad = run(root, "init", "--mode", "bogus")
        check(bad.returncode != 0, "unknown mode must be rejected")


def test_schema_copy_shipped_with_plugin_is_identical():
    shipped = (BIN / "templates" / "session-1.schema.json").read_bytes()
    check(shipped == (PKG / "docs" / "schemas" / "session-1.schema.json").read_bytes(), "schema copies differ")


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
    print(f"session tests: {len(TESTS) - len(failures)}/{len(TESTS)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
