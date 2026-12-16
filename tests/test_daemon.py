#!/usr/bin/env python3
"""Security and behavior tests for the local daemon (`qa_daemon.py`, `qa-cli daemon`).

The server runs in-process on an ephemeral loopback port. Requests go through `http.client` with
hand-built headers so `Host`, `Origin` and `Content-Length` can be forged. No browser is used.
"""
from __future__ import annotations

import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

PKG = Path(__file__).resolve().parents[1]
BIN = PKG / "plugins" / "qa-squad" / "bin"
CLI = BIN / "qa-cli"
FIXTURE = PKG / "tests" / "fixtures" / "sessions" / "sample-login"
sys.path.insert(0, str(BIN))
import qa_daemon  # noqa: E402
import qa_session  # noqa: E402

LOOPBACK = qa_daemon.LOOPBACK_HOST
TOKEN = "t" * 64
EXT_ORIGIN = qa_daemon.origin_for(qa_daemon.EXTENSION_ID)
EVIL_ORIGIN = "https://evil.example"
SESSION_ID = "sample-login"
AUTH = "Authorization"
SESSIONS_PATH = "/v1/sessions"
SUMS = qa_session.SUMS_FILE
SHUTDOWN_PATH = "/v1/shutdown"
HAR = qa_session.HAR_FILE
PUT, POST, GET = "PUT", "POST", "GET"


class Failure(Exception):
    pass


def check(condition, message):
    if not condition:
        raise Failure(message)


class Daemon:
    """A server on an ephemeral port plus helpers to talk to it."""

    def __init__(self, token=TOKEN, cfg=None, max_upload=qa_daemon.MAX_UPLOAD_BYTES):
        self.tmp = Path(tempfile.mkdtemp(prefix="qa-daemon-test-"))
        self.sessions = self.tmp / "sessions"
        self.cfg = cfg or self.tmp / "config"
        self.pairing = qa_daemon.PairingStore(self.cfg)
        self.ctx = qa_daemon.DaemonContext(
            self.sessions, lambda: token, {EXT_ORIGIN}, pairing=self.pairing, max_upload_bytes=max_upload)
        self.server = qa_daemon.DaemonServer(self.ctx, port=0)
        self.port = self.ctx.port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.server.shutdown()
        self.server.server_close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def host(self):
        return f"{LOOPBACK}:{self.port}"

    def request(self, method, path, body=b"", headers=None, token=TOKEN, origin=None, host=None,
                content_length=None):
        conn = http.client.HTTPConnection(LOOPBACK, self.port, timeout=10)
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        conn.putheader("Host", self.host() if host is None else host)
        if token:
            conn.putheader(AUTH, f"Bearer {token}")
        if origin:
            conn.putheader("Origin", origin)
        for key, value in (headers or {}).items():
            conn.putheader(key, value)
        conn.putheader("Content-Length", str(len(body) if content_length is None else content_length))
        conn.endheaders()
        if body:
            conn.send(body)
        reply = conn.getresponse()
        raw = reply.read()
        out = (reply.status, json.loads(raw) if raw else None, dict(reply.getheaders()))
        conn.close()
        return out

    def json_post(self, path, payload, **kwargs):
        return self.request(POST, path, json.dumps(payload).encode("utf-8"), **kwargs)


def fixture_files(mutate=None):
    files = {p.name: p.read_bytes() for p in FIXTURE.iterdir() if p.is_file() and p.name != SUMS}
    if mutate:
        mutate(files)
    return files


def sums_for(files):
    import hashlib
    lines = [f"{hashlib.sha256(data).hexdigest()}  {name}" for name, data in sorted(files.items())]
    return ("\n".join(lines) + "\n").encode("utf-8")


def upload(daemon, files, session_id=SESSION_ID, with_sums=True, finish=True):
    status, body, _h = daemon.json_post(SESSIONS_PATH, {"id": session_id})
    check(status == 201, f"open failed: {status} {body}")
    for name, data in sorted(files.items()):
        status, body, _h = daemon.request(PUT, f"{SESSIONS_PATH}/{session_id}/files/{name}", data)
        check(status == 200, f"put {name} failed: {status} {body}")
    if with_sums:
        daemon.request(PUT, f"{SESSIONS_PATH}/{session_id}/files/{SUMS}", sums_for(files))
    if not finish:
        return None
    return daemon.json_post(f"{SESSIONS_PATH}/{session_id}/finish", {})


