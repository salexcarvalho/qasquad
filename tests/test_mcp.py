#!/usr/bin/env python3
"""Tests for the MCP stdio server `qa_mcp.py`: protocol, the eight tools, truncation and masking.

The protocol tests talk to a real subprocess over stdio; the tool tests call the handler directly.
Sessions are copies of the synthetic fixture. No browser and no daemon are needed.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

PKG = Path(__file__).resolve().parents[1]
BIN = PKG / "plugins" / "qa-squad" / "bin"
SERVER = BIN / "qa_mcp.py"
sys.path.insert(0, str(BIN))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import qa_mcp  # noqa: E402
import qa_session  # noqa: E402
import test_session as ts  # noqa: E402  (fixture helpers)

SESSION_ID = ts.SESSION_ID
JWT = ts.JWT
TOOL_SESSION = "get_session"
TOOL_NETWORK = "get_network"
TOOL_CONSOLE = "get_console"
TOOL_FRAMES = "get_frames"
TOOL_BUG = "create_bug_from_session"
TOOL_GENERATE = "generate_test"
PROTOCOL_KEY = "protocolVersion"
NEXT_OFFSET = "next_offset"
EXPECTED_TOOLS = {"list_sessions", "get_session", "get_steps", "get_network", "get_console", "get_frames",
                  TOOL_BUG, TOOL_GENERATE}
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}


class Failure(Exception):
    pass


def check(condition, message):
    if not condition:
        raise Failure(message)


def rpc(lines, env=None):
    """Send raw lines to a fresh server process and return its parsed stdout lines."""
    proc = subprocess.run([sys.executable, str(SERVER)], input="\n".join(lines) + "\n", text=True,
                          capture_output=True, env=dict(os.environ, **(env or {})), timeout=60)
    check(proc.returncode == 0, f"server exited {proc.returncode}: {proc.stderr}")
    return [json.loads(line) for line in proc.stdout.splitlines()]


class Project:
    """A temp project with one session (the fixture, optionally mutated) under .qa/sessions."""

    def __init__(self, mutate=None, session_id=SESSION_ID):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.sessions = self.root / ".qa" / "sessions"
        self.sessions.mkdir(parents=True)
        self.path = ts.make_session(self.sessions, mutate, name=session_id)

    def __enter__(self):
        self.saved = {k: os.environ.get(k) for k in ("QA_SESSIONS_DIR", "CLAUDE_PROJECT_DIR")}
        os.environ["QA_SESSIONS_DIR"] = str(self.sessions)
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.root)
        qa_mcp._CACHE.clear()
        return self

    def __exit__(self, *_exc):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    def call(self, name, **arguments):
        reply = qa_mcp.handle({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                               "params": {"name": name, "arguments": arguments}})
        result = reply["result"]
        text = result["content"][0]["text"]
        return result, json.loads(text), text


# ------------------------------------------------------------------ protocol
def test_handshake_and_tools_list_over_stdio():
    replies = rpc([json.dumps(INIT),
                   json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                   json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
                   json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})])
    check([r["id"] for r in replies] == [1, 2, 3], "a notification must get no reply")
    init = replies[0]["result"]
    check(init[PROTOCOL_KEY] == "2025-06-18" and "tools" in init["capabilities"], f"initialize: {init}")
    check(init["serverInfo"]["name"] == qa_mcp.SERVER_NAME, "server info")
    tools = replies[2]["result"]["tools"]
    check({t["name"] for t in tools} == EXPECTED_TOOLS, f"tools: {[t['name'] for t in tools]}")
    check(all(t["inputSchema"]["type"] == "object" and t["description"] for t in tools), "schemas and descriptions")


def test_unsupported_protocol_version_gets_the_latest_supported():
    replies = rpc([json.dumps({**INIT, "params": {PROTOCOL_KEY: "1999-01-01"}})])
    check(replies[0]["result"][PROTOCOL_KEY] == qa_mcp.SUPPORTED_PROTOCOLS[0], "version negotiation")


def test_protocol_errors_use_json_rpc_codes_and_stdout_stays_clean():
    replies = rpc(["not json", json.dumps([1, 2]),
                   json.dumps({"jsonrpc": "2.0", "id": 5, "method": "nope"}),
                   json.dumps({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "nope"}}),
                   "", json.dumps({"jsonrpc": "2.0", "id": 8, "method": "ping"})])
    check([r.get("error", {}).get("code") for r in replies[:4]] == [-32700, -32600, -32601, -32602],
          f"error codes: {replies}")
    check(replies[4]["result"] == {}, "the server keeps serving after errors")


# ------------------------------------------------------------------ tools
def test_list_get_session_and_steps():
    with Project() as p:
        _r, data, _t = p.call("list_sessions")
        check(data["total"] == 1 and data["sessions"][0]["id"] == SESSION_ID, f"list: {data}")
        _r, data, _t = p.call(TOOL_SESSION, session_id=SESSION_ID)
        check(data["steps"] == 6 and data["failure_signals"], f"summary: {data}")
        _r, data, _t = p.call("get_steps", session_id=SESSION_ID, limit=2)
        check(len(data["steps"]) == 2 and data[NEXT_OFFSET] == 2 and data["total"] == 6, f"page 1: {data}")
        _r, data, _t = p.call("get_steps", session_id=SESSION_ID, offset=4, limit=50)
        check([s["step"] for s in data["steps"]] == [4, 5] and data[NEXT_OFFSET] is None, f"page 3: {data}")
        _r, data, _t = p.call("get_steps", session_id=SESSION_ID, step=5)
        check(data["steps"][0]["failures"], "the failing step lists its failure signals")
        _r, data, _t = p.call("get_steps", session_id=SESSION_ID, limit=100000)
        check(data["limit"] == qa_mcp.MAX_LIMIT, "limit is clamped")


def test_get_network_filters_by_status_domain_and_step():
    with Project() as p:
        _r, data, _t = p.call(TOOL_NETWORK, session_id=SESSION_ID, status=">=400")
        check([r["url"] for r in data["requests"]] == ["https://example.com/api/widgets"], f"status>=400: {data}")
        for spec, expected in (("5xx", 1), (500, 1), ("=200", 3), (">500", 0), ("<400", 3), ("4xx", 0)):
            _r, data, _t = p.call(TOOL_NETWORK, session_id=SESSION_ID, status=spec)
            check(data["total"] == expected, f"status {spec!r}: {data['total']} != {expected}")
        _r, data, _t = p.call(TOOL_NETWORK, session_id=SESSION_ID, domain="example.com")
        check(data["total"] == 4, "domain filter")
        _r, data, _t = p.call(TOOL_NETWORK, session_id=SESSION_ID, domain="other.test")
        check(data["total"] == 0, "domain filter excludes")
        _r, data, _t = p.call(TOOL_NETWORK, session_id=SESSION_ID, step=4)
        check([r["method"] for r in data["requests"]] == ["POST"], "step filter")
        result, data, _t = p.call(TOOL_NETWORK, session_id=SESSION_ID, status="drop table")
        check(result["isError"] and "status must look like" in data["error"], "a bad status is an error")
        _r, data, text = p.call(TOOL_NETWORK, session_id=SESSION_ID)
        check("request_headers" not in text, "headers are opt-in")
        _r, data, text = p.call(TOOL_NETWORK, session_id=SESSION_ID, include_headers=True)
        check("<redacted>" in text, "headers show their redaction")


def test_get_console_level_is_a_minimum():
    with Project() as p:
        for level, expected in (("error", 1), ("warn", 2), ("debug", 2)):
            _r, data, _t = p.call(TOOL_CONSOLE, session_id=SESSION_ID, level=level)
            check(data["total"] == expected, f"level {level}: {data['total']}")
        result, data, _t = p.call(TOOL_CONSOLE, session_id=SESSION_ID, level="loud")
        check(result["isError"], "an unknown level is an error")
        _r, data, _t = p.call(TOOL_CONSOLE, session_id=SESSION_ID, step=5)
        check(len(data["entries"]) == 1 and data["entries"][0]["level"] == "error", "step filter")


def test_large_sessions_are_paginated_and_capped():
    def many(entries):
        template = entries[0]
        for i in range(300):
            clone = json.loads(json.dumps(template))
            clone["request"]["url"] = f"https://example.com/api/item/{i}"
            clone["response"]["content"]["text"] = "x" * 3000
            entries.append(clone)

    with Project(ts.edit_har(many)) as p:
        _r, data, text = p.call(TOOL_NETWORK, session_id=SESSION_ID, limit=100, include_bodies=True)
        check(len(text) <= qa_mcp.MAX_RESPONSE_CHARS, f"response is {len(text)} characters")
        check(data["truncated"] is True and data[NEXT_OFFSET] == len(data["requests"]), "truncation is signalled")
        _r, nxt, _t = p.call(TOOL_NETWORK, session_id=SESSION_ID, offset=data[NEXT_OFFSET], limit=5)
        check(nxt["requests"][0]["url"] != data["requests"][0]["url"], "pagination continues after the cut")


def test_no_secret_value_reaches_a_response():
    secret = "hunter2-very-secret"

    def plant(path):
        ts.edit_har(lambda e: e[1]["request"]["headers"].append({"name": "X-Api-Key", "value": secret}))(path)
        ts.append_console({"ts": "2026-12-15T10:00:09.000Z", "level": "error", "text": f"token={JWT}", "step_ref": 5})(path)

    with Project(plant) as p:
        for name, args in ((TOOL_SESSION, {}), ("get_steps", {}), (TOOL_NETWORK, {"include_headers": True, "include_bodies": True}),
                           (TOOL_CONSOLE, {}), (TOOL_FRAMES, {}), (TOOL_GENERATE, {"framework": "playwright"})):
            result, _d, text = p.call(name, session_id=SESSION_ID, **args)
            check(result["isError"], f"{name} must refuse a session that fails mask-check")
            check(secret not in text and JWT not in text, f"{name} leaked a secret")
        result, data, text = p.call(TOOL_BUG, session_id=SESSION_ID, step=5)
        check(result["isError"] and secret not in text, "to-bug must refuse too")
        check(not (p.root / "docs").exists(), "no bug may be written for a refused session")
    sample = f"error {JWT} and password: hunter2 and Authorization: Bearer abcdef123456"
    masked = qa_mcp.clean({"a": [sample], "b": {"c": sample}})
    check(JWT not in json.dumps(masked) and "hunter2" not in json.dumps(masked) and "abcdef123456" not in json.dumps(masked),
          f"clean() must mask every string: {masked}")


def test_bad_ids_unknown_sessions_and_links_are_refused():
    with Project() as p:
        for bad in ("../etc", "", "a/b", ".hidden", None, 5, "x" * 80):
            result, data, _t = p.call(TOOL_SESSION, session_id=bad)
            check(result["isError"], f"id {bad!r} must be refused")
        result, data, _t = p.call(TOOL_SESSION, session_id="missing")
        check(result["isError"] and "not found" in data["error"], "unknown session")
        link = p.sessions / "linked"
        link.symlink_to(p.path, target_is_directory=True)
        check(p.call(TOOL_SESSION, session_id="linked")[0]["isError"], "a symlinked session folder is refused")
        (p.path / "frames").mkdir()
        (p.path / "frames" / "step-2.png").symlink_to(p.root / "outside")
        result, data, _t = p.call(TOOL_SESSION, session_id=SESSION_ID)
        check(result["isError"] and "symbolic link" in data["error"], f"a linked file invalidates the session: {data}")


def test_get_frames_lists_and_returns_one_image_on_request():
    def add_frame(path):
        (path / "frames").mkdir()
        (path / "frames" / "step-5.jpg").write_bytes(b"\xff\xd8\xff\xe0frame")

    with Project(add_frame) as p:
        _r, data, _t = p.call(TOOL_FRAMES, session_id=SESSION_ID)
        check(data["frames"] == [{"step": 5, "file": "step-5.jpg", "bytes": 9}], f"frames: {data}")
        result, _d, _t = p.call(TOOL_FRAMES, session_id=SESSION_ID, step=5, include_data=True)
        image = result["content"][1]
        check(image["type"] == "image" and image["mimeType"] == "image/jpeg" and image["data"], "image block")
        check(p.call(TOOL_FRAMES, session_id=SESSION_ID, include_data=True)[0]["isError"], "include_data needs a step")
        check(p.call(TOOL_FRAMES, session_id=SESSION_ID, step=1, include_data=True)[0]["isError"], "a step without a frame")


def test_create_bug_from_session_uses_the_cli_gates():
    with Project() as p:
        result, data, _t = p.call(TOOL_BUG, session_id=SESSION_ID, step=5, severity="high",
                                  expected="Widgets load")
        check(not result["isError"] and data["bug_id"].startswith("BUG-"), f"bug: {data}")
        bug = json.loads((p.root / "docs" / "qa" / "bugs" / data["bug_id"] / "bug.json").read_text(encoding="utf-8"))
        check(bug["source"]["session_id"] == SESSION_ID and bug["severity"] == "high", "bug content")
        check(p.call(TOOL_BUG, session_id=SESSION_ID, step=99)[0]["isError"], "a missing step")
        check(p.call(TOOL_BUG, session_id=SESSION_ID)[0]["isError"], "step is required")
        check(p.call(TOOL_BUG, session_id=SESSION_ID, step=5, severity="urgent")[0]["isError"], "bad severity")


def test_generate_test_returns_code_and_writes_only_inside_the_project():
    with Project() as p:
        result, data, _t = p.call(TOOL_GENERATE, session_id=SESSION_ID, framework="playwright")
        check(not result["isError"] and "page.goto" in data["code"] and "written_to" not in data, f"generate: {data}")
        check(p.call(TOOL_GENERATE, session_id=SESSION_ID, framework="cobol")[0]["isError"], "unknown framework")
        _r, data, _t = p.call(TOOL_GENERATE, session_id=SESSION_ID, framework="robot", write=True)
        check((p.root / data["written_to"]).is_file(), "the file is written under the project")
        check(p.call(TOOL_GENERATE, session_id=SESSION_ID, framework="robot", write=True)[0]["isError"],
              "an existing file needs overwrite")
        check(not p.call(TOOL_GENERATE, session_id=SESSION_ID, framework="robot", write=True, overwrite=True)[0]["isError"],
              "overwrite works when asked")
        result, data, _t = p.call(TOOL_GENERATE, session_id=SESSION_ID, framework="robot", write=True, directory="../escape")
        check(result["isError"] and not (p.root.parent / "escape").exists(), "directory must stay inside the project")


def generate_robot(project, **extra):
    return project.call(TOOL_GENERATE, session_id=SESSION_ID, framework="robot", write=True, **extra)


def test_generate_test_never_writes_through_a_symlink_or_outside_the_project():
    with Project() as p, tempfile.TemporaryDirectory() as elsewhere:
        victim = Path(elsewhere) / "victim.txt"
        victim.write_text("precious", encoding="utf-8")
        outside = Path(elsewhere) / "outside"
        outside.mkdir()
        _r, data, _t = generate_robot(p)
        written = p.root / data["written_to"]
        written.unlink()
        written.symlink_to(victim)
        for overwrite in (False, True):
            result, data, _t = generate_robot(p, overwrite=overwrite)
            check(result["isError"], f"a symlink target must be refused (overwrite={overwrite}): {data}")
            check(victim.read_text(encoding="utf-8") == "precious", "the file behind the symlink must stay intact")
        written.unlink()
        (p.root / "linkdir").symlink_to(outside)
        result, _d, _t = generate_robot(p, directory="linkdir")
        check(result["isError"] and not list(outside.iterdir()), "a directory symlink leading outside must be refused")
        for bad in ("../escape", "/tmp/qa-escape", "a/../../escape"):
            result, _d, _t = generate_robot(p, directory=bad)
            check(result["isError"], f"directory {bad!r} must be refused")
        os.link(victim, written)
        result, _d, _t = generate_robot(p, overwrite=True)
        check(result["isError"] and victim.read_text(encoding="utf-8") == "precious",
              "a hard link to another file is not overwritten")


def test_write_test_validates_the_generated_file_name():
    for name in ("", ".", "..", "a/b.robot", "..\\evil.robot", "x\x00y.robot", "../x"):
        try:
            qa_mcp._safe_filename(name)
        except qa_mcp.ToolError:
            continue
        raise Failure(f"file name {name!r} must be refused")
    check(qa_mcp._safe_filename("login.robot") == "login.robot", "a plain name passes")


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
    print(f"mcp tests: {len(TESTS) - len(failures)}/{len(TESTS)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
