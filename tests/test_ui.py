#!/usr/bin/env python3
"""Security and behavior tests for the local UI served by the daemon (spec 006, ADR 0010).

The daemon runs in-process on an ephemeral loopback port (the helpers of `test_daemon.py`). The
page itself is exercised in a real browser by hand (see tests/e2e/README.md) and, headlessly, by
`tests/ui-core.test.js`. Failures are reported with explicit checks, not bare `assert`.
"""
from __future__ import annotations

import html
import http.client
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

PKG = Path(__file__).resolve().parents[1]
BIN = PKG / "plugins" / "qa-squad" / "bin"
UI_DIR = BIN / "ui"
sys.path.insert(0, str(BIN))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import qa_daemon  # noqa: E402
import qa_editor  # noqa: E402
import qa_session  # noqa: E402
import test_daemon as td  # noqa: E402  (in-process daemon helpers)
import test_session as ts  # noqa: E402  (fixture helpers)

KEY = td.KEY
GET, POST, PUT, DELETE = "GET", "POST", "PUT", "DELETE"
API = "/v1/ui/sessions"
SESSION = API + "/sample-login"
HOSTILE = '<img src=x onerror=alert(1)>"\'</script>'
SECRET = "Bearer abcdefghijklmnopqrstuvwxyz0123456789"
Failure = td.Failure
check = td.check


def own_origin(d):
    return f"http://{td.LOOPBACK}:{d.port}"


def ui_headers(d, method, path, body=b"", ttl=3600, key=KEY, expires=None, signed_expires=None):
    """Headers of a request signed with a UI key derived for `signed_expires` (default: the header's value)."""
    expires = int(time.time()) + ttl if expires is None else expires
    derived = qa_daemon.derive_ui_key(bytes.fromhex(key), expires if signed_expires is None else signed_expires, d.ctx.ui_salt)
    headers = qa_daemon.sign_headers(derived, method, path, body)
    headers[qa_daemon.UI_EXPIRES_HEADER] = str(expires)
    return headers


def ui(d, method, path, payload=None, origin=True, **kwargs):
    """A request as the page makes it: a UI key and, for writes, the page's own origin."""
    body = b"" if payload is None else json.dumps(payload).encode("utf-8")
    headers = ui_headers(d, method, path, body, **{k: kwargs.pop(k) for k in list(kwargs) if k in ("ttl", "key", "expires", "signed_expires")})
    return d.request(method, path, body, key=None, presigned=headers, origin=own_origin(d) if origin is True else origin, **kwargs)


def raw(d, method, path, headers=None, origin=None):
    """A request whose reply is not JSON (the page, a video): (status, body bytes, reply headers)."""
    conn = http.client.HTTPConnection(td.LOOPBACK, d.port, timeout=10)
    conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    conn.putheader("Host", d.host())
    if origin:
        conn.putheader("Origin", origin)
    for name, value in (headers or {}).items():
        conn.putheader(name, value)
    conn.endheaders()
    reply = conn.getresponse()
    body = reply.read()
    out = (reply.status, body, dict(reply.getheaders()))
    conn.close()
    return out


def put_session(d, mutate=None, video=None):
    folder = ts.make_session(d.sessions, mutate)
    if video is not None:
        meta = ts.read_json(folder / "meta.json")
        meta["capture"]["video"] = True
        ts.write_json(folder / "meta.json", meta)
        (folder / "video.webm").write_bytes(video)
        qa_session.write_checksums(folder)
    return folder


def steps_on_disk(d):
    return ts.read_json(d.sessions / "sample-login" / "steps.json")["steps"]