# ------------------------------------------------------------------ authentication and routing
def test_request_without_token_is_401_and_hides_unknown_routes():
    with Daemon() as d:
        for method, path in ((GET, SESSIONS_PATH), (POST, SESSIONS_PATH), (GET, "/v1/nothing"), (POST, SHUTDOWN_PATH)):
            status, body, headers = d.request(method, path, token=None)
            check(status == 401, f"{method} {path} must be 401, got {status}")
            check(headers.get("WWW-Authenticate") == "Bearer", "401 must advertise Bearer")
        check(d.request(GET, SESSIONS_PATH, token="wrong" * 13)[0] == 401, "a wrong token must be 401")
        check(d.request(GET, SESSIONS_PATH, token="t" * 63)[0] == 401, "a prefix of the token must be 401")
        status, _b, _h = d.request(GET, SESSIONS_PATH, token=None, headers={AUTH: f"Basic {TOKEN}"})
        check(status == 401, "another scheme must be 401")
        check(d.request(GET, "/v1/nothing")[0] == 404, "unknown route with a token is 404")
        check(d.request("PATCH", SESSIONS_PATH)[0] in (405, 501), "unsupported method must be refused")


def test_token_is_compared_in_constant_time():
    calls = []
    real = qa_daemon.hmac.compare_digest

    def spy(a, b):
        calls.append((len(a), len(b)))
        return real(a, b)

    qa_daemon.hmac.compare_digest = spy
    try:
        with Daemon() as d:
            d.request(GET, SESSIONS_PATH, token="x" * 64)
            d.request(GET, SESSIONS_PATH, token="short")
    finally:
        qa_daemon.hmac.compare_digest = real
    check(len(calls) == 2, f"every token check must use hmac.compare_digest, saw {calls}")


def test_valid_token_with_unknown_origin_is_403():
    with Daemon() as d:
        for origin in (EVIL_ORIGIN, "null", "chrome-extension://" + "a" * 32, "http://localhost:" + str(d.port)):
            status, _b, headers = d.request(GET, SESSIONS_PATH, origin=origin)
            check(status == 403, f"origin {origin!r} must be 403, got {status}")
            check("Access-Control-Allow-Origin" not in headers, "no CORS headers for an unknown origin")
        status, body, headers = d.request(GET, SESSIONS_PATH, origin=EXT_ORIGIN)
        check(status == 200 and body == {"sessions": []}, f"the extension origin must pass: {status}")
        check(headers.get("Access-Control-Allow-Origin") == EXT_ORIGIN and headers.get("Vary") == "Origin", "CORS echo")
        check(d.request(GET, SESSIONS_PATH)[0] == 200, "a request without Origin and a valid token passes")


def test_host_other_than_loopback_is_403():
    with Daemon() as d:
        for host in ("evil.example", f"evil.example:{d.port}", f"{LOOPBACK}:{d.port + 1}", LOOPBACK, ""):
            status, _b, _h = d.request(GET, SESSIONS_PATH, host=host)
            check(status == 403, f"Host {host!r} must be 403, got {status}")
        for host in (f"localhost:{d.port}", f"LOCALHOST:{d.port}", d.host()):
            check(d.request(GET, SESSIONS_PATH, host=host)[0] == 200, f"Host {host!r} must pass")


def test_preflight_requires_a_known_origin_and_never_a_token():
    with Daemon() as d:
        status, _b, headers = d.request("OPTIONS", SESSIONS_PATH, token=None, origin=EXT_ORIGIN,
                                        headers={"Access-Control-Request-Private-Network": "true"})
        check(status == 204, f"preflight must be 204, got {status}")
        check(AUTH in headers["Access-Control-Allow-Headers"], "Authorization must be allowed")
        check(headers.get("Access-Control-Allow-Private-Network") == "true", "private network opt-in")
        check(d.request("OPTIONS", SESSIONS_PATH, token=None, origin=EVIL_ORIGIN)[0] == 403, "unknown origin")
        check(d.request("OPTIONS", SESSIONS_PATH, token=None)[0] == 403, "a preflight needs an origin")


def test_responses_are_not_cacheable():
    with Daemon() as d:
        _s, _b, headers = d.request(GET, SESSIONS_PATH)
        check(headers.get("Cache-Control") == "no-store", "Cache-Control: no-store is required")
        check(headers.get("X-Content-Type-Options") == "nosniff", "nosniff is required")
        _s, _b, health_headers = d.request(GET, "/v1/health", token=None)
        check(health_headers.get("Cache-Control") == "no-store", "health is not cacheable either")


