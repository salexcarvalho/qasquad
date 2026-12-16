#!/usr/bin/env python3
"""Tests for `qa_suite.py` and `qa-cli suite create|add|list|show|remove`.

Covers the schema, slug and path safety (no traversal, no symbolic links), duplicates, tags and
the error rows of `suite list`. Failures are reported with explicit checks, not bare `assert`.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

PKG = Path(__file__).resolve().parents[1]
BIN = PKG / "plugins" / "qa-squad" / "bin"
sys.path.insert(0, str(BIN))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import qa_jsonschema  # noqa: E402
import qa_suite  # noqa: E402
import test_session as ts  # noqa: E402  (fixture helpers)

SMOKE = "smoke"
SUITE = "suite"
SPEC_PATH = "tests/qa-recorded/login.spec.js"
SESSION_ID = ts.SESSION_ID
BAD_SLUGS = ["", "Smoke", "a/b", "../x", "a b", "smoke\n", "-x", "x" * 49, ".hidden", "a.json", "a_b", "café"]
BAD_TEST_PATHS = [
    "../x.spec.js", "/etc/cron.d/x.spec.js", "tests\\x.spec.js", "tests/../x.spec.js", "tests/x.js",
    "tests/x.spec.py", "tests/.spec.js", "tests//x.spec.js", "tests/a b.spec.js", "tests/x.spec.js\n",
    "tests/x.spec.js\x00", "./../x.spec.js", "tests/missing.spec.js",
]


class Failure(Exception):
    pass


def check(condition, message):
    if not condition:
        raise Failure(message)


def project(root):
    """A project with one imported session and one committed generated test."""
    root = Path(root)
    check(ts.run(root, "session", "import", str(ts.FIXTURE)).returncode == 0, "session import")
    spec = root / SPEC_PATH
    spec.parent.mkdir(parents=True)
    spec.write_text("// generated\n", encoding="utf-8")
    return root


def suite_json(root, slug=SMOKE):
    return json.loads((root / ".qa" / "suites" / f"{slug}.json").read_text(encoding="utf-8"))


def test_create_add_list_show_roundtrip():
    with tempfile.TemporaryDirectory() as d:
        root = project(d)
        check(ts.run(root, SUITE, "create", SMOKE, "--title", "Smoke", "--tag", "ci", "--tag", "fast").returncode == 0, "create")
        check(ts.run(root, SUITE, "add", SMOKE, SESSION_ID, "--tag", "login").returncode == 0, "add session")
        check(ts.run(root, SUITE, "add", SMOKE, "--test", SPEC_PATH).returncode == 0, "add test")
        doc = suite_json(root)
        check(doc["schema"] == "qa-squad/suite/1" and doc["tags"] == ["ci", "fast"], f"suite document: {doc}")
        check(doc["entries"] == [{"kind": "session", "ref": SESSION_ID, "tags": ["login"]},
                                 {"kind": "test", "path": SPEC_PATH}], f"entries: {doc['entries']}")
        errors = qa_jsonschema.validate_def(qa_suite.load_schema(), doc, "suite")
        check(not errors, f"the stored file must match the schema: {errors}")
        listed = json.loads(ts.run(root, SUITE, "list", "--json").stdout)
        check(listed["total"] == 1 and listed["suites"][0]["sessions"] == 1 and listed["suites"][0]["tests"] == 1,
              f"list: {listed}")
        check(json.loads(ts.run(root, SUITE, "list", "--tag", "ci", "--json").stdout)["total"] == 1, "list --tag ci")
        check(json.loads(ts.run(root, SUITE, "list", "--tag", "nope", "--json").stdout)["total"] == 0, "list --tag nope")
        shown = ts.run(root, SUITE, "show", SMOKE)
        check(SESSION_ID in shown.stdout and SPEC_PATH in shown.stdout, f"show: {shown.stdout}")
        check(json.loads(ts.run(root, SUITE, "show", SMOKE, "--json").stdout)["slug"] == SMOKE, "show --json")
        check(ts.run(root, SUITE, "create", SMOKE).returncode == 2, "a second create must fail")


def test_slug_is_validated_with_fullmatch():
    for slug in BAD_SLUGS:
        try:
            qa_suite.check_slug(slug)
        except qa_suite.SuiteError:
            continue
        raise Failure(f"slug {slug!r} must be refused")
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        for slug in ("../x", "A", "smoke\n"):
            check(ts.run(root, SUITE, "create", slug).returncode == 2, f"CLI must refuse {slug!r}")
        check(not (root / ".qa").exists(), "nothing may be written for a refused slug")
        check(ts.run(root, SUITE, "show", "../../etc/passwd").returncode == 2, "show must refuse a traversal slug")


def test_tags_are_validated_and_sorted():
    check(qa_suite.check_tags(["b", "a", "b"]) == ["a", "b"], "tags are unique and sorted")
    for tag in ("", "A", "a b", "a/b", "x" * 33, "-a", "tag\n"):
        try:
            qa_suite.check_tags([tag])
        except qa_suite.SuiteError:
            continue
        raise Failure(f"tag {tag!r} must be refused")


def test_test_paths_are_confined_to_the_project():
    with tempfile.TemporaryDirectory() as d:
        root = project(d)
        outside = Path(d).parent / "outside-qa-suite-test.spec.js"
        for raw in BAD_TEST_PATHS:
            try:
                qa_suite.check_test_path(root.resolve(), raw)
            except qa_suite.SuiteError:
                continue
            raise Failure(f"test path {raw!r} must be refused")
        check(qa_suite.check_test_path(root.resolve(), "./" + SPEC_PATH) == SPEC_PATH, "a leading ./ is normalized")
        check(ts.run(root, SUITE, "create", SMOKE).returncode == 0, "create")
        for raw in ("../outside-qa-suite-test.spec.js", str(outside)):
            check(ts.run(root, SUITE, "add", SMOKE, "--test", raw).returncode == 2, f"CLI must refuse {raw}")
        check(suite_json(root)["entries"] == [], "no entry may be added for a refused path")


def test_symlinks_are_refused_for_tests_and_folders():
    with tempfile.TemporaryDirectory() as d:
        root = project(d)
        real = root / "tests" / "real.spec.js"
        real.write_text("// real\n", encoding="utf-8")
        (root / "tests" / "link.spec.js").symlink_to(real)
        (root / "tests" / "linkdir").symlink_to(root / "tests" / "qa-recorded")
        check(ts.run(root, SUITE, "create", SMOKE).returncode == 0, "create")
        for raw in ("tests/link.spec.js", "tests/linkdir/login.spec.js"):
            result = ts.run(root, SUITE, "add", SMOKE, "--test", raw)
            check(result.returncode == 2 and "symbolic link" in result.stderr, f"{raw} must be refused: {result.stderr}")
        (root / "sessions-link").symlink_to(root / ".qa" / "sessions")
        check(ts.run(root, SUITE, "add", SMOKE, "../sessions-link").returncode == 2, "session ids cannot be paths")


def test_reject_links_normalizes_dot_dot_segments():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d).resolve()
        for path in (root / ".." / "x", root / "a" / ".." / ".." / "x", root.parent / "x"):
            try:
                qa_suite.reject_links(root, path)
            except qa_suite.SuiteError:
                continue
            raise Failure(f"{path} must be refused")
        qa_suite.reject_links(root, root / "a" / ".." / "b")


def test_suites_folder_and_file_symlinks_are_refused():
    with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as away:
        root = project(d)
        (root / ".qa").mkdir(exist_ok=True)
        (root / ".qa" / "suites").symlink_to(away)
        result = ts.run(root, SUITE, "create", SMOKE)
        check(result.returncode == 2 and "symbolic link" in result.stderr, f"folder link: {result.stderr}")
        check(not list(Path(away).iterdir()), "nothing may be written through a linked suites folder")
        (root / ".qa" / "suites").unlink()
        (root / ".qa" / "suites").mkdir()
        secret = Path(away) / "target.json"
        secret.write_text("{}", encoding="utf-8")
        (root / ".qa" / "suites" / "linked.json").symlink_to(secret)
        for args in (("show", "linked"), ("add", "linked", SESSION_ID), ("create", "linked"),
                     ("remove", "linked", "--delete-suite")):
            check(ts.run(root, SUITE, *args).returncode == 2, f"a linked suite file must be refused: {args}")
        check(secret.read_text(encoding="utf-8") == "{}", "the link target must not change")


def test_duplicates_unknown_sessions_and_exclusive_arguments():
    with tempfile.TemporaryDirectory() as d:
        root = project(d)
        check(ts.run(root, SUITE, "add", SMOKE, SESSION_ID).returncode == 2, "add to a missing suite")
        ts.run(root, SUITE, "create", SMOKE)
        check(ts.run(root, SUITE, "add", SMOKE, SESSION_ID).returncode == 0, "first add")
        check(ts.run(root, SUITE, "add", SMOKE, SESSION_ID).returncode == 2, "duplicate session")
        check(ts.run(root, SUITE, "add", SMOKE, "ghost").returncode == 2, "unknown session")
        check(ts.run(root, SUITE, "add", SMOKE).returncode == 2, "needs a session or --test")
        check(ts.run(root, SUITE, "add", SMOKE, SESSION_ID, "--test", SPEC_PATH).returncode == 2, "not both")
        ts.run(root, SUITE, "add", SMOKE, "--test", SPEC_PATH)
        check(ts.run(root, SUITE, "add", SMOKE, "--test", "./" + SPEC_PATH).returncode == 2, "duplicate test path")
        check(len(suite_json(root)["entries"]) == 2, "two entries")


def test_remove_an_entry_or_the_whole_suite():
    with tempfile.TemporaryDirectory() as d:
        root = project(d)
        ts.run(root, SUITE, "create", SMOKE)
        ts.run(root, SUITE, "add", SMOKE, SESSION_ID)
        ts.run(root, SUITE, "add", SMOKE, "--test", SPEC_PATH)
        check(ts.run(root, SUITE, "remove", SMOKE, "ghost").returncode == 2, "unknown entry")
        check(ts.run(root, SUITE, "remove", SMOKE).returncode == 2, "an entry or --delete-suite is required")
        check(ts.run(root, SUITE, "remove", SMOKE, SESSION_ID).returncode == 0, "remove session")
        check(ts.run(root, SUITE, "remove", SMOKE, "--test", SPEC_PATH).returncode == 0, "remove test")
        check(suite_json(root)["entries"] == [], "entries are gone")
        check(ts.run(root, SUITE, "remove", SMOKE, "--delete-suite").returncode == 0, "delete suite")
        check(not (root / ".qa" / "suites" / "smoke.json").exists(), "the file is gone")
        check(ts.run(root, SUITE, "show", SMOKE).returncode == 2, "show after delete")


def test_invalid_suite_files_are_reported_not_trusted():
    with tempfile.TemporaryDirectory() as d:
        root = project(d)
        ts.run(root, SUITE, "create", SMOKE)
        folder = root / ".qa" / "suites"
        good = suite_json(root)
        cases = {
            "broken": "{not json",
            "wrongid": json.dumps({**good, "slug": "wrongid", "schema": "qa-squad/suite/2"}),
            "renamed": json.dumps(good),
            "traversal": json.dumps({**good, "slug": "traversal",
                                     "entries": [{"kind": "test", "path": "../x.spec.js"}]}),
            "mixed": json.dumps({**good, "slug": "mixed",
                                 "entries": [{"kind": "session", "ref": SESSION_ID, "path": SPEC_PATH}]}),
            "twice": json.dumps({**good, "slug": "twice", "entries": [{"kind": "session", "ref": SESSION_ID}] * 2}),
        }
        for name, text in cases.items():
            (folder / f"{name}.json").write_text(text, encoding="utf-8")
            check(ts.run(root, SUITE, "show", name).returncode == 2, f"{name} must be refused")
        rows = json.loads(ts.run(root, SUITE, "list", "--json").stdout)["suites"]
        errors = {r["slug"] for r in rows if "error" in r}
        check(errors == set(cases), f"every invalid file must be listed with an error: {errors}")
        check(ts.run(root, SUITE, "list").returncode == 0, "the table must render error rows")


def test_select_entries_uses_entry_and_suite_tags():
    suite = {"tags": ["ci"], "entries": [
        {"kind": "session", "ref": "a"}, {"kind": "session", "ref": "b", "tags": ["slow"]}]}
    check(len(qa_suite.select_entries(suite)) == 2, "no tag selects all")
    check(len(qa_suite.select_entries(suite, "ci")) == 2, "a suite tag applies to every entry")
    check([e["ref"] for e in qa_suite.select_entries(suite, "slow")] == ["b"], "an entry tag selects the entry")
    check(qa_suite.select_entries(suite, "none") == [], "unknown tag selects nothing")


def test_schema_files_ship_identical_copies():
    for name in ("suite-1.schema.json", "manifest-1.schema.json"):
        docs = (PKG / "docs" / "schemas" / name).read_text(encoding="utf-8")
        plugin = (BIN / "templates" / name).read_text(encoding="utf-8")
        check(docs == plugin, f"plugins/qa-squad/bin/templates/{name} must equal docs/schemas/{name}")
        json.loads(docs)


def test_writes_leave_no_temporary_files():
    with tempfile.TemporaryDirectory() as d:
        root = project(d)
        ts.run(root, SUITE, "create", SMOKE)
        ts.run(root, SUITE, "add", SMOKE, SESSION_ID)
        names = sorted(os.listdir(root / ".qa" / "suites"))
        check(names == ["smoke.json"], f"only the suite file may remain: {names}")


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
    print(f"suite tests: {len(TESTS) - len(failures)}/{len(TESTS)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
