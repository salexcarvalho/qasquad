#!/usr/bin/env python3
"""Validates the recorded-session fixture against docs/schemas/session-1.schema.json.

Only the Python standard library is used: the schema relies on a small, fixed subset of JSON
Schema keywords, implemented by `plugins/qa-squad/bin/qa_jsonschema.py`, which `qa-cli session
validate` reuses.
"""
from __future__ import annotations

import copy
import hashlib
import json
import sys
from pathlib import Path

PKG = Path(__file__).resolve().parents[1]
SCHEMA_FILE = PKG / "docs" / "schemas" / "session-1.schema.json"
FIXTURE = PKG / "tests" / "fixtures" / "sessions" / "sample-login"

PLUGIN_BIN = PKG / "plugins" / "qa-squad" / "bin"
PLUGIN_SCHEMA_FILE = PLUGIN_BIN / "templates" / "session-1.schema.json"
sys.path.insert(0, str(PLUGIN_BIN))
import qa_jsonschema  # noqa: E402  (the validator shipped with the plugin)

SCHEMA = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))

class Failure(Exception):
    pass


def check(condition, message):
    if not condition:
        raise Failure(message)


# ------------------------------------------------------------------ validator
def validate(value, schema, path="$"):
    """Return a list of 'path: message' strings; an empty list means valid."""
    return qa_jsonschema.validate(SCHEMA, value, schema, path)


def validate_def(value, name):
    return qa_jsonschema.validate_def(SCHEMA, value, name)


# ------------------------------------------------------------------ fixture loading
def load_json(name):
    return json.loads((FIXTURE / name).read_text(encoding="utf-8"))


def load_console():
    text = (FIXTURE / "console.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


# ------------------------------------------------------------------ tests
def test_schema_declares_expected_definitions():
    check(SCHEMA["$schema"].endswith("2020-12/schema"), "schema must declare draft 2020-12")
    for name in ("meta", "steps", "consoleEntry", "har"):
        check(name in SCHEMA["$defs"], f"missing definition {name}")
    check(SCHEMA["$defs"]["schemaId"]["const"] == "qa-squad/session/1", "wrong schema id")


def test_plugin_ships_an_identical_copy_of_the_schema():
    check(PLUGIN_SCHEMA_FILE.read_bytes() == SCHEMA_FILE.read_bytes(),
          "plugins/qa-squad/bin/templates/session-1.schema.json must equal docs/schemas/session-1.schema.json")


def test_fixture_meta_is_valid():
    errors = validate_def(load_json("meta.json"), "meta")
    check(not errors, f"meta.json invalid: {errors}")


def test_fixture_steps_are_valid():
    errors = validate_def(load_json("steps.json"), "steps")
    check(not errors, f"steps.json invalid: {errors}")


def test_fixture_console_lines_are_valid():
    lines = load_console()
    check(lines, "console.jsonl must not be empty")
    for index, line in enumerate(lines):
        errors = validate_def(line, "consoleEntry")
        check(not errors, f"console.jsonl line {index + 1} invalid: {errors}")


def test_fixture_har_is_valid():
    errors = validate_def(load_json("network.har"), "har")
    check(not errors, f"network.har invalid: {errors}")


def test_fixture_references_resolve():
    step_count = len(load_json("steps.json")["steps"])
    for line in load_console():
        ref = line.get("step_ref")
        check(ref is None or ref < step_count, f"console step_ref {ref} out of range")
    for entry in load_json("network.har")["log"]["entries"]:
        ref = entry.get("_qa_step_ref")
        check(ref is None or ref < step_count, f"HAR _qa_step_ref {ref} out of range")


def test_fixture_checksums_match():
    sums = (FIXTURE / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    check(sums, "SHA256SUMS must not be empty")
    for line in sums:
        digest, _, name = line.partition("  ")
        actual = hashlib.sha256((FIXTURE / name).read_bytes()).hexdigest()
        check(actual == digest, f"checksum mismatch for {name}")


def test_fixture_is_synthetic_and_masked():
    check(not (FIXTURE / "video.webm").exists(), "fixture must not ship a video binary")
    har = (FIXTURE / "network.har").read_text(encoding="utf-8")
    check("Bearer" not in har, "fixture HAR must not contain bearer tokens")
    for entry in load_json("network.har")["log"]["entries"]:
        for header in entry["request"]["headers"] + entry["response"]["headers"]:
            if header["name"].lower() in ("authorization", "cookie", "set-cookie"):
                check(header["value"] == "<redacted>", f"unredacted {header['name']}")
    passwords = [s for s in load_json("steps.json")["steps"] if s.get("name") == "Password"]
    check(passwords and all(s["value"] == "<masked>" for s in passwords), "password not masked")


def test_missing_required_field_is_rejected_with_path():
    meta = load_json("meta.json")
    del meta["title"]
    errors = validate_def(meta, "meta")
    check(any(e.startswith("$.title:") for e in errors), f"expected a $.title error, got {errors}")


def test_invalid_step_type_is_rejected_with_path():
    steps = copy.deepcopy(load_json("steps.json"))
    steps["steps"][2]["type"] = "teleport"
    errors = validate_def(steps, "steps")
    check(any(e.startswith("$.steps[2].type:") for e in errors), f"got {errors}")


def test_wrong_schema_id_and_unknown_meta_field_are_rejected():
    meta = load_json("meta.json")
    meta["schema"] = "qa-squad/session/2"
    meta["surprise"] = True
    errors = validate_def(meta, "meta")
    check(any(e.startswith("$.schema:") for e in errors), f"schema id not rejected: {errors}")
    check(any(e.startswith("$.surprise:") for e in errors), f"unknown field not rejected: {errors}")


def test_console_level_and_types_are_enforced():
    bad_level = {"ts": "2026-12-15T10:00:00Z", "level": "fatal", "text": "x"}
    check(validate_def(bad_level, "consoleEntry"), "unknown level must be rejected")
    bad_ref = {"ts": "2026-12-15T10:00:00Z", "level": "log", "text": "x", "step_ref": True}
    check(validate_def(bad_ref, "consoleEntry"), "boolean must not pass as integer")


def test_video_offset_accepts_integer_and_rejects_negative():
    steps = copy.deepcopy(load_json("steps.json"))
    steps["steps"][1]["video_offset_ms"] = 1500
    check(not validate_def(steps, "steps"), "integer offset must be valid")
    steps["steps"][1]["video_offset_ms"] = -1
    errors = validate_def(steps, "steps")
    check(any(".video_offset_ms:" in e for e in errors), f"negative offset not rejected: {errors}")


def test_har_requires_version_1_2():
    har = copy.deepcopy(load_json("network.har"))
    har["log"]["version"] = "1.1"
    check(validate_def(har, "har"), "HAR version other than 1.2 must be rejected")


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
        except Exception as exc:  # noqa: BLE001
            failures.append(fn.__name__)
            print(f"  ERROR {fn.__name__}: {exc!r}")
    print(f"session schema tests: {len(TESTS) - len(failures)}/{len(TESTS)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