# ------------------------------------------------------------------ paths and limits
def test_path_traversal_is_400():
    with Daemon() as d:
        status, _b, _h = d.json_post(SESSIONS_PATH, {"id": SESSION_ID})
        check(status == 201, "setup")
        bad_paths = [
            f"{SESSIONS_PATH}/{SESSION_ID}/files/../../etc/passwd",
            f"{SESSIONS_PATH}/{SESSION_ID}/files/%2e%2e/%2e%2e/etc/passwd",
            f"{SESSIONS_PATH}/{SESSION_ID}/files/frames%2f..%2f..%2fmeta.json",
            f"{SESSIONS_PATH}/{SESSION_ID}/files/frames\\..\\meta.json",
            f"{SESSIONS_PATH}/../files/meta.json",
            f"{SESSIONS_PATH}/%2e%2e/finish",
            f"{SESSIONS_PATH}/{SESSION_ID}/files/a%00b.json",
        ]
        for path in bad_paths:
            status, body, _h = d.request(PUT, path, b"x")
            check(status == 400, f"{path} must be 400, got {status} {body}")
        check(not (d.tmp / "etc").exists() and not (d.sessions.parent / "meta.json").exists(), "nothing escaped")
        for name in ("evil.sh", "frames/../x.jpg", "frames/a.txt", "video.webm", "frames/deep/step-1.jpg"):
            status, _b, _h = d.request(PUT, f"{SESSIONS_PATH}/{SESSION_ID}/files/{name}", b"x")
            check(status == 400, f"file name {name!r} must be 400, got {status}")
        for bad_id in ("..", ".hidden", "a%20b", "x" * 80):
            check(d.json_post(SESSIONS_PATH, {"id": bad_id})[0] == 400, f"id {bad_id!r} must be 400")
            check(d.request(POST, f"{SESSIONS_PATH}/{bad_id}/finish")[0] in (400, 404), f"finish id {bad_id!r}")


def test_oversize_bodies_are_413_and_framing_is_strict():
    with Daemon() as d:
        d.json_post(SESSIONS_PATH, {"id": SESSION_ID})
        too_big_json = qa_daemon.MAX_JSON_BYTES + 1
        check(d.request(POST, SESSIONS_PATH, content_length=too_big_json)[0] == 413, "JSON body limit")
        too_big_chunk = qa_daemon.MAX_CHUNK_BYTES + 1
        check(d.request(PUT, f"{SESSIONS_PATH}/{SESSION_ID}/chunks/video?index=0", content_length=too_big_chunk)[0] == 413,
              "chunk limit")
        too_big_file = qa_daemon.MAX_FILE_BYTES + 1
        check(d.request(PUT, f"{SESSIONS_PATH}/{SESSION_ID}/files/meta.json", content_length=too_big_file)[0] == 413,
              "file limit")
        status, _b, _h = d.request(PUT, f"{SESSIONS_PATH}/{SESSION_ID}/files/meta.json", b"x", headers={"Transfer-Encoding": "chunked"})
        check(status == 400, "Transfer-Encoding must be refused")
        for value in ("-1", "1e3", "abc", "²"):
            status, _b, _h = d.request(PUT, f"{SESSIONS_PATH}/{SESSION_ID}/files/meta.json", headers={"Content-Length": value}, content_length=0)
            check(status in (400, 413), f"Content-Length {value!r} must be refused, got {status}")


def test_short_body_is_400_and_leaves_no_partial_file():
    with Daemon() as d:
        d.json_post(SESSIONS_PATH, {"id": SESSION_ID})
        sock = socket.create_connection((LOOPBACK, d.port), timeout=10)
        head = (f"PUT {SESSIONS_PATH}/{SESSION_ID}/files/meta.json HTTP/1.1\r\nHost: {d.host()}\r\n"
                f"{AUTH}: Bearer {TOKEN}\r\nContent-Length: 50\r\n\r\nabc")
        sock.sendall(head.encode("ascii"))
        sock.shutdown(socket.SHUT_WR)
        reply = sock.recv(4096).decode("latin-1")
        sock.close()
        check(" 400 " in reply.split("\r\n", 1)[0], f"a short body must be 400: {reply[:40]}")
        check(not (d.sessions / f".upload-{SESSION_ID}" / "meta.json").exists(), "no partial file may remain")


