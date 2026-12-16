#!/usr/bin/env python3
"""Tests for `qa_editor.py`, `qa_manual.py` and the pinned selector of `qa_codegen.py`.

An edit must change `steps.json`, keep `SHA256SUMS` and every `step_ref` consistent, make the
regenerated test reflect it, and leave the folder untouched when it fails. Failures are reported
with explicit checks, not bare `assert`.
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

PKG = Path(__file__).resolve().parents[1]
BIN = PKG / "plugins" / "qa-squad" / "bin"
sys.path.insert(0, str(BIN))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import qa_codegen  # noqa: E402
import qa_editor  # noqa: E402
import qa_jsonschema  # noqa: E402
import qa_manual  # noqa: E402
import qa_session  # noqa: E402
import test_session as ts  # noqa: E402  (fixture helpers)

STEPS = qa_session.STEPS_FILE
CASE = qa_manual.MANUAL_CASE_FILE
BEARER = "Bearer abcdefghijklmnopqrstuvwxyz0123456789"
EMAIL_TEMPLATE = "{{faker.internet.email}}"
TITLE_ASSERTION = {"op": "add_assertion", "index": 5, "type": "title", "expected": "Dashboard"}


class Failure(Exception):
    pass


def check(condition, message):
    if not condition:
        raise Failure(message)


def raises(error, call, text=""):
    try:
        call()
    except error as exc:
        check(text in str(exc), f"error should mention {text!r}: {exc}")
        return
    raise Failure(f"expected {error.__name__}")


class Session:
    """A copy of the fixture in a temporary folder."""

    def __enter__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="qa-editor-test-"))
        self.root = ts.make_session(self.tmp)
        return self

    def __exit__(self, *_exc):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def steps(self):
        return ts.read_json(self.root / STEPS)["steps"]

    def code(self, framework="playwright"):
        return qa_codegen.generate(qa_session.load_session(self.root), framework)["code"]

    def snapshot(self):
        return {name: (self.root / name).read_bytes() for name in qa_session.list_session_files(self.root)}

    def valid(self):
        return qa_session.validate_session(self.root, require_checksums=True)


def with_refs(session):
    """Point a console line and a HAR entry at the Email step (index 2), the one a move shifts."""
    console = [json.loads(line) for line in (session.root / "console.jsonl").read_text().splitlines() if line]
    for entry in console:
        entry["step_ref"] = 2
    (session.root / "console.jsonl").write_text("\n".join(json.dumps(e) for e in console) + "\n")
    har = ts.read_json(session.root / "network.har")
    har["log"]["entries"][0]["_qa_step_ref"] = 2
    ts.write_json(session.root / "network.har", har)
    qa_session.write_checksums(session.root)
    check(not session.valid(), f"fixture with refs must stay valid: {session.valid()}")


# ------------------------------------------------------------------------------ operations
def test_move_reorders_steps_and_the_regenerated_test_follows():
    with Session() as s:
        before = s.code()
        qa_editor.edit(s.root, {"op": "move", "index": 3, "to": 2})
        names = [step.get("name") for step in s.steps()]
        check(names[2:4] == ["Password", "Email"], f"steps not reordered: {names}")
        check(not s.valid(), f"session must stay valid with fresh checksums: {s.valid()}")
        after = s.code()
        check(after != before and after.index("Password") < after.index("Email"), "test must follow the new order")


def test_move_keeps_every_step_ref_on_the_same_step():
    with Session() as s:
        with_refs(s)
        qa_editor.edit(s.root, {"op": "move", "index": 2, "to": 4})
        refs = [json.loads(line)["step_ref"] for line in (s.root / "console.jsonl").read_text().splitlines() if line]
        har_ref = ts.read_json(s.root / "network.har")["log"]["entries"][0]["_qa_step_ref"]
        check(set(refs) == {4} and har_ref == 4, f"refs must follow the Email step to 4: {refs} {har_ref}")
        check(s.steps()[4]["name"] == "Email", "the Email step is now at index 4")


def test_delete_removes_the_step_and_nulls_refs_to_it():
    with Session() as s:
        with_refs(s)
        result = qa_editor.edit(s.root, {"op": "delete", "index": 2})
        check(result["steps"] == 5, f"one step fewer: {result}")
        refs = [json.loads(line)["step_ref"] for line in (s.root / "console.jsonl").read_text().splitlines() if line]
        check(set(refs) == {None}, f"refs to a removed step become null: {refs}")
        check(not s.valid(), f"valid after delete: {s.valid()}")


def test_select_selector_pins_the_chosen_alternative_in_the_test():
    with Session() as s:
        check('getByTestId("login-submit")' in s.code(), "baseline uses the test id")
        qa_editor.edit(s.root, {"op": "select_selector", "index": 4, "alternative": 2})
        step = s.steps()[4]
        check(step["selectors"][0] == ["form > button"] and step["selector_pinned"] is True, f"pinned first: {step}")
        check(len(step["selectors"]) == 3, "no alternative is lost")
        check('page.locator("form > button").click()' in s.code(), "the pinned CSS selector must be generated")
        qa_editor.edit(s.root, {"op": "select_selector", "index": 4, "alternative": 0, "pinned": False})
        check("selector_pinned" not in s.steps()[4], "unpinning removes the flag")
        check(not s.valid(), "valid after unpin")


def test_pinned_aria_alternative_keeps_role_and_name():
    with Session() as s:
        qa_editor.edit(s.root, {"op": "select_selector", "index": 4, "alternative": 1})
        check('getByRole("button", { name: "Sign in" })' in s.code(), "an aria alternative means role and name")


def test_set_value_template_and_literal():
    with Session() as s:
        qa_editor.edit(s.root, {"op": "set_value", "index": 2, "value_template": EMAIL_TEMPLATE})
        check("faker.internet.email()" in s.code(), "Faker call expected in the test")
        qa_editor.edit(s.root, {"op": "set_value", "index": 2, "value_template": None, "value": "qa@example.com"})
        step = s.steps()[2]
        check("value_template" not in step and step["value"] == "qa@example.com", f"literal replaced: {step}")
        check('fill("qa@example.com")' in s.code(), "literal in the test")


def test_set_value_rejects_unknown_templates_masked_steps_and_other_step_types():
    with Session() as s:
        raises(qa_editor.EditError, lambda: qa_editor.edit(s.root, {"op": "set_value", "index": 2, "value_template": "{{faker.evil.call}}"}), "Faker")
        raises(qa_editor.EditError, lambda: qa_editor.edit(s.root, {"op": "set_value", "index": 2, "value_template": "x(); {{faker.internet.email}}"}), "Faker")
        raises(qa_editor.EditError, lambda: qa_editor.edit(s.root, {"op": "set_value", "index": 3, "value": "hunter2"}), "masked")
        raises(qa_editor.EditError, lambda: qa_editor.edit(s.root, {"op": "set_value", "index": 3, "value_template": EMAIL_TEMPLATE}), "masked")
        raises(qa_editor.EditError, lambda: qa_editor.edit(s.root, {"op": "set_value", "index": 4, "value": "x"}), "change step")
        raises(qa_editor.EditError, lambda: qa_editor.edit(s.root, {"op": "set_value", "index": 2}), "give value")


def test_secrets_are_refused_in_values_and_assertions():
    with Session() as s:
        before = s.snapshot()
        raises(qa_editor.EditError, lambda: qa_editor.edit(s.root, {"op": "set_value", "index": 2, "value": BEARER}), "secret")
        raises(qa_editor.EditError, lambda: qa_editor.edit(s.root, {**TITLE_ASSERTION, "expected": BEARER}), "secret")
        check(s.snapshot() == before, "a refused edit changes nothing")


def test_assertions_are_added_confirmed_and_can_be_removed():
    with Session() as s:
        qa_editor.edit(s.root, TITLE_ASSERTION)
        added = s.steps()[5]["assertions"][-1]
        check(added == {"type": "title", "expected": "Dashboard", "source": "user", "confirmed": True}, f"{added}")
        check('toHaveTitle("Dashboard")' in s.code(), "a confirmed assertion is generated")
        qa_editor.edit(s.root, {"op": "add_assertion", "index": 4, "type": "network_status", "expected": 200, "selector": "#a"})
        raises(qa_editor.EditError, lambda: qa_editor.edit(s.root, {"op": "add_assertion", "index": 4, "type": "network_status", "expected": "200"}), "HTTP status")
        raises(qa_editor.EditError, lambda: qa_editor.edit(s.root, {"op": "add_assertion", "index": 4, "type": "bogus", "expected": "x"}), "type")
        qa_editor.edit(s.root, {"op": "remove_assertion", "index": 4, "position": 0})
        check("assertions" not in s.steps()[4], "the empty list is dropped")
        check(not s.valid(), "valid after removal")


def test_bad_requests_are_refused_without_touching_the_folder():
    with Session() as s:
        before = s.snapshot()
        for request in (
            None, [], {}, {"op": "format_disk"}, {"op": "move", "index": True, "to": 0}, {"op": "move", "index": -1, "to": 0},
            {"op": "move", "index": 1, "to": 99}, {"op": "move", "index": "1", "to": 0}, {"op": "move", "index": 1.5, "to": 0},
            {"op": "delete", "index": 99}, {"op": "select_selector", "index": 1, "alternative": 0},
            {"op": "select_selector", "index": 4, "alternative": 9}, {"op": "select_selector", "index": 4, "alternative": 0, "pinned": "yes"},
        ):
            raises(qa_session.SessionError, lambda r=request: qa_editor.edit(s.root, r))
        check(s.snapshot() == before, "nothing may change")


def test_a_failed_validation_rolls_every_file_back():
    with Session() as s:
        with_refs(s)
        before = s.snapshot()
        original = qa_session.validate_session
        calls = {"n": 0}

        def failing(root, require_checksums=False):
            calls["n"] += 1
            return [] if calls["n"] == 1 else ["forced: invalid after the change"]

        qa_session.validate_session = failing
        try:
            raises(qa_session.SessionError, lambda: qa_editor.edit(s.root, {"op": "move", "index": 2, "to": 4}), "invalid")
        finally:
            qa_session.validate_session = original
        check(s.snapshot() == before, "steps, console, HAR and checksums must be restored")


def test_an_invalid_session_is_not_edited_and_links_are_refused():
    with Session() as s:
        (s.root / STEPS).write_text("{", encoding="utf-8")
        raises(qa_session.SessionError, lambda: qa_editor.edit(s.root, {"op": "delete", "index": 0}), "invalid")
    with Session() as s:
        link = s.tmp / "link"
        link.symlink_to(s.root, target_is_directory=True)
        raises(qa_session.SessionError, lambda: qa_editor.edit(link, {"op": "delete", "index": 0}), "not found")
        (s.root / "extra.json").symlink_to(s.root / STEPS)
        raises(qa_session.SessionError, lambda: qa_editor.edit(s.root, {"op": "delete", "index": 0}), "symbolic")


# ------------------------------------------------------------------------------ crash safety
class Crash(BaseException):
    """A power cut: not an Exception, so no rollback code runs."""


def crash_after_first_write(session, request):
    """Run an edit that dies when it is about to write its second file; returns nothing."""
    original, calls = qa_editor.Backup.write, []

    def dying(self, name, data):
        if calls:
            raise Crash()
        calls.append(name)
        original(self, name, data)

    qa_editor.Backup.write = dying
    try:
        qa_editor.edit(session.root, request)
    except Crash:
        return calls
    finally:
        qa_editor.Backup.write = original
    raise Failure("the simulated crash did not happen")


def test_a_crash_between_files_is_rolled_back_at_the_next_start():
    with Session() as s:
        with_refs(s)
        before = s.snapshot()
        written = crash_after_first_write(s, {"op": "move", "index": 2, "to": 4})
        check(written == [STEPS], f"only the first file was written: {written}")
        check(s.valid(), "a session cut short in the middle must be detected as invalid")
        check(qa_editor.journal_dir(s.root).is_dir(), "the journal survives the crash")
        check(qa_editor.recover_all(s.tmp) == [s.root.name], "recovery reports the session")
        check(not s.valid() and s.snapshot() == before, "the session is exactly as before the edit")
        check(not qa_editor.journal_dir(s.root).exists(), "the journal is gone")
        check(qa_editor.recover_all(s.tmp) == [], "nothing left to recover")


def test_the_next_edit_finishes_recovery_first_and_stale_temporaries_are_removed():
    with Session() as s:
        before = s.snapshot()
        crash_after_first_write(s, {"op": "delete", "index": 1})
        stale = s.root / f".{STEPS}.0badc0de.tmp"
        stale.write_text("half", encoding="utf-8")
        qa_editor.edit(s.root, {"op": "move", "index": 3, "to": 2})
        check(not stale.exists(), "stale temporary files are removed")
        check(not s.valid(), f"valid after recovery and a new edit: {s.valid()}")
        check(len(s.steps()) == len(ts.read_json(s.root / STEPS)["steps"]) and len(s.steps()) == 6, "the interrupted delete did not stick")
        check(s.snapshot() != before, "the new edit was applied")
        check(not qa_editor.journal_dir(s.root).exists(), "the journal is discarded after a good edit")


def test_a_crash_while_a_new_file_is_created_removes_it():
    with Session() as s:
        original = qa_editor.Backup.write

        def dying(self, name, data):
            original(self, name, data)
            raise Crash()

        qa_editor.Backup.write = dying
        try:
            qa_editor.save_manual_case(s.root, case())
        except Crash:
            pass
        finally:
            qa_editor.Backup.write = original
        check((s.root / CASE).exists(), "the crash left the new file behind")
        check(qa_editor.recover(s.root) is True and not (s.root / CASE).exists() and not s.valid(), "rolled back")


def test_every_write_is_flushed_to_disk_and_a_tampered_journal_is_confined():
    with Session() as s:
        synced, original = [], qa_editor.os.fsync
        qa_editor.os.fsync = lambda fd: synced.append(fd) or original(fd)
        try:
            qa_editor.edit(s.root, {"op": "delete", "index": 1})
        finally:
            qa_editor.os.fsync = original
        check(len(synced) >= 8, f"files and folders are fsynced: {len(synced)}")
        before = s.snapshot()
        journal = qa_editor.journal_dir(s.root)
        journal.mkdir()
        (journal / "0.bak").write_bytes(b"evil")
        (journal / qa_editor.JOURNAL_FILE).write_text(json.dumps({"files": {"../escape.txt": "0.bak", "meta.json": "../0.bak", STEPS: "0.bak"}}), encoding="utf-8")
        qa_editor.recover(s.root)
        check(not (s.tmp / "escape.txt").exists() and (s.root / "meta.json").read_bytes() == before["meta.json"], "unknown names are ignored")


# ------------------------------------------------------------------------------ manual cases
def case(**fields):
    base = {"title": "Login", "steps": [{"action": "Open the login page", "expected": "The form shows", "step_ref": 1},
                                        {"action": "Sign in"}], "expected_result": "The dashboard opens"}
    base.update(fields)
    return base


def test_manual_case_is_stored_in_the_session_and_validated_with_it():
    with Session() as s:
        stored = qa_editor.save_manual_case(s.root, case(description="Happy path"))
        check(stored["schema"] == "qa-squad/manual-case/1" and stored["session"] == "sample-login", f"{stored}")
        check(ts.read_json(s.root / CASE) == stored, "the stored file equals the returned document")
        check(not s.valid(), f"session with a case is valid and checksummed: {s.valid()}")
        check(qa_manual.summary(s.root) == {"title": "Login", "steps": 2}, "summary for suite show")
        again = qa_editor.save_manual_case(s.root, case(title="Login v2"))
        check(again["created_at"] == stored["created_at"] and again["title"] == "Login v2", "update keeps created_at")
        qa_editor.delete_manual_case(s.root)
        check(not (s.root / CASE).exists() and not s.valid(), "removed and still valid")
        raises(qa_editor.EditError, lambda: qa_editor.delete_manual_case(s.root), "no manual case")


def test_manual_case_rules():
    with Session() as s:
        bad = [
            case(unknown=1), case(title=""), case(title="x" * 201), case(steps=[]), case(steps="no"),
            case(steps=[{"action": ""}]), case(steps=[{"action": "a", "extra": 1}]), case(steps=[{"action": "a", "step_ref": 99}]),
            case(steps=[{"action": "a", "step_ref": True}]), case(steps=[{"action": "a", "step_ref": -1}]),
            case(expected_result=""), case(expected_result="a\x00b"), case(title=5), None, [],
            case(steps=[{"action": "a"}] * 201),
        ]
        for payload in bad:
            raises(qa_session.SessionError, lambda p=payload: qa_editor.save_manual_case(s.root, p))
        raises(qa_session.SessionError, lambda: qa_editor.save_manual_case(s.root, case(expected_result=BEARER)), "secret")
        check(not (s.root / CASE).exists(), "a refused case leaves no file")


def test_manual_case_step_refs_follow_edits():
    with Session() as s:
        qa_editor.save_manual_case(s.root, case(steps=[{"action": "a", "step_ref": 2}, {"action": "b", "step_ref": 3}]))
        qa_editor.edit(s.root, {"op": "move", "index": 2, "to": 4})
        refs = [item.get("step_ref") for item in ts.read_json(s.root / CASE)["steps"]]
        check(refs == [4, 2], f"refs follow their steps: {refs}")
        qa_editor.edit(s.root, {"op": "delete", "index": 4})
        refs = [item.get("step_ref") for item in ts.read_json(s.root / CASE)["steps"]]
        check(refs == [None, 2], f"a removed step drops its ref: {refs}")
        check(not s.valid(), "valid after the edits")


def test_a_tampered_manual_case_makes_the_session_invalid():
    with Session() as s:
        qa_editor.save_manual_case(s.root, case())
        stored = ts.read_json(s.root / CASE)
        for change in ({"session": "other"}, {"schema": "x"}, {"extra": 1}, {"steps": [{"action": "a", "step_ref": 50}]}):
            ts.write_json(s.root / CASE, {**stored, **change})
            qa_session.write_checksums(s.root)
            errors = qa_session.validate_session(s.root)
            check(errors and CASE in errors[0], f"{change} must be reported against {CASE}: {errors}")
        (s.root / CASE).write_text("not json", encoding="utf-8")
        check(qa_session.validate_session(s.root), "unreadable case is reported")
        check(qa_manual.summary(s.root) is None, "an unreadable case has no summary")


def test_a_zip_with_a_manual_case_imports_and_a_hostile_one_does_not():
    with Session() as s:
        qa_editor.save_manual_case(s.root, case())
        archive = s.tmp / "export.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            for name in qa_session.list_session_files(s.root):
                zf.write(s.root / name, f"sample-login/{name}")
        dest = s.tmp / "imported"
        result = qa_session.import_session(archive, dest)
        check(result["status"] == "imported" and (dest / "sample-login" / CASE).is_file(), f"{result}")
        bad = ts.read_json(s.root / CASE)
        bad["session"] = "elsewhere"
        ts.write_json(s.root / CASE, bad)
        qa_session.write_checksums(s.root)
        raises(qa_session.SessionError, lambda: qa_session.import_session(s.root, s.tmp / "again"), CASE)


def test_manual_case_schema_copy_is_identical_and_follows_the_subset():
    docs = PKG / "docs" / "schemas" / "manual-case-1.schema.json"
    copy = BIN / "templates" / "manual-case-1.schema.json"
    check(docs.read_bytes() == copy.read_bytes(), "the plugin ships an identical copy of the manual case schema")
    schema = qa_manual.load_schema()
    check(qa_jsonschema.validate_def(schema, ts.read_json(PKG / "tests" / "fixtures" / "sessions" / "sample-login" / "meta.json"), "manualCase"), "a meta file is not a case")
    allowed = {"$schema", "$id", "title", "description", "$defs", "$ref", "type", "const", "enum", "required", "properties",
               "additionalProperties", "items", "minItems", "minLength", "minimum", "pattern"}

    def keys(node):
        if isinstance(node, dict):
            for key, value in node.items():
                yield key if key not in ("properties", "$defs") else None
                yield from (keys(value) if key not in ("properties", "$defs") else (k for v in value.values() for k in keys(v)))
        elif isinstance(node, list):
            for value in node:
                yield from keys(value)

    extra = {k for k in keys(schema) if k and k not in allowed}
    check(not extra, f"keywords outside the validator's subset: {extra}")


def test_pinned_selector_falls_back_when_it_cannot_be_generated():
    step = {"type": "click", "role": "button", "name": "Go", "selectors": [["text/Go"], ["#go"]], "selector_pinned": True}
    loc = qa_codegen.locator_of(step)
    check(loc["css"] == "#go" and loc["role"] == "button", f"a text/ alternative cannot be pinned: {loc}")
    unpinned = qa_codegen.locator_of({**step, "selector_pinned": False, "selectors": [["#a"], ["#b"]]})
    check(unpinned["css"] == "#a" and unpinned["role"] == "button", f"unpinned behaviour is unchanged: {unpinned}")
    pinned = qa_codegen.locator_of({**step, "selectors": [["#b"], ["#a"]]})
    check(pinned["css"] == "#b" and pinned["role"] is None, f"a pinned CSS selector wins over role and name: {pinned}")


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
    print(f"editor tests: {len(TESTS) - len(failures)}/{len(TESTS)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