# ------------------------------------------------------------------------------ static page
def test_the_page_and_its_assets_are_public_and_locked_down():
    with td.Daemon() as d:
        for name, kind in (("/ui", "text/html"), ("/ui/", "text/html"), ("/ui/core.js", "text/javascript"),
                           ("/ui/app.js", "text/javascript"), ("/ui/app.css", "text/css")):
            conn = http.client.HTTPConnection(td.LOOPBACK, d.port, timeout=10)
            conn.request(GET, name, headers={"Host": d.host()})
            reply = conn.getresponse()
            body = reply.read()
            check(reply.status == 200 and reply.getheader("Content-Type", "").startswith(kind), f"{name}: {reply.status}")
            policy = reply.getheader("Content-Security-Policy", "")
            check("default-src 'none'" in policy and "frame-ancestors 'none'" in policy and "script-src 'self'" in policy, f"CSP: {policy}")
            check("unsafe-inline" not in policy and "unsafe-eval" not in policy, "no unsafe CSP source")
            check(reply.getheader("X-Frame-Options") == "DENY" and reply.getheader("X-Content-Type-Options") == "nosniff", "framing and sniffing")
            check(reply.getheader("Cache-Control") == "no-store" and body, "no-store and a body")
            conn.close()


def test_unknown_assets_and_traversal_never_reach_the_disk():
    with td.Daemon() as d:
        for path in ("/ui/index.html", "/ui/missing.js", "/ui/%2e%2e/qa_daemon.py", "/ui/..%2fqa_daemon.py", "/ui/..%5cqa_daemon.py",
                     "/ui/%00", "/ui/app.js%00.css", "/ui/ui/app.js", "/ui/core.js/x"):
            status = raw(d, GET, path)[0]
            check(status in (400, 401, 404), f"{path!r}: {status}")
            check(status != 200, f"{path!r} must not be served")


def test_the_page_checks_host_and_site():
    with td.Daemon() as d:
        for host in ("evil.example", f"evil.example:{d.port}", f"{td.LOOPBACK}:{d.port + 1}"):
            conn = http.client.HTTPConnection(td.LOOPBACK, d.port, timeout=10)
            conn.request(GET, "/ui", headers={"Host": host})
            check(conn.getresponse().status == 403, f"host {host}")
            conn.close()
        check(raw(d, GET, "/ui", {"Sec-Fetch-Site": "cross-site"})[0] == 403, "cross-site navigation")
        check(raw(d, GET, "/ui", {"Sec-Fetch-Site": "none"})[0] == 200, "typed address")
        check(raw(d, GET, "/ui", origin=td.EVIL_ORIGIN)[0] == 403, "foreign origin")
        check(raw(d, POST, "/ui", {"Content-Length": "0"})[0] in (401, 403, 405), "the page is read only")


def test_the_ui_files_hold_no_external_resource():
    pattern = re.compile(r"https?://|//[a-z0-9.-]+\.[a-z]{2,}|@import|\burl\(\s*['\"]?(?!data:)|\bimport\s*\(|\bWebSocket\b|\bEventSource\b|sendBeacon")
    files = sorted(UI_DIR.iterdir())
    check({f.name for f in files} == {"index.html", "core.js", "app.js", "app.css"}, f"unexpected files: {[f.name for f in files]}")
    for file in files:
        text = file.read_text(encoding="utf-8")
        found = pattern.findall(text)
        check(not found, f"{file.name} references an external resource: {found}")
    html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    for ref in re.findall(r'(?:src|href)="([^"]*)"', html):
        check(ref.startswith("/ui/") or ref == "data:,", f"index.html loads {ref!r}")
    check("<script>" not in html and "onclick" not in html.lower() and "style=" not in html.lower(), "no inline script or style")