def test_upload_budget_is_enforced():
    with Daemon(max_upload=100) as d:
        d.json_post(SESSIONS_PATH, {"id": SESSION_ID})
        check(d.request(PUT, f"{SESSIONS_PATH}/{SESSION_ID}/files/meta.json", b"x" * 60)[0] == 200, "within budget")
        check(d.request(PUT, f"{SESSIONS_PATH}/{SESSION_ID}/files/steps.json", b"x" * 60)[0] == 413, "over budget")
        check(d.request(PUT, f"{SESSIONS_PATH}/{SESSION_ID}/chunks/video?index=0", b"y" * 60)[0] == 413, "chunk over budget")


def test_bind_refuses_non_loopback_addresses():
    ctx = qa_daemon.DaemonContext(Path(tempfile.mkdtemp()), lambda: TOKEN, set())
    try:
        for host in ("0.0.0.0", "", "::", "192.168.1.10"):
            try:
                qa_daemon.DaemonServer(ctx, host=host, port=0)
            except ValueError:
                continue
            raise Failure(f"binding {host!r} must be refused")
    finally:
        shutil.rmtree(ctx.sessions_dir, ignore_errors=True)
    with tempfile.TemporaryDirectory() as cfg:
        env = dict(os.environ, QA_SQUAD_CONFIG_DIR=cfg)
        proc = subprocess.run([sys.executable, str(CLI), "daemon", "start", "--host", "0.0.0.0"],
                              env=env, text=True, capture_output=True)
        check(proc.returncode == 2 and "only binds" in proc.stderr, f"CLI must refuse 0.0.0.0: {proc.stderr}")
        check(not (Path(cfg) / qa_daemon.STATE_FILE).exists(), "a refused start must not create state")


# ------------------------------------------------------------------ upload protocol
def test_upload_stores_a_valid_session_and_is_idempotent():
    with Daemon() as d:
        status, body, _h = upload(d, fixture_files())
        check(status == 201 and body == {"id": SESSION_ID, "status": "imported"}, f"finish: {status} {body}")
        check(qa_session.validate_session(d.sessions / SESSION_ID, require_checksums=True) == [], "stored session valid")
        check(not list(d.sessions.glob(".upload-*")), "the staging folder must be removed")
        check(d.request(GET, SESSIONS_PATH)[1]["sessions"][0]["id"] == SESSION_ID, "the id must be listed")
        status, body, _h = upload(d, fixture_files())
        check(status == 201 and body["status"] == "unchanged", f"second upload: {body}")

        def edit(files):
            files["meta.json"] = files["meta.json"].replace(b"Sample login", b"Changed title")
        status, body, _h = upload(d, fixture_files(edit))
        check(status == 409, f"different content must be 409, got {status} {body}")
        upload(d, fixture_files(edit), finish=False)
        status, body, _h = d.json_post(f"{SESSIONS_PATH}/{SESSION_ID}/finish", {"force": True})
        check(status == 201 and body["status"] == "replaced", f"force must replace: {body}")


def test_upload_without_checksums_or_with_a_different_id_is_422():
    with Daemon() as d:
        status, body, _h = upload(d, fixture_files(), with_sums=False)
        check(status == 422 and qa_session.SUMS_FILE in body["error"], f"checksums required: {status} {body}")
        check(not (d.sessions / SESSION_ID).exists(), "nothing stored")
        status, body, _h = upload(d, fixture_files(), session_id="other-id")
        check(status == 422 and "does not match" in body["error"], f"id mismatch: {status} {body}")
        check(not (d.sessions / SESSION_ID).exists(), "the mismatched session must not be stored")


def test_upload_with_an_unmasked_secret_is_refused():
    def leak(files):
        har = json.loads(files[HAR])
        har["log"]["entries"][1]["request"]["headers"].append({"name": AUTH, "value": "Bearer abc123def456"})
        files[HAR] = json.dumps(har).encode("utf-8")

    with Daemon() as d:
        status, body, _h = upload(d, fixture_files(leak))
        check(status == 422 and "mask-check" in body["error"], f"leak must be 422: {status} {body}")
        check("abc123def456" not in json.dumps(body), "the secret value must never be echoed")
        check(not (d.sessions / SESSION_ID).exists(), "a leaking session must not be stored")


