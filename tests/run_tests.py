#!/usr/bin/env python3
"""Run the full QA Squad test suite and report a single aggregated result."""
import shutil
import subprocess
import sys
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent

SUITES = [
    ("package structure", ROOT / "scripts" / "validate_package.py"),
    ("english-only gate", ROOT / "scripts" / "check_english_only.py"),
    ("qa-cli behavior", TESTS_DIR / "test_qa_cli.py"),
    ("hooks behavior", TESTS_DIR / "test_hooks.py"),
    ("artifact reports and scopes", TESTS_DIR / "test_artifact_report.py"),
    ("english gate behavior", TESTS_DIR / "test_english_gate.py"),
    ("session schema and fixture", TESTS_DIR / "test_session_schema.py"),
    ("session commands", TESTS_DIR / "test_session.py"),
    ("daemon security and upload", TESTS_DIR / "test_daemon.py"),
    ("MCP server", TESTS_DIR / "test_mcp.py"),
    ("test generators and assertions", TESTS_DIR / "test_codegen.py"),
    ("suites", TESTS_DIR / "test_suite.py"),
    ("suite runs", TESTS_DIR / "test_run.py"),
    ("CI template", TESTS_DIR / "test_ci_template.py"),
    ("session editor and manual cases", TESTS_DIR / "test_editor.py"),
    ("local UI served by the daemon", TESTS_DIR / "test_ui.py"),
]


def main() -> int:
    failed = []
    for label, script in SUITES:
        print(f"\n=== {label} ===")
        proc = subprocess.run([sys.executable, str(script)], text=True)
        if proc.returncode != 0:
            failed.append(label)

    node = shutil.which("node")
    print("\n=== npm package and local UI scripts (node:test) ===")
    root_tests = sorted(TESTS_DIR.glob("*.test.js"))
    if node is None:
        print("node not found; skipping npm package and UI script tests")
    elif subprocess.run([node, "--test", *map(str, root_tests)], text=True).returncode != 0:
        failed.append("npm package and UI scripts")

    print("\n=== recorder extension (node:test) ===")
    extension_tests = sorted((ROOT / "extension" / "tests").glob("*.test.js"))
    if node is None:
        print("node not found; skipping extension tests")
    elif subprocess.run([node, "--test", *map(str, extension_tests)], text=True).returncode != 0:
        failed.append("recorder extension")

    print("\n" + "=" * 46)
    if failed:
        print(f"SUITE FAILED: {len(failed)} groups failed")
        for label in failed:
            print(f"  - {label}")
        return 1
    print("SUITE PASSED: all groups")
    return 0


if __name__ == "__main__":
    sys.exit(main())