def test_the_page_script_has_no_html_sink():
    sinks = re.compile(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\s*\(|new Function|\.srcdoc\b|setAttribute\(\s*['\"]on", re.I)
    for name in ("app.js", "core.js"):
        found = sinks.findall((UI_DIR / name).read_text(encoding="utf-8"))
        check(not found, f"{name} uses an HTML sink: {found}")


# ------------------------------------------------------------------------------ authentication
def test_data_routes_need_a_signature_and_accept_a_ui_key():
    with td.Daemon() as d:
        put_session(d)
        check(d.request(GET, API, key=None)[0] == 401, "unsigned")
        check(d.request(GET, API, key=td.OTHER_KEY)[0] == 401, "wrong daemon key")
        status, body, _h = d.request(GET, API)
        check(status == 200 and body["sessions"][0]["id"] == "sample-login" and body["sessions"][0]["manual_case"] is False, f"{status} {body}")
        status, body, _h = ui(d, GET, API)
        check(status == 200 and len(body["sessions"]) == 1, f"UI key: {status}")
        nonce = d.last["signed"][qa_daemon.NONCE_HEADER]
        derived_reply = qa_daemon.response_signature(qa_daemon.derive_ui_key(bytes.fromhex(KEY), int(d.last["signed"][qa_daemon.UI_EXPIRES_HEADER]), d.ctx.ui_salt),
                                                      nonce, 200, qa_daemon.sha256_hex(d.last["raw"]))
        check(_h.get(qa_daemon.RESPONSE_SIGNATURE_HEADER) == derived_reply, "the reply is signed with the UI key")


def test_ui_keys_expire_cannot_be_stretched_and_cannot_leave_the_ui():
    with td.Daemon() as d:
        put_session(d)
        check(ui(d, GET, API, expires=int(time.time()) - 5)[0] == 401, "expired")
        check(ui(d, GET, API, ttl=qa_daemon.UI_MAX_TTL_SECONDS + 600)[0] == 401, "too far in the future")
        soon = int(time.time()) + 100
        check(ui(d, GET, API, expires=soon + 5000, signed_expires=soon)[0] == 401, "an expiry that was not signed for")
        check(ui(d, GET, API, key=td.OTHER_KEY)[0] == 401, "derived from another key")
        replay = ui_headers(d, GET, API)
        check(d.request(GET, API, key=None, presigned=replay)[0] == 200, "first use")
        check(d.request(GET, API, key=None, presigned=replay)[0] == 401, "a replayed nonce")
        for method, path in ((GET, "/v1/sessions"), (GET, "/v1/health"), (POST, "/v1/shutdown"), (POST, "/v1/sessions"), (PUT, "/v1/sessions/x/files/meta.json")):
            body = json.dumps({"id": "x"}).encode() if method == POST else b""
            headers = ui_headers(d, method, path, body)
            check(d.request(method, path, body, key=None, presigned=headers)[0] == 403, f"a UI key must not reach {method} {path}")
        check(d.request(GET, "/v1/health")[0] == 200, "the daemon is still up")


def test_the_extension_and_the_ui_do_not_share_origins():
    with td.Daemon() as d:
        status, _b, headers = d.request(GET, "/v1/sessions", origin=own_origin(d))
        check(status == 403 and "Access-Control-Allow-Origin" not in headers, f"the page must not call extension routes: {status}")
        check(d.request(GET, API, origin=td.EXT_ORIGIN)[0] == 403, "the extension must not call UI routes")
        check(d.request("OPTIONS", API, key=None, origin=own_origin(d))[0] == 403, "no preflight for the page's own origin")
        check(d.request(GET, API, origin=td.EVIL_ORIGIN)[0] == 403, "foreign origin")
        check(d.request(GET, API, origin="http://localhost.evil.example")[0] == 403, "look-alike origin")


# ------------------------------------------------------------------------------ writes (CSRF)
EDIT = {"op": "move", "index": 3, "to": 2}


def test_writes_need_the_pages_own_origin_a_signature_and_a_same_site_request():
    with td.Daemon() as d:
        put_session(d)
        before = steps_on_disk(d)
        for label, kwargs in (
            ("no origin", {"origin": None}), ("foreign origin", {"origin": td.EVIL_ORIGIN}), ("extension origin", {"origin": td.EXT_ORIGIN}),
            ("null origin", {"origin": "null"}), ("cross-site fetch", {"headers": {"Sec-Fetch-Site": "cross-site"}}),
            ("same-site fetch", {"headers": {"Sec-Fetch-Site": "same-site"}}),
        ):
            status = ui(d, POST, SESSION + "/edit", EDIT, **kwargs)[0]
            check(status == 403, f"{label}: {status}")
        body = json.dumps(EDIT).encode()
        check(d.request(POST, SESSION + "/edit", body, key=None, origin=own_origin(d))[0] == 401, "own origin without a signature")
        wrong = ui_headers(d, POST, SESSION + "/edit", b"{}")
        check(d.request(POST, SESSION + "/edit", body, key=None, presigned=wrong, origin=own_origin(d))[0] == 401, "signed for another body")
        check(steps_on_disk(d) == before, "no refused request may change the session")
        status, detail, _h = ui(d, POST, SESSION + "/edit", EDIT, headers={"Sec-Fetch-Site": "same-origin"})
        check(status == 200 and detail["steps"][2]["name"] == "Password", f"{status}")
        for method, path in ((PUT, SESSION + "/manual"), (DELETE, SESSION + "/manual")):
            check(ui(d, method, path, {"title": "x"} if method == PUT else None, origin=None)[0] == 403, f"{method} needs the origin")


# ------------------------------------------------------------------------------ session routes
def test_detail_shows_steps_counts_and_options():
    with td.Daemon() as d:
        put_session(d)
        status, detail, _h = ui(d, GET, SESSION)
        check(status == 200 and detail["id"] == "sample-login" and len(detail["steps"]) == 6, f"{status}")
        first = detail["steps"][4]
        check(first["index"] == 4 and "click" in first["label"] and "console" in first and "requests" in first, f"{first}")
        check("{{faker.internet.email}}" in detail["faker"] and "title" in detail["assertion_types"] and "playwright" in detail["frameworks"], "options")
        check(detail["manual_case"] is None and detail["video"] is False, "no case and no video yet")


def test_edit_changes_the_files_and_the_regenerated_test_follows():
    with td.Daemon() as d:
        put_session(d)
        status, body, _h = ui(d, GET, SESSION + "/test")
        before = body["code"]
        check(status == 200 and body["filename"] == "sample-login.spec.js", f"{status} {body}")
        for request in (EDIT, {"op": "select_selector", "index": 4, "alternative": 2},
                        {"op": "set_value", "index": 3, "value_template": "{{faker.internet.email}}"},
                        {"op": "add_assertion", "index": 5, "type": "title", "expected": "Dashboard"}):
            status, detail, _h = ui(d, POST, SESSION + "/edit", request)
            check(status == 200, f"{request}: {status} {detail}")
        disk = steps_on_disk(d)
        check(disk[2]["name"] == "Password" and disk[4]["selector_pinned"] is True, "steps.json changed")
        check(not qa_session.validate_session(d.sessions / "sample-login", require_checksums=True), "SHA256SUMS refreshed")
        code = ui(d, GET, SESSION + "/test")[1]["code"]
        check(code != before and 'page.locator("form > button")' in code and "faker.internet.email()" in code and "toHaveTitle" in code, "regenerated test")
        check("Scenario" in ui(d, GET, SESSION + "/test?framework=gherkin")[1]["code"], "other frameworks work")
        check(ui(d, GET, SESSION + "/test?framework=cobol")[0] == 400, "unknown framework")


def test_refused_edits_answer_400_and_leave_the_session_alone():
    with td.Daemon() as d:
        put_session(d)
        before = steps_on_disk(d)
        for payload in ({"op": "nope"}, {"op": "move", "index": 99, "to": 0}, {"op": "set_value", "index": 3, "value": "x"},
                        {"op": "set_value", "index": 2, "value": SECRET}, {"op": "set_value", "index": 2, "value_template": "{{faker.x.y}}"}):
            status, body, _h = ui(d, POST, SESSION + "/edit", payload)
            check(status == 400 and "error" in body, f"{payload}: {status}")
        check(ui(d, POST, SESSION + "/edit", None)[0] == 400, "an empty body")
        check(d.request(POST, SESSION + "/edit", b"[]", key=None, presigned=ui_headers(d, POST, SESSION + "/edit", b"[]"),
                        origin=own_origin(d))[0] == 400, "a JSON array")
        check(steps_on_disk(d) == before, "unchanged")


def test_session_ids_cannot_reach_other_folders():
    with td.Daemon() as d:
        put_session(d)
        outside = d.tmp / "outside"
        shutil.copytree(td.FIXTURE, outside)
        (d.sessions / "linked").symlink_to(outside, target_is_directory=True)
        (d.sessions / ".hidden").mkdir()
        for sid, expected in (("..", 400), ("%2e%2e", 400), ("..%2f..%2fetc", 400), ("a%5cb", 400), (".hidden", 400), ("sample-login%0a", 400),
                              ("x" * 65, 400), ("missing", 404), ("linked", 404)):
            status = ui(d, GET, f"{API}/{sid}")[0]
            check(status == expected, f"{sid!r}: {status}")
            status = ui(d, POST, f"{API}/{sid}/edit", EDIT)[0]
            check(status in (400, 404), f"edit {sid!r}: {status}")
        check([r["id"] for r in ui(d, GET, API)[1]["sessions"]] == ["sample-login"], "a linked folder is not listed")
        check(steps_on_disk(d) == ts.read_json(outside / "steps.json")["steps"], "sanity: same fixture")


def test_an_invalid_or_leaking_session_is_not_shown():
    with td.Daemon() as d:
        folder = put_session(d, lambda p: (p / "steps.json").write_text("{", encoding="utf-8"))
        status, body, _h = ui(d, GET, SESSION)
        check(status == 422 and "invalid" in body["error"], f"{status} {body}")
        shutil.rmtree(folder)
        steps = ts.read_json(td.FIXTURE / "steps.json")
        steps["steps"][2]["value"] = "hunter2hunter2"
        steps["steps"][2]["name"] = "Password"
        put_session(d, lambda p: ts.write_json(p / "steps.json", steps))
        status, body, _h = ui(d, GET, SESSION)
        check(status == 422 and "mask" in body["error"], f"{status} {body}")


def test_hostile_session_text_is_data_only():
    with td.Daemon() as d:
        def hostile(path):
            steps = ts.read_json(path / "steps.json")
            steps["steps"][2]["name"] = HOSTILE
            ts.write_json(path / "steps.json", steps)
            meta = ts.read_json(path / "meta.json")
            meta["title"] = HOSTILE
            ts.write_json(path / "meta.json", meta)
        put_session(d, hostile)
        status, detail, headers = ui(d, GET, SESSION)
        check(status == 200 and detail["title"] == HOSTILE and HOSTILE in detail["steps"][2]["label"], "data is returned unchanged")
        check(headers["Content-Type"] == "application/json" and headers["X-Content-Type-Options"] == "nosniff", "served as JSON, never sniffed")
        listed = ui(d, GET, API)[1]["sessions"][0]
        check(listed["title"] == HOSTILE, "the list is data too")


# ------------------------------------------------------------------------------ manual case
CASE = {"title": "Login", "steps": [{"action": "Open the page", "step_ref": 1}], "expected_result": "The dashboard opens"}


def test_manual_case_routes_store_and_remove_the_case():
    with td.Daemon() as d:
        put_session(d)
        status, detail, _h = ui(d, PUT, SESSION + "/manual", CASE)
        check(status == 200 and detail["manual_case"]["title"] == "Login", f"{status} {detail}")
        check(ts.read_json(d.sessions / "sample-login" / "manual_case.json")["session"] == "sample-login", "stored in the session")
        check(ui(d, GET, API)[1]["sessions"][0]["manual_case"] is True, "listed with its case")
        check(not qa_session.validate_session(d.sessions / "sample-login", require_checksums=True), "checksums include the case")
        check(ui(d, PUT, SESSION + "/manual", {**CASE, "expected_result": SECRET})[0] == 400, "secrets are refused")
        check(ui(d, PUT, SESSION + "/manual", {**CASE, "steps": []})[0] == 400, "a case needs steps")
        check(ui(d, PUT, SESSION + "/manual", {**CASE, "extra": 1})[0] == 400, "unknown fields")
        body = json.dumps({**CASE, "description": "x" * 300000}).encode()
        check(d.request(PUT, SESSION + "/manual", body, key=None, presigned=ui_headers(d, PUT, SESSION + "/manual", body), origin=own_origin(d))[0] == 413, "size limit")
        status, detail, _h = ui(d, DELETE, SESSION + "/manual")
        check(status == 200 and detail["manual_case"] is None, "removed")
        check(ui(d, DELETE, SESSION + "/manual")[0] == 400, "nothing left to remove")


# ------------------------------------------------------------------------------ video
def test_video_is_served_signed_and_only_when_it_is_a_real_file():
    with td.Daemon() as d:
        data = bytes(range(256)) * 40
        put_session(d, video=data)
        signed = ui_headers(d, GET, SESSION + "/video")
        status, body, headers = raw(d, GET, SESSION + "/video", signed, origin=own_origin(d))
        check(status == 200 and body == data and headers["Content-Type"] == "video/webm", f"{status}")
        derived = qa_daemon.derive_ui_key(bytes.fromhex(KEY), int(signed[qa_daemon.UI_EXPIRES_HEADER]), d.ctx.ui_salt)
        expected = qa_daemon.response_signature(derived, signed[qa_daemon.NONCE_HEADER], 200, qa_daemon.sha256_hex(data))
        check(headers[qa_daemon.RESPONSE_SIGNATURE_HEADER] == expected, "the video reply is signed over its bytes")
        check(raw(d, GET, SESSION + "/video")[0] == 401, "signed requests only")
    with td.Daemon() as d:
        put_session(d)
        check(ui(d, GET, SESSION + "/video")[0] == 404, "no video recorded")
    with td.Daemon() as d:
        folder = put_session(d, video=b"1234")
        secret = d.tmp / "secret.bin"
        secret.write_bytes(b"outside")
        (folder / "video.webm").unlink()
        (folder / "video.webm").symlink_to(secret)
        check(ui(d, GET, SESSION + "/video")[0] == 404, "a linked video is never read")


# ------------------------------------------------------------------------------ CLI and daemon identity
class Squatter(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - http.server API
        body = b'{"ok": true, "service": "qa-squad-daemon", "api": 1}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        return


def test_a_process_squatting_on_the_port_is_not_trusted():
    tmp = Path(tempfile.mkdtemp(prefix="qa-ui-squat-"))
    server = http.server.ThreadingHTTPServer((td.LOOPBACK, 0), Squatter)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        cfg = tmp / "config"
        qa_daemon.save_state({"key": KEY, "port": server.server_address[1], "pid": 1}, cfg)
        check(qa_daemon.verify_daemon(cfg) is False, "an unsigned look-alike must fail the identity check")
        refused = False
        try:
            qa_daemon.ui_url(cfg)
        except ValueError:
            refused = True
        check(refused, "no address, and so no key, is ever produced for a look-alike")
    finally:
        server.shutdown()
        server.server_close()
        shutil.rmtree(tmp, ignore_errors=True)


def test_ui_url_carries_a_scoped_expiring_key_and_never_the_daemon_key():
    with td.Daemon() as d:
        qa_daemon.save_state({"key": KEY, "port": d.port, "pid": 1}, d.cfg)
        now = time.time()
        url = qa_daemon.ui_url(d.cfg, ttl=600, now=now)
        match = re.fullmatch(rf"http://127\.0\.0\.1:{d.port}/ui#k=([0-9a-f]{{64}})&e=([0-9]+)", url)
        check(match is not None and int(match.group(2)) == int(now) + 600, url)
        derived = qa_daemon.derive_ui_key(bytes.fromhex(KEY), int(match.group(2)), d.ctx.ui_salt).hex()
        check(match.group(1) != KEY and match.group(1) == derived, "a derived key")
        check(qa_daemon.derive_ui_key(bytes.fromhex(KEY), int(match.group(2)), b"").hex() != derived, "the run salt is part of the key")
        check(qa_daemon.ui_url(d.cfg, ttl=10 ** 9, now=now).endswith(f"&e={int(now) + qa_daemon.UI_MAX_TTL_SECONDS}"), "the lifetime is capped")
        check(qa_daemon.ui_url(d.cfg, ttl=1, now=now).endswith(f"&e={int(now) + 60}"), "and floored")
        check(qa_daemon.UI_DEFAULT_TTL_SECONDS == 3600, "one hour by default")
        for body in ({"expires": 1}, {"expires": int(now) + qa_daemon.UI_MAX_TTL_SECONDS + 600}, {"expires": True}, {}):
            check(d.json_post("/v1/ui-key", body)[0] == 400, f"refused: {body}")
        check(d.json_post("/v1/ui-key", {"expires": int(now) + 60}, key=None)[0] == 401, "signed callers only")
        status, _b, _h = ui(d, POST, "/v1/ui-key", {"expires": int(now) + 60})
        check(status == 403, f"a UI key cannot ask for another key: {status}")
        refused = False
        try:
            qa_daemon.ui_url(d.cfg / "missing")
        except ValueError:
            refused = True
        check(refused, "no daemon state, no address")


def test_a_restarted_daemon_refuses_every_earlier_ui_key():
    with td.Daemon() as first:
        expires = int(time.time()) + 600
        old = qa_daemon.derive_ui_key(bytes.fromhex(KEY), expires, first.ctx.ui_salt)
        check(ui(first, GET, API, expires=expires)[0] == 200, "the key works on the run that issued it")
    with td.Daemon() as second:
        check(second.ctx.ui_salt != first.ctx.ui_salt, "a new run, a new salt")
        headers = qa_daemon.sign_headers(old, GET, API)
        headers[qa_daemon.UI_EXPIRES_HEADER] = str(expires)
        status = second.request(GET, API, key=None, presigned=headers, origin=own_origin(second))[0]
        check(status == 401, f"a key from a previous run must be refused: {status}")


def test_the_browser_gets_a_redirect_page_and_never_the_key_in_its_command_line():
    tmp = Path(tempfile.mkdtemp(prefix="qa-ui-open-"))
    seen = []
    try:
        url = f"http://127.0.0.1:4321/ui#k={'ab' * 32}&e=1700000000"
        check(qa_daemon.open_ui(url, lambda arg: seen.append(arg) or True, tmp, linger=1) is True, "opened")
        check(len(seen) == 1 and "ab" * 32 not in seen[0] and "k=" not in seen[0], f"argv must not carry the key: {seen}")
        check(seen[0].startswith("file://"), seen[0])
        page = Path(seen[0][len("file://"):])
        check(html.escape(url, quote=True) in page.read_text(encoding="utf-8"), "the page redirects to the address")
        if os.name == "posix":
            check(page.stat().st_mode & 0o777 == 0o600 and page.parent.stat().st_mode & 0o777 == 0o700, "private page and folder")
        for _ in range(100):
            if not page.exists():
                break
            time.sleep(0.1)
        check(not page.exists(), "the page deletes itself")
        old = page.parent / "open-old.html"
        old.write_text("x", encoding="utf-8")
        os.utime(old, (0, 0))
        qa_daemon.write_open_page(url, tmp)
        check(not old.exists(), "stale pages are swept")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_cli_ui_starts_the_daemon_and_prints_a_working_address():
    tmp = Path(tempfile.mkdtemp(prefix="qa-ui-cli-"))
    env = dict(os.environ, QA_SQUAD_CONFIG_DIR=str(tmp / "config"), CLAUDE_PROJECT_DIR=str(tmp))
    cli = [sys.executable, str(BIN / "qa-cli")]
    try:
        shutil.copytree(td.FIXTURE, tmp / ".qa" / "sessions" / "sample-login")
        done = subprocess.run(cli + ["ui", "--no-open", "--port", "0", "--ttl-minutes", "5"], env=env, text=True, capture_output=True, timeout=60)
        check(done.returncode == 0, f"ui failed: {done.stderr}")
        match = re.fullmatch(r"http://127\.0\.0\.1:(\d+)/ui#k=([0-9a-f]{64})&e=(\d+)", done.stdout.strip())
        check(match is not None, f"address: {done.stdout!r}")
        port, ui_key, expires = int(match.group(1)), match.group(2), int(match.group(3))
        check(250 < expires - time.time() < 310, "five minutes")
        state = json.loads((tmp / "config" / "daemon.json").read_text(encoding="utf-8"))
        check(ui_key != state["key"] and state["key"] not in done.stdout + done.stderr, "the daemon key is never printed")
        headers = qa_daemon.sign_headers(bytes.fromhex(ui_key), GET, API)
        headers[qa_daemon.UI_EXPIRES_HEADER] = str(expires)
        conn = http.client.HTTPConnection(td.LOOPBACK, port, timeout=10)
        conn.request(GET, API, headers=headers)
        reply = conn.getresponse()
        rows = json.loads(reply.read())["sessions"]
        check(reply.status == 200 and [r["id"] for r in rows] == ["sample-login"], f"the printed key must work: {reply.status}")
        conn.close()
        again = subprocess.run(cli + ["ui", "--no-open"], env=env, text=True, capture_output=True, timeout=60)
        check(again.returncode == 0 and f":{port}/ui#k=" in again.stdout, f"reuses the running daemon: {again.stderr}")
    finally:
        subprocess.run(cli + ["daemon", "stop"], env=env, text=True, capture_output=True, timeout=30)
        shutil.rmtree(tmp, ignore_errors=True)


def test_cli_ui_opens_the_browser_with_a_path_and_no_key():
    if os.name != "posix":
        return
    tmp = Path(tempfile.mkdtemp(prefix="qa-ui-argv-"))
    recorder = tmp / "browser.sh"
    recorder.write_text(f'#!/bin/sh\nprintf \'%s\\n\' "$@" > "{tmp}/argv.txt"\n', encoding="utf-8")
    recorder.chmod(0o700)
    env = dict(os.environ, QA_SQUAD_CONFIG_DIR=str(tmp / "config"), CLAUDE_PROJECT_DIR=str(tmp), BROWSER=str(recorder))
    cli = [sys.executable, str(BIN / "qa-cli")]
    try:
        shutil.copytree(td.FIXTURE, tmp / ".qa" / "sessions" / "sample-login")
        done = subprocess.run(cli + ["ui", "--port", "0"], env=env, text=True, capture_output=True, timeout=60)
        check(done.returncode == 0, f"ui failed: {done.stderr}")
        key = re.search(r"#k=([0-9a-f]{64})", done.stdout).group(1)
        argv = (tmp / "argv.txt").read_text(encoding="utf-8")
        check(key not in argv and "#k=" not in argv, f"the browser command line must not carry the key: {argv!r}")
        page = Path(argv.strip().replace("file://", "", 1))
        check(page.parent == tmp / "config" / qa_daemon.UI_OPEN_DIR, f"a private redirect page: {argv!r}")
        check(not any(key in line for line in subprocess.run(["ps", "-eo", "args"], text=True, capture_output=True).stdout.splitlines()),
              "the key is in no process command line")
    finally:
        subprocess.run(cli + ["daemon", "stop"], env=env, text=True, capture_output=True, timeout=30)
        shutil.rmtree(tmp, ignore_errors=True)


def test_the_daemon_finishes_an_interrupted_edit_when_it_starts():
    import test_editor as te
    with te.Session() as session:
        before = session.snapshot()
        te.crash_after_first_write(session, {"op": "delete", "index": 1})
        check(qa_editor.journal_dir(session.root).is_dir(), "an interrupted edit leaves its journal")
        lines = []
        server = qa_daemon.make_server(session.tmp, port=0, cfg=session.tmp / "cfg", logger=lines.append)
        try:
            check(session.snapshot() == before, "the session was rolled back at start")
            check(any("recovered session" in line for line in lines), f"logged: {lines}")
        finally:
            server.server_close()


def test_suite_show_mentions_the_manual_case():
    tmp = Path(tempfile.mkdtemp(prefix="qa-ui-suite-"))
    try:
        check(ts.run(tmp, "session", "import", str(ts.FIXTURE)).returncode == 0, "import")
        check(ts.run(tmp, "suite", "create", "smoke").returncode == 0, "create")
        check(ts.run(tmp, "suite", "add", "smoke", "sample-login").returncode == 0, "add")
        check("manual case" not in ts.run(tmp, "suite", "show", "smoke").stdout, "no case yet")
        qa_editor.save_manual_case(tmp / ".qa" / "sessions" / "sample-login", CASE)
        shown = ts.run(tmp, "suite", "show", "smoke").stdout
        check("(manual case: 1 steps)" in shown, shown)
        entry = json.loads(ts.run(tmp, "suite", "show", "smoke", "--json").stdout)["entries"][0]
        check(entry["manual_case"] == {"title": "Login", "steps": 1}, f"{entry}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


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
    print(f"ui tests: {len(TESTS) - len(failures)}/{len(TESTS)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