def test_video_chunks_must_arrive_in_order_and_are_appended():
    with Daemon() as d:
        d.json_post(SESSIONS_PATH, {"id": SESSION_ID})
        chunk_path = f"{SESSIONS_PATH}/{SESSION_ID}/chunks/video"
        check(d.request(PUT, chunk_path + "?index=1", b"b")[0] == 409, "a gap must be 409")
        check(d.request(PUT, chunk_path + "?index=0", b"aaa")[0] == 200, "first chunk")
        check(d.request(PUT, chunk_path + "?index=0", b"aaa")[0] == 409, "a repeated index must be 409")
        status, body, _h = d.request(PUT, chunk_path + "?index=1", b"bb")
        check(status == 200 and body["received"] == 2, f"second chunk: {body}")
        for bad in ("?index=-1", "?index=x", "", "?index=1.5"):
            check(d.request(PUT, chunk_path + bad, b"z")[0] == 400, f"index {bad!r} must be 400")
        check((d.sessions / f".upload-{SESSION_ID}" / "video.webm").read_bytes() == b"aaabb", "chunks appended in order")


def test_open_uploads_are_exclusive_discardable_and_never_follow_symlinks():
    with Daemon() as d:
        check(d.json_post(SESSIONS_PATH, {"id": SESSION_ID})[0] == 201, "open")
        check(d.json_post(SESSIONS_PATH, {"id": SESSION_ID})[0] == 409, "a second open upload must be 409")
        check(d.request("DELETE", f"{SESSIONS_PATH}/{SESSION_ID}/upload")[0] == 200, "abort")
        check(not (d.sessions / f".upload-{SESSION_ID}").exists(), "abort removes the staging folder")
        check(d.request(PUT, f"{SESSIONS_PATH}/{SESSION_ID}/files/meta.json", b"x")[0] == 404, "no upload is open")
        outside = d.tmp / "outside"
        outside.mkdir()
        (d.sessions / ".upload-linked").symlink_to(outside, target_is_directory=True)
        status, _b, _h = d.request(PUT, f"{SESSIONS_PATH}/linked/files/meta.json", b"x")
        check(status == 404 and not any(outside.iterdir()), "a symlinked staging folder must never be written")
        check(d.json_post(SESSIONS_PATH, {"id": "linked"})[0] == 409, "an existing link blocks the id")


def test_stale_uploads_are_purged():
    with Daemon() as d:
        d.json_post(SESSIONS_PATH, {"id": "old-one"})
        stale = d.sessions / ".upload-old-one"
        os.utime(stale, (1, 1))
        check(d.json_post(SESSIONS_PATH, {"id": "new-one"})[0] == 201, "open")
        check(not stale.exists(), "an upload older than the TTL must be removed")
        check((d.sessions / ".upload-new-one").exists(), "a fresh upload must stay")


def test_shutdown_needs_the_token_and_stops_the_server():
    with Daemon() as d:
        check(d.request(POST, SHUTDOWN_PATH, token=None)[0] == 401, "shutdown needs the token")
        check(d.request(POST, SHUTDOWN_PATH)[0] == 202, "shutdown with the token")
        d.thread.join(timeout=5)
        check(not d.thread.is_alive(), "the server loop must end")


# ------------------------------------------------------------------ pairing and token files
def test_pairing_code_is_single_use_expiring_and_limited():
    with tempfile.TemporaryDirectory() as tmp:
        cfg = Path(tmp)
        clock = [1000.0]
        store = qa_daemon.PairingStore(cfg, clock=lambda: clock[0])
        code = qa_daemon.create_pairing_code(cfg, now=clock[0])
        text = (cfg / qa_daemon.PAIRING_FILE).read_text(encoding="utf-8")
        check(code.replace("-", "") not in text, "the code must not be stored in clear")
        check(oct((cfg / qa_daemon.PAIRING_FILE).stat().st_mode & 0o777) == "0o600", "pairing file mode")
        check(store.redeem(code.lower().replace("-", " ")), "case, dash and spaces must not matter")
        check(not store.redeem(code), "a code works once")
        code = qa_daemon.create_pairing_code(cfg, now=clock[0])
        clock[0] += qa_daemon.PAIR_TTL_SECONDS + 1
        check(not store.redeem(code), "an expired code must fail")
        check(not (cfg / qa_daemon.PAIRING_FILE).exists(), "an expired code is deleted")
        code = qa_daemon.create_pairing_code(cfg, now=clock[0])
        for _ in range(qa_daemon.PAIR_MAX_ATTEMPTS):
            check(not store.redeem("AAAA-AAAA"), "a wrong code must fail")
        check(not store.redeem(code), "the code is burnt after too many wrong attempts")


