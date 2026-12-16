#!/usr/bin/env python3
"""Tiny demo application for trying the session recorder. Python standard library only.

Run `python3 server.py` and open http://localhost:8765/. It has a login form (any e-mail and any
non-empty password work), a dashboard with a small CRUD list, and a "Load widgets" button whose
request always fails with HTTP 500 and a console error, so there is a defect to record.

The server listens on the loopback interface only and keeps its data in memory.
"""
from __future__ import annotations

import argparse
import json
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# Loopback only: the demo must never be reachable from another machine.
LOOPBACK = "127.0.0.1"
INDEX = Path(__file__).with_name("index.html")
TOKEN = secrets.token_hex(16)  # per run, so no credential is stored in the repository
ITEMS: dict = {}
STATE = {"next_id": 1}
JSON_TYPE = "application/json"


class Handler(BaseHTTPRequestHandler):
    server_version = "recorder-demo"

    def log_message(self, fmt, *args):  # keep the terminal quiet
        return

    def _send(self, status: int, body: bytes, content_type: str = JSON_TYPE, extra=None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, data) -> None:
        self._send(status, json.dumps(data).encode("utf-8"))

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        try:
            return json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            return {}

    def _authorized(self) -> bool:
        return self.headers.get("Authorization") == f"Bearer {TOKEN}"

    def do_GET(self):  # noqa: N802
        if not self.path.startswith("/api/"):
            self._send(200, INDEX.read_bytes(), "text/html; charset=utf-8")
        elif not self._authorized():
            self._json(401, {"error": "unauthorized"})
        elif self.path == "/api/items":
            self._json(200, list(ITEMS.values()))
        elif self.path == "/api/widgets":
            self._json(500, {"error": "widgets service is down"})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        data = self._body()
        if self.path == "/api/login":
            if data.get("email") and data.get("password"):
                self._send(200, json.dumps({"token": TOKEN}).encode("utf-8"), extra={"Set-Cookie": "demo_session=1; HttpOnly"})
            else:
                self._json(400, {"error": "email and password are required"})
        elif self.path == "/api/items" and self._authorized():
            item = {"id": STATE["next_id"], "name": str(data.get("name") or "").strip()}
            if not item["name"]:
                self._json(400, {"error": "name is required"})
                return
            ITEMS[item["id"]] = item
            STATE["next_id"] += 1
            self._json(201, item)
        else:
            self._json(404, {"error": "not found"})

    def do_DELETE(self):  # noqa: N802
        if not self._authorized():
            self._json(401, {"error": "unauthorized"})
            return
        item_id = self.path.rsplit("/", 1)[-1]
        if item_id.isdigit() and ITEMS.pop(int(item_id), None) is not None:
            self._json(200, {"deleted": int(item_id)})
        else:
            self._json(404, {"error": "not found"})


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    server = ThreadingHTTPServer((LOOPBACK, args.port), Handler)
    print(f"Recorder demo on http://localhost:{args.port}/ (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