def test_pair_endpoint_needs_origin_and_returns_the_token_once():
    with Daemon() as d:
        code = qa_daemon.create_pairing_code(d.cfg)
        body = json.dumps({"code": code}).encode("utf-8")
        status, _b, _h = d.request(POST, "/v1/pair", body, token=None)
        check(status == 403, "pairing without an Origin must be 403")
        status, _b, _h = d.request(POST, "/v1/pair", body, token=None, origin=EVIL_ORIGIN)
        check(status == 403, "pairing from another origin must be 403")
        status, reply, _h = d.request(POST, "/v1/pair", body, token=None, origin=EXT_ORIGIN)
        check(status == 200 and reply == {"token": TOKEN}, f"pairing: {status} {reply}")
        check(d.request(POST, "/v1/pair", body, token=None, origin=EXT_ORIGIN)[0] == 403, "the code is single use")
        check(d.request(POST, "/v1/pair", b"{bad", token=None, origin=EXT_ORIGIN)[0] == 400, "bad JSON")


def test_token_file_is_private_and_rotation_applies_at_once():
    with tempfile.TemporaryDirectory() as tmp:
        cfg = Path(tmp) / "qa-squad"
        token = qa_daemon.ensure_token(cfg)
        check(len(token) == 64 and int(token, 16) >= 0, "256-bit hex token")
        path = cfg / qa_daemon.STATE_FILE
        check(oct(path.stat().st_mode & 0o777) == "0o600", "daemon.json must be mode 0600")
        check(oct(cfg.stat().st_mode & 0o777) == "0o700", "the config folder must be mode 0700")
        check(qa_daemon.ensure_token(cfg) == token, "the token must persist")
        store = qa_daemon.TokenStore(cfg)
        check(store.get() == token, "store reads the token")
        os.chmod(path, 0o644)
        check(qa_daemon.load_state(cfg)["token"] == token and oct(path.stat().st_mode & 0o777) == "0o600",
              "a loosened file is tightened when read")
        rotated = qa_daemon.ensure_token(cfg, rotate=True)
        check(rotated != token and store.get() == rotated, "rotation must apply without a restart")


def test_cli_status_and_token_never_leak_the_token_in_status():
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, QA_SQUAD_CONFIG_DIR=str(Path(tmp) / "cfg"), CLAUDE_PROJECT_DIR=tmp)

        def cli(*args):
            return subprocess.run([sys.executable, str(CLI), "daemon", *args], env=env, text=True, capture_output=True)

        token = cli("token").stdout.strip()
        check(len(token) == 64, "daemon token prints the token")
        status = cli("status")
        check(status.returncode == 1 and "stopped" in status.stdout, f"status when stopped: {status.stdout}")
        check(token not in status.stdout + status.stderr and token not in cli("status", "--json").stdout,
              "status must never print the token")
        check("0o600" in status.stdout, "status reports the file mode")
        check(cli("token", "--rotate").stdout.strip() != token, "rotate prints a new token")
        check(len(cli("token", "--pair").stdout.strip()) == 9, "pair prints an 8 character code")
        check("not running" in cli("stop").stdout, "stop when stopped")


def test_start_and_stop_through_the_cli():
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, QA_SQUAD_CONFIG_DIR=str(Path(tmp) / "cfg"), CLAUDE_PROJECT_DIR=tmp)

        def cli(*args):
            return subprocess.run([sys.executable, str(CLI), "daemon", *args], env=env, text=True, capture_output=True, timeout=60)

        started = cli("start", "--port", "0")
        try:
            check(started.returncode == 0 and "running" in started.stdout and "pairing code" in started.stdout,
                  f"start: {started.stdout} {started.stderr}")
            state = json.loads((Path(tmp) / "cfg" / qa_daemon.STATE_FILE).read_text(encoding="utf-8"))
            check(state["token"] not in started.stdout, "start must not print the token")
            check(qa_daemon.probe(state["port"]), "the daemon must answer")
            check(cli("start", "--port", "0").stdout.startswith("daemon already running"), "start is idempotent")
        finally:
            stopped = cli("stop")
        check("stopped" in stopped.stdout, f"stop: {stopped.stdout} {stopped.stderr}")
        check(not qa_daemon.probe(state["port"]), "the daemon must be gone")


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
    print(f"daemon tests: {len(TESTS) - len(failures)}/{len(TESTS)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
