"""Local session daemon: receives recorded sessions from the browser extension over loopback HTTP.

Only the Python standard library is used (Python 3.9 compatible). The design is fixed by ADR 0002
and the threat model (T4 to T7, ADR 0008): the daemon binds 127.0.0.1 only, every request needs a
matching `Host`, a known `Origin` (when the header is present) and an HMAC-SHA256 signature made with
a 256-bit key that is never sent over the wire (timestamp window, single-use nonce, body digest),
and every reply is signed back so the extension can tell the daemon from a process squatting on the
port. Bodies have hard size limits and every path is confined to the sessions directory.
The only unsigned routes are the health probe and the one-time pairing exchange; the pairing code
is never sent either: both sides prove they know it and the key travels wrapped with it.

Signed requests carry `X-QA-Timestamp`, `X-QA-Nonce`, `X-QA-Content-SHA256` and `X-QA-Signature`
= HMAC(key, "qa-squad-request-v1", method, target, timestamp, nonce, body sha256), joined by LF.
Signed replies carry `X-QA-Response-Signature`
= HMAC(key, "qa-squad-response-v1", request nonce, status, reply body sha256), joined by LF.

Upload protocol (all JSON replies, `Cache-Control: no-store`):

    POST /v1/pair                              {"client_nonce", "proof"} -> {"server_nonce", "wrapped_key", "proof"}
    GET  /v1/health                            -> {"ok": true} (signed reply when the request is signed)
    GET  /v1/sessions                          -> {"sessions": [...]}
    POST /v1/sessions                          {"id": "<id>"} opens an upload
    PUT  /v1/sessions/<id>/files/<name>        raw body, one allowed session file
    PUT  /v1/sessions/<id>/chunks/video?index=N raw body, chunks appended in order to video.webm
    POST /v1/sessions/<id>/finish              validates, mask-checks and stores the session
    DELETE /v1/sessions/<id>/upload            discards an open upload
    POST /v1/shutdown                          stops the daemon
    POST /v1/ui-key                            {"expires": N} -> {"key", "expires"} (daemon key only; UI key for this run)

Local UI (spec 006, ADR 0010). `GET /ui` and its three static assets are public (they hold no data,
only the page); everything under `/v1/ui/` is signed exactly like the routes above, either with the
daemon key or with a UI key derived from it for one expiry time (`X-QA-UI-Expires`), which works on
`/v1/ui/` routes only. Pages call the API from their own origin; any other origin, or a request
the browser marks cross-site, is refused, and every write also needs the page's own origin:

    GET    /v1/ui/sessions                     -> {"sessions": [...]}
    GET    /v1/ui/sessions/<id>                -> steps with their console and request counts, manual case
    GET    /v1/ui/sessions/<id>/video          -> video.webm (signed reply, bytes)
    GET    /v1/ui/sessions/<id>/test?framework=playwright -> {"code", "filename", "notes"}
    POST   /v1/ui/sessions/<id>/edit           one edit operation of `qa_editor`
    PUT    /v1/ui/sessions/<id>/manual         stores manual_case.json
    DELETE /v1/ui/sessions/<id>/manual         removes it

Nothing here logs headers, bodies or keys.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import http.client
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import qa_codegen
import qa_editor
import qa_manual
import qa_session
import qa_ui

# The daemon never listens anywhere else: loopback is the whole security perimeter of the transport.
LOOPBACK_HOST = "127.0.0.1"
LOCAL_HOST_NAMES = (LOOPBACK_HOST, "localhost")
DEFAULT_PORT = 47615
EXTENSION_ID = "mohfnagkifebchacloljnlbkllcocpdn"
EXTENSION_ID_RE = re.compile(r"^[a-p]{32}$")

CONFIG_DIR_ENV = "QA_SQUAD_CONFIG_DIR"
STATE_FILE = "daemon.json"
PAIRING_FILE = "pairing.json"
LOG_FILE = "daemon.log"
JSON_TYPE = "application/json"
SERVICE_NAME = "qa-squad-daemon"
STATE_SESSIONS_KEY = "sessions_dir"
KEY_FIELD = "key"
LENGTH_HEADER = "Content-Length"
UNSIGNED_MESSAGE = "missing or invalid request signature"

KEY_BYTES = 32  # 256 bits
PAIR_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
PAIR_LENGTH = 12  # 60 bits: the code is never sent, but a proof derived from it is
PAIR_GROUP = 4
PAIR_TTL_SECONDS = 300
PAIR_MAX_ATTEMPTS = 5

MAX_JSON_BYTES = 64 * 1024
MAX_FILE_BYTES = 128 * 1024 * 1024
MAX_CHUNK_BYTES = 8 * 1024 * 1024
MAX_UPLOAD_BYTES = qa_session.DEFAULT_MAX_BYTES
UPLOAD_TTL_SECONDS = 3600
MAX_CONNECTIONS = 16
SOCKET_TIMEOUT = 30
READ_BLOCK = 1024 * 1024
STAGING_PREFIX = ".upload-"
CORS_MAX_AGE = "600"

# Request and reply signing (ADR 0008).
TIMESTAMP_HEADER = "X-QA-Timestamp"
NONCE_HEADER = "X-QA-Nonce"
DIGEST_HEADER = "X-QA-Content-SHA256"
SIGNATURE_HEADER = "X-QA-Signature"
RESPONSE_SIGNATURE_HEADER = "X-QA-Response-Signature"
SIGNING_HEADERS = (TIMESTAMP_HEADER, NONCE_HEADER, DIGEST_HEADER, SIGNATURE_HEADER)
REQUEST_LABEL = "qa-squad-request-v1"
RESPONSE_LABEL = "qa-squad-response-v1"
PAIR_CLIENT_LABEL = "qa-squad-pair-client-v1"
PAIR_SERVER_LABEL = "qa-squad-pair-server-v1"
PAIR_WRAP_LABEL = "qa-squad-pair-wrap-v1"
SIGNATURE_WINDOW_SECONDS = 120
SIGNATURE_AUTH_SCHEME = "QA-HMAC"
CHALLENGE = {"WWW-Authenticate": SIGNATURE_AUTH_SCHEME}
HEX_NONCE_RE = re.compile(r"^[0-9a-f]{32}$")
HEX_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
TIMESTAMP_RE = re.compile(r"^[0-9]{1,12}$")
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()

# Local UI (ADR 0010): a key derived from the daemon key for one expiry time, valid on UI routes only.
UI_EXPIRES_HEADER = "X-QA-UI-Expires"
UI_KEY_LABEL = "qa-squad-ui-key-v1"
UI_DEFAULT_TTL_SECONDS = 3600
UI_KEY_PATH = "/v1/ui-key"
UI_OPEN_DIR = "ui-open"
UI_OPEN_LINGER_SECONDS = 30
UI_OPEN_STALE_SECONDS = 300
OPEN_PAGE_CLEANER = (
    "import os, sys, time\n"
    "time.sleep(float(sys.argv[2]))\n"
    "if os.path.exists(sys.argv[1]):\n"
    "    os.unlink(sys.argv[1])\n"
)
UI_MAX_TTL_SECONDS = 8 * 3600
UI_ROUTE_PREFIX = "ui_"
UI_WRITE_METHODS = frozenset({"POST", "PUT", "DELETE"})
SEC_FETCH_SITE = "Sec-Fetch-Site"
SEC_FETCH_ALLOWED = (None, "same-origin", "none")
MAX_VIDEO_BYTES = 256 * 1024 * 1024
UI_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "img-src 'self' data: blob:; media-src blob:; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'none'"),
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
}


class HttpError(Exception):
    def __init__(self, status: int, message: str, headers: dict = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.headers = headers or {}


# ------------------------------------------------------------------------------ config files
def config_dir() -> Path:
    override = os.environ.get(CONFIG_DIR_ENV)
    return Path(override) if override else Path.home() / ".config" / "qa-squad"


def write_private_json(path: Path, data: dict) -> None:
    """Atomically write `data` to `path` with mode 0600 (the folder is created 0700)."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def read_private_json(path: Path):
    """Read a config file written by `write_private_json`; None when absent or unreadable."""
    try:
        if path.is_symlink() or not path.is_file():
            return None
        if os.name == "posix" and path.stat().st_mode & 0o077:
            os.chmod(path, 0o600)  # tighten a file somebody loosened
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def new_key() -> str:
    return secrets.token_hex(KEY_BYTES)


def load_state(cfg: Path = None):
    return read_private_json((cfg or config_dir()) / STATE_FILE)


def save_state(state: dict, cfg: Path = None) -> None:
    write_private_json((cfg or config_dir()) / STATE_FILE, state)


def ensure_key(cfg: Path = None, rotate: bool = False) -> str:
    """Return the persisted signing key (hex), creating (or replacing, with `rotate`) it as needed."""
    state = load_state(cfg) or {}
    if rotate or not state.get(KEY_FIELD):
        state[KEY_FIELD] = new_key()
        state["key_created_at"] = int(time.time())
        save_state(state, cfg)
    return state[KEY_FIELD]


def key_bytes(hex_key) -> bytes:
    """The raw signing key, or b"" when the stored value is not a well formed 256-bit key."""
    try:
        raw = bytes.fromhex(str(hex_key or ""))
    except ValueError:
        return b""
    return raw if len(raw) == KEY_BYTES else b""


class KeyStore:
    """Reads the current key from daemon.json, so `daemon key --rotate` applies at once."""

    def __init__(self, cfg: Path = None):
        self.cfg = cfg
        self._lock = threading.Lock()
        self._stamp = None
        self._key = ""

    def get(self) -> str:
        path = (self.cfg or config_dir()) / STATE_FILE
        try:
            info = path.stat()
        except OSError:
            return ""
        # mtime alone can be coarse (a rotation inside one clock tick keeps the same size and mtime), so the
        # inode and ctime are part of the stamp: every rotation replaces the file atomically (new inode).
        stamp = (info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size)
        with self._lock:
            if stamp != self._stamp:
                state = read_private_json(path) or {}
                self._key = str(state.get(KEY_FIELD) or "")
                self._stamp = stamp
            return self._key


# ------------------------------------------------------------------------------ signing
def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _mac(key: bytes, *parts) -> str:
    return hmac.new(key, "\n".join(str(p) for p in parts).encode("utf-8"), hashlib.sha256).hexdigest()


def request_signature(key: bytes, method: str, target: str, timestamp: str, nonce: str, digest: str) -> str:
    return _mac(key, REQUEST_LABEL, method, target, timestamp, nonce, digest)


def response_signature(key: bytes, nonce: str, status: int, digest: str) -> str:
    return _mac(key, RESPONSE_LABEL, nonce, status, digest)


def derive_ui_key(key: bytes, expires: int, salt: bytes) -> bytes:
    """The key the local UI signs with: tied to one expiry time and to the salt of one daemon run.

    The salt lives in the daemon's memory only, so a restarted daemon refuses every key it issued before
    and the key cannot be computed from the daemon key alone (ADR 0010).
    """
    return hmac.new(key, f"{UI_KEY_LABEL}\n{int(expires)}\n{salt.hex()}".encode("utf-8"), hashlib.sha256).digest()


def sign_headers(key: bytes, method: str, target: str, body: bytes = b"", now: float = None) -> dict:
    """Headers a client must send for a signed request (used by `qa-cli daemon stop` and the tests)."""
    timestamp = str(int(time.time() if now is None else now))
    nonce = secrets.token_hex(16)
    digest = sha256_hex(body)
    return {TIMESTAMP_HEADER: timestamp, NONCE_HEADER: nonce, DIGEST_HEADER: digest,
            SIGNATURE_HEADER: request_signature(key, method, target, timestamp, nonce, digest)}


class NonceCache:
    """Remembers the nonces of accepted requests for as long as their timestamp could still pass."""

    def __init__(self, ttl: int = 2 * SIGNATURE_WINDOW_SECONDS, clock=time.time):
        self.ttl = ttl
        self.clock = clock
        self._lock = threading.Lock()
        self._seen = {}

    def accept(self, nonce: str) -> bool:
        """True the first time `nonce` is seen inside the window, False for a replay."""
        now = self.clock()
        with self._lock:
            for old in [n for n, expires in self._seen.items() if expires <= now]:
                del self._seen[old]
            if nonce in self._seen:
                return False
            self._seen[nonce] = now + self.ttl
            return True


# ------------------------------------------------------------------------------ pairing
def normalize_code(code) -> str:
    return re.sub(r"[\s-]", "", str(code or "")).upper()


def new_pairing_code() -> str:
    return "".join(secrets.choice(PAIR_ALPHABET) for _ in range(PAIR_LENGTH))


def format_code(code: str) -> str:
    return "-".join(code[i:i + PAIR_GROUP] for i in range(0, len(code), PAIR_GROUP))


def pair_client_proof(code: str, client_nonce: str) -> str:
    """What the extension sends instead of the code: HMAC(code, label, client nonce), joined by LF."""
    return _mac(code.encode("utf-8"), PAIR_CLIENT_LABEL, client_nonce)


def pair_wrap_pad(code: str, client_nonce: str, server_nonce: str) -> bytes:
    return hmac.new(code.encode("utf-8"), "\n".join((PAIR_WRAP_LABEL, client_nonce, server_nonce)).encode("utf-8"),
                    hashlib.sha256).digest()


def pair_server_proof(code: str, client_nonce: str, server_nonce: str, wrapped_key: str) -> str:
    return _mac(code.encode("utf-8"), PAIR_SERVER_LABEL, client_nonce, server_nonce, wrapped_key)


def pairing_reply(code: str, client_nonce: str, key: bytes) -> dict:
    """The key, wrapped with a pad only the code holders can derive, and the daemon's proof of the code."""
    server_nonce = secrets.token_hex(16)
    pad = pair_wrap_pad(code, client_nonce, server_nonce)
    wrapped = bytes(k ^ p for k, p in zip(key, pad)).hex()
    return {"server_nonce": server_nonce, "wrapped_key": wrapped,
            "proof": pair_server_proof(code, client_nonce, server_nonce, wrapped)}


def create_pairing_code(cfg: Path = None, now: float = None) -> str:
    """Create a short single-use code (shown once). The file is private (0600) and short lived."""
    code = new_pairing_code()
    write_private_json((cfg or config_dir()) / PAIRING_FILE, {
        "code": code, "attempts": 0,
        "expires_at": (time.time() if now is None else now) + PAIR_TTL_SECONDS,
    })
    return format_code(code)


class PairingStore:
    """Redeems the code created by `daemon start` or `daemon key --pair`, without ever receiving it."""

    def __init__(self, cfg: Path = None, clock=time.time):
        self.cfg = cfg
        self.clock = clock
        self._lock = threading.Lock()

    def _path(self) -> Path:
        return (self.cfg or config_dir()) / PAIRING_FILE

    def redeem(self, client_nonce: str, proof: str):
        """Return the code when `proof` shows the client knows it (single use); None otherwise."""
        with self._lock:
            path = self._path()
            record = read_private_json(path)
            if record is None:
                return None
            if self.clock() > float(record.get("expires_at", 0)):
                path.unlink(missing_ok=True)
                return None
            code = str(record.get("code", ""))
            expected = pair_client_proof(code, client_nonce)
            if hmac.compare_digest(str(proof).encode("ascii", "replace"), expected.encode("ascii")):
                path.unlink(missing_ok=True)
                return code
            record["attempts"] = int(record.get("attempts", 0)) + 1
            if record["attempts"] >= PAIR_MAX_ATTEMPTS:
                path.unlink(missing_ok=True)
            else:
                write_private_json(path, record)
            return None


# ------------------------------------------------------------------------------ uploads
class Uploads:
    """Staging area for sessions being uploaded; one `.upload-<id>` folder per open upload."""

    def __init__(self, sessions_dir: Path, max_bytes: int = MAX_UPLOAD_BYTES,
                 ttl: int = UPLOAD_TTL_SECONDS):
        self.sessions_dir = Path(sessions_dir)
        self.max_bytes = max_bytes
        self.ttl = ttl
        self.lock = threading.Lock()
        self.chunks = {}
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        self.purge(0)

    def staging(self, session_id: str) -> Path:
        return self.sessions_dir / f"{STAGING_PREFIX}{session_id}"

    def purge(self, max_age: int) -> None:
        """Remove open uploads older than `max_age` seconds (0 removes every one of them)."""
        for path in self.sessions_dir.glob(f"{STAGING_PREFIX}*"):
            try:
                age = time.time() - path.stat().st_mtime
            except OSError:
                continue
            if path.is_dir() and not path.is_symlink() and age >= max_age:
                shutil.rmtree(path, ignore_errors=True)
                self.chunks.pop(path.name[len(STAGING_PREFIX):], None)

    def create(self, session_id: str) -> Path:
        with self.lock:
            self.purge(self.ttl)
            path = self.staging(session_id)
            if path.exists():
                raise HttpError(409, f"an upload for session '{session_id}' is already open")
            path.mkdir(mode=0o700)
            self.chunks[session_id] = {"next": 0}
            return path

    def open(self, session_id: str) -> Path:
        path = self.staging(session_id)
        if not path.is_dir() or path.is_symlink():
            raise HttpError(404, f"no open upload for session '{session_id}'")
        return path

    def used_bytes(self, path: Path) -> int:
        return sum(f.stat().st_size for f in path.rglob("*") if f.is_file() and not f.is_symlink())

    def check_budget(self, path: Path, incoming: int) -> None:
        if self.used_bytes(path) + incoming > self.max_bytes:
            raise HttpError(413, "the session is larger than the allowed size")

    def member_path(self, session_id: str, name: str) -> Path:
        staging = self.open(session_id)
        try:
            qa_session.safe_member_name(name)
        except qa_session.SessionError as exc:
            raise HttpError(400, str(exc)) from exc
        if name == qa_session.VIDEO_FILE or not qa_session.is_allowed_member(name):
            raise HttpError(400, f"file not allowed in a session upload: {name}")
        target = staging / name
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    def next_chunk(self, session_id: str, index: int) -> Path:
        staging = self.open(session_id)
        with self.lock:
            state = self.chunks.setdefault(session_id, {"next": 0})
            if index != state["next"]:
                raise HttpError(409, f"expected chunk {state['next']}, got {index}")
        return staging / qa_session.VIDEO_FILE

    def chunk_done(self, session_id: str) -> int:
        with self.lock:
            self.chunks[session_id]["next"] += 1
            return self.chunks[session_id]["next"]

    def discard(self, session_id: str) -> None:
        with self.lock:
            shutil.rmtree(self.staging(session_id), ignore_errors=True)
            self.chunks.pop(session_id, None)


# ------------------------------------------------------------------------------ routing
ROUTES = (
    ("GET", ("v1", "health"), "health"),
    ("POST", ("v1", "pair"), "pair"),
    ("GET", ("v1", "sessions"), "list_sessions"),
    ("POST", ("v1", "sessions"), "create_upload"),
    ("PUT", ("v1", "sessions", "{id}", "files", "*"), "put_file"),
    ("PUT", ("v1", "sessions", "{id}", "chunks", "video"), "put_chunk"),
    ("POST", ("v1", "sessions", "{id}", "finish"), "finish"),
    ("DELETE", ("v1", "sessions", "{id}", "upload"), "abort"),
    ("POST", ("v1", "shutdown"), "shutdown"),
    ("POST", ("v1", "ui-key"), "issue_ui_key"),
    ("GET", ("ui",), "ui_page"),
    ("GET", ("ui", "*"), "ui_asset"),
    ("GET", ("v1", "ui", "sessions"), "ui_sessions"),
    ("GET", ("v1", "ui", "sessions", "{id}"), "ui_session"),
    ("GET", ("v1", "ui", "sessions", "{id}", "video"), "ui_video"),
    ("GET", ("v1", "ui", "sessions", "{id}", "test"), "ui_test"),
    ("POST", ("v1", "ui", "sessions", "{id}", "edit"), "ui_edit"),
    ("PUT", ("v1", "ui", "sessions", "{id}", "manual"), "ui_manual_put"),
    ("DELETE", ("v1", "ui", "sessions", "{id}", "manual"), "ui_manual_delete"),
)
# The page and its assets hold no data (the data routes under /v1/ui are signed).
PUBLIC_ROUTES = frozenset({"health", "pair", "ui_page", "ui_asset"})


def match_pattern(pattern: tuple, segments: list):
    """Match path segments against a pattern; returns the captured params or None."""
    params = {}
    for position, part in enumerate(pattern):
        if part == "*":
            rest = segments[position:]
            if not rest:
                return None
            params["rest"] = "/".join(rest)
            return params
        if position >= len(segments):
            return None
        if part == "{id}":
            params["id"] = segments[position]
        elif part != segments[position]:
            return None
    return params if len(segments) == len(pattern) else None


def match_route(method: str, segments: list):
    """Return (route name, params); raises 404 or 405 for unknown paths or methods."""
    path_known = False
    for route_method, pattern, name in ROUTES:
        params = match_pattern(pattern, segments)
        if params is None:
            continue
        path_known = True
        if route_method == method:
            return name, params
    raise HttpError(405 if path_known else 404, "method not allowed" if path_known else "not found")


def split_path(raw_path: str) -> list:
    """Decode a request path into segments, refusing traversal and separator tricks (400)."""
    path = urlsplit(raw_path).path
    if not path.startswith("/"):
        raise HttpError(400, "bad request path")
    segments = []
    for raw in path.split("/")[1:]:
        part = unquote(raw)
        if part in (".", "..") or "/" in part or "\\" in part or "\x00" in part:
            raise HttpError(400, "bad request path")
        segments.append(part)
    return segments


# ------------------------------------------------------------------------------ context
class DaemonContext:
    def __init__(self, sessions_dir: Path, key_provider, allowed_origins, pairing=None,
                 max_upload_bytes: int = MAX_UPLOAD_BYTES, logger=None, nonces=None):
        self.sessions_dir = Path(sessions_dir)
        self.key_provider = key_provider
        self.nonces = nonces or NonceCache()
        self.allowed_origins = frozenset(allowed_origins)
        self.pairing = pairing or PairingStore()
        self.uploads = Uploads(self.sessions_dir, max_upload_bytes)
        self.max_upload_bytes = max_upload_bytes
        self.session_lock = threading.Lock()  # one writer at a time: uploads, edits and manual cases
        self.ui_salt = secrets.token_bytes(KEY_BYTES)  # per run, memory only: a restart revokes every UI key
        self.logger = logger or (lambda _line: None)
        self.port = 0
        self.stop = lambda: None


def origin_for(extension_id: str) -> str:
    return f"chrome-extension://{extension_id}"


# ------------------------------------------------------------------------------ handler
class Handler(BaseHTTPRequestHandler):
    server_version = SERVICE_NAME
    sys_version = ""
    timeout = SOCKET_TIMEOUT

    @property
    def ctx(self) -> DaemonContext:
        return self.server.ctx

    def log_message(self, fmt, *args):  # noqa: D401 - never log headers, bodies or query strings
        self.ctx.logger(f"{self.command or '-'} {urlsplit(getattr(self, 'path', '')).path[:120]} "
                        f"{self.__dict__.get('_status', '-')}")

    do_GET = do_POST = do_PUT = do_DELETE = do_OPTIONS = do_PATCH = do_HEAD = lambda self: self._serve()

    # -- request pipeline
    def _serve(self):
        self._origin = None
        self._own_origin = False  # the Origin is this daemon's own address (the local UI page)
        self._ui_auth = False  # the request was signed with a UI key, not the daemon key
        self._signing = None  # (key, request nonce, declared body digest) once a request is verified
        try:
            self._check_host()
            self._origin = self._check_origin()
            if self.command == "OPTIONS":
                self._preflight()
                return
            try:
                name, params = match_route(self.command, split_path(self.path))
            except HttpError:
                self._authorize()  # unknown routes answer 401 first: probing learns nothing
                raise
            self._guard_origin(name)
            if name not in PUBLIC_ROUTES or (name == "health" and self._carries_signature()):
                self._authorize()
                self._guard_scope(name)
            getattr(self, "route_" + name)(params)
        except HttpError as err:
            self._reply(err.status, {"error": err.message}, err.headers)
        except Exception as exc:  # noqa: BLE001 - one broken request must not stop the daemon
            self.ctx.logger(f"internal error: {type(exc).__name__}")
            self._reply(500, {"error": "internal error"})

    def _check_host(self):
        host = (self.headers.get("Host") or "").lower()
        allowed = {f"{name}:{self.ctx.port}" for name in LOCAL_HOST_NAMES}
        if host not in allowed:
            raise HttpError(403, "host not allowed")

    def _check_origin(self):
        values = self.headers.get_all("Origin") or []
        if len(values) > 1:
            raise HttpError(400, "bad request")
        if not values:
            return None
        if values[0] in self.ctx.allowed_origins:
            return values[0]
        if values[0] in self._own_origins():
            self._own_origin = True
            return values[0]
        raise HttpError(403, "origin not allowed")

    def _own_origins(self) -> set:
        return {f"http://{name}:{self.ctx.port}" for name in LOCAL_HOST_NAMES}

    def _guard_origin(self, name: str) -> None:
        """The UI and the extension never share a route: each only accepts its own kind of caller."""
        if not name.startswith(UI_ROUTE_PREFIX):
            if self._own_origin:
                self._origin = None  # no CORS headers for a caller this route does not serve
                raise HttpError(403, "origin not allowed")
            return
        site = (self.headers.get(SEC_FETCH_SITE) or "").lower() or None
        if site not in SEC_FETCH_ALLOWED:
            raise HttpError(403, "cross-site requests are refused")
        if (self._origin and not self._own_origin) or (self.command in UI_WRITE_METHODS and not self._own_origin):
            self._origin = None
            raise HttpError(403, "the UI only accepts requests from its own page")

    def _guard_scope(self, name: str) -> None:
        if self._ui_auth and not name.startswith(UI_ROUTE_PREFIX):
            raise HttpError(403, "a UI session cannot use this route")

    def _carries_signature(self) -> bool:
        return any(self.headers.get(name) is not None for name in SIGNING_HEADERS)

    def _signed_values(self):
        """The four signing headers, each exactly once and well formed; 401 otherwise."""
        values = []
        for name, pattern in ((TIMESTAMP_HEADER, TIMESTAMP_RE), (NONCE_HEADER, HEX_NONCE_RE),
                              (DIGEST_HEADER, HEX_DIGEST_RE), (SIGNATURE_HEADER, HEX_DIGEST_RE)):
            found = self.headers.get_all(name) or []
            if len(found) != 1 or not pattern.match(found[0]):
                raise HttpError(401, UNSIGNED_MESSAGE, CHALLENGE)
            values.append(found[0])
        return values

    def _request_key(self) -> tuple:
        """(key to verify with, whether it is a UI key): the daemon key, or one derived for the expiry header."""
        key = key_bytes(self.ctx.key_provider())
        found = self.headers.get_all(UI_EXPIRES_HEADER)
        if found is None or not key:
            return key, False
        if len(found) != 1 or not TIMESTAMP_RE.match(found[0]):
            raise HttpError(401, UNSIGNED_MESSAGE, CHALLENGE)
        expires, now = int(found[0]), time.time()
        if expires < now or expires - now > UI_MAX_TTL_SECONDS:
            raise HttpError(401, "the UI session expired; run 'qa-cli ui' again", CHALLENGE)
        return derive_ui_key(key, expires, self.ctx.ui_salt), True

    def _authorize(self):
        """Verify the HMAC signature, then the time window and the nonce; remember them for the reply."""
        timestamp, nonce, digest, given = self._signed_values()
        key, ui_key = self._request_key()
        expected = request_signature(key, self.command, self.path, timestamp, nonce, digest) if key else ""
        if not key or not hmac.compare_digest(given.encode("ascii"), expected.encode("ascii")):
            raise HttpError(401, UNSIGNED_MESSAGE, CHALLENGE)
        if abs(time.time() - int(timestamp)) > SIGNATURE_WINDOW_SECONDS:
            raise HttpError(401, "request timestamp is outside the allowed window; check the clock", CHALLENGE)
        if not self.ctx.nonces.accept(nonce):
            raise HttpError(401, "request nonce was already used", CHALLENGE)
        self._signing = (key, nonce, digest)
        self._ui_auth = ui_key
        if self.headers.get(LENGTH_HEADER) in (None, "0") and not self.headers.get("Transfer-Encoding"):
            self._check_digest(EMPTY_SHA256)

    def _check_digest(self, actual: str) -> None:
        """The body that arrived must be the one that was signed (compared in constant time)."""
        if self._signing is None:
            return
        if not hmac.compare_digest(actual.encode("ascii"), self._signing[2].encode("ascii")):
            raise HttpError(401, "body does not match the signed digest", CHALLENGE)

    def _preflight(self):
        if self._origin is None or self._own_origin:
            raise HttpError(403, "origin required")
        headers = {
            "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, OPTIONS",
            "Access-Control-Allow-Headers": ", ".join(SIGNING_HEADERS + ("Content-Type",)),
            "Access-Control-Max-Age": CORS_MAX_AGE,
        }
        if self.headers.get("Access-Control-Request-Private-Network") == "true":
            headers["Access-Control-Allow-Private-Network"] = "true"
        self._reply(204, None, headers)

    # -- replies and bodies
    def _reply(self, status: int, payload, extra: dict = None):
        body = b"" if payload is None else json.dumps(payload).encode("utf-8")
        self._send(status, body, JSON_TYPE, extra)

    def _send(self, status: int, body: bytes, content_type: str, extra: dict = None):
        self._start(status, len(body), content_type, sha256_hex(body), extra)
        if body and self.command != "HEAD":
            self.wfile.write(body)
        self.close_connection = True

    def _start(self, status: int, length: int, content_type: str, digest: str, extra: dict = None):
        """Send the status line and headers; `digest` is the SHA-256 of the body that follows (it is signed)."""
        self._status = status
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header(LENGTH_HEADER, str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        if self._signing is not None:
            key, nonce, _digest = self._signing
            self.send_header(RESPONSE_SIGNATURE_HEADER, response_signature(key, nonce, status, digest))
        if self._origin:
            self.send_header("Access-Control-Allow-Origin", self._origin)
            self.send_header("Access-Control-Expose-Headers", RESPONSE_SIGNATURE_HEADER)
            self.send_header("Vary", "Origin")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()

    def _content_length(self, limit: int) -> int:
        if self.headers.get("Transfer-Encoding"):
            raise HttpError(400, "Transfer-Encoding is not supported; send Content-Length")
        raw = self.headers.get(LENGTH_HEADER)
        if raw is None:
            raise HttpError(411, "Content-Length is required")
        if not (raw.isascii() and raw.isdigit()):
            raise HttpError(400, "invalid Content-Length")
        length = int(raw)
        if length > limit:
            raise HttpError(413, f"body is larger than the {limit} byte limit")
        return length

    def _stream_to(self, handle, length: int) -> str:
        """Copy the body to `handle`; returns its SHA-256 so the caller can check the signed digest."""
        remaining = length
        hasher = hashlib.sha256()
        while remaining > 0:
            block = self.rfile.read(min(remaining, READ_BLOCK))
            if not block:
                raise HttpError(400, "body shorter than Content-Length")
            handle.write(block)
            hasher.update(block)
            remaining -= len(block)
        return hasher.hexdigest()

    def _receive(self, target: Path, length: int, mode: str) -> None:
        """Stream the body into `target`; a failed transfer leaves the file as it was."""
        before = target.stat().st_size if target.exists() else None
        try:
            with target.open(mode) as handle:
                self._check_digest(self._stream_to(handle, length))
        except (HttpError, OSError):
            if before is None:
                target.unlink(missing_ok=True)
            else:
                with target.open("r+b") as handle:
                    handle.truncate(before)
            raise

    def _json_body(self, limit: int = MAX_JSON_BYTES) -> dict:
        if self.headers.get(LENGTH_HEADER) is None and not self.headers.get("Transfer-Encoding"):
            return {}
        length = self._content_length(limit)
        raw = self.rfile.read(length) if length else b""
        if len(raw) != length:
            raise HttpError(400, "body shorter than Content-Length")
        self._check_digest(sha256_hex(raw))
        if not raw:
            return {}
        try:
            value = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise HttpError(400, "body is not valid JSON") from exc
        if not isinstance(value, dict):
            raise HttpError(400, "body must be a JSON object")
        return value

    def _session_id(self, params: dict) -> str:
        session_id = params.get("id", "")
        if not qa_session.ID_RE.match(session_id):
            raise HttpError(400, "invalid session id")
        return session_id

    # -- routes
    def route_health(self, _params):
        self._reply(200, {"ok": True, "service": SERVICE_NAME, "api": 1})

    def route_pair(self, _params):
        if self._origin is None:
            raise HttpError(403, "pairing is only accepted from the extension")
        body = self._json_body(MAX_JSON_BYTES)
        nonce, proof = body.get("client_nonce"), body.get("proof")
        if not (isinstance(nonce, str) and HEX_NONCE_RE.match(nonce) and isinstance(proof, str)):
            raise HttpError(400, "client_nonce (32 hex characters) and proof are required")
        key = key_bytes(self.ctx.key_provider())
        code = self.ctx.pairing.redeem(nonce, proof) if key else None
        if code is None:
            raise HttpError(403, "invalid, expired or already used pairing code")
        self._reply(200, pairing_reply(code, nonce, key))

    def route_list_sessions(self, _params):
        self._reply(200, {"sessions": qa_session.list_sessions(self.ctx.sessions_dir)})

    def route_create_upload(self, _params):
        session_id = str(self._json_body().get("id", ""))
        if not qa_session.ID_RE.match(session_id):
            raise HttpError(400, "invalid session id")
        self.ctx.uploads.create(session_id)
        self._reply(201, {"id": session_id, "status": "open"})

    def route_put_file(self, params):
        uploads = self.ctx.uploads
        session_id = self._session_id(params)
        target = uploads.member_path(session_id, params["rest"])
        length = self._content_length(MAX_FILE_BYTES)
        uploads.check_budget(uploads.staging(session_id), length)
        self._receive(target, length, "wb")
        self._reply(200, {"file": params["rest"], "bytes": length})

    def route_put_chunk(self, params):
        session_id = self._session_id(params)
        query = parse_qs(urlsplit(self.path).query)
        raw_index = (query.get("index") or [""])[0]
        if not (raw_index.isascii() and raw_index.isdigit()):
            raise HttpError(400, "index must be a non-negative integer")
        uploads = self.ctx.uploads
        target = uploads.next_chunk(session_id, int(raw_index))
        length = self._content_length(MAX_CHUNK_BYTES)
        uploads.check_budget(target.parent, length)
        self._receive(target, length, "ab")
        self._reply(200, {"chunk": int(raw_index), "received": uploads.chunk_done(session_id)})

    def route_finish(self, params):
        session_id = self._session_id(params)
        body = self._json_body()
        staging = self.ctx.uploads.open(session_id)
        try:
            with self.ctx.session_lock:
                self._store(session_id, staging, force=body.get("force") is True)
        finally:
            self.ctx.uploads.discard(session_id)

    def _store(self, session_id: str, staging: Path, force: bool) -> None:
        if not (staging / qa_session.SUMS_FILE).exists():
            raise HttpError(422, f"{qa_session.SUMS_FILE} is required in an uploaded session")
        try:
            result = qa_session.import_session(
                staging, self.ctx.sessions_dir, force=force,
                max_bytes=self.ctx.max_upload_bytes, reject_unmasked=True)
        except qa_session.SessionConflict as exc:
            raise HttpError(409, str(exc)) from exc
        except qa_session.SessionError as exc:
            raise HttpError(422, str(exc)) from exc
        if result["id"] != session_id:
            shutil.rmtree(self.ctx.sessions_dir / result["id"], ignore_errors=True)
            raise HttpError(422, "meta.json id does not match the upload id")
        self._reply(201, {"id": result["id"], "status": result["status"]})

    def route_abort(self, params):
        self.ctx.uploads.discard(self._session_id(params))
        self._reply(200, {"status": "discarded"})

    def route_issue_ui_key(self, _params):
        """Hand a signed caller (the daemon key, never a UI key) the key for one expiry of this run."""
        body = self._json_body(MAX_JSON_BYTES)
        expires, now = body.get("expires"), time.time()
        if isinstance(expires, bool) or not isinstance(expires, int) or not now < expires <= now + UI_MAX_TTL_SECONDS:
            raise HttpError(400, "expires must be a time within the next 8 hours")
        key = key_bytes(self.ctx.key_provider())
        self._reply(200, {"key": derive_ui_key(key, expires, self.ctx.ui_salt).hex(), "expires": expires})

    def route_shutdown(self, _params):
        self._reply(202, {"status": "stopping"})
        threading.Thread(target=self.ctx.stop, daemon=True).start()


    # -- local UI routes (spec 006)
    def _serve_asset(self, name: str) -> None:
        found = qa_ui.asset(name)
        if found is None:
            raise HttpError(404, "not found")
        self._send(200, found[0], found[1], UI_HEADERS)

    def route_ui_page(self, _params):
        self._serve_asset("")

    def route_ui_asset(self, params):
        self._serve_asset(params["rest"])

    def _ui_root(self, params: dict) -> Path:
        session_id = params.get("id", "")
        if not qa_session.ID_RE.fullmatch(session_id):
            raise HttpError(400, "invalid session id")
        root = self.ctx.sessions_dir / session_id
        if root.is_symlink() or not root.is_dir():
            raise HttpError(404, "session not found")
        return root

    @staticmethod
    def _ui_call(action):
        """Run a session operation; a refused edit is a 400, a session that does not validate a 422."""
        try:
            return action()
        except (qa_editor.EditError, qa_manual.ManualCaseError) as exc:
            raise HttpError(400, str(exc)) from exc
        except qa_session.SessionError as exc:
            raise HttpError(422, str(exc)) from exc

    def route_ui_sessions(self, _params):
        self._reply(200, {"sessions": qa_ui.list_rows(self.ctx.sessions_dir)})

    def route_ui_session(self, params):
        root = self._ui_root(params)
        self._reply(200, self._ui_call(lambda: qa_ui.session_detail(root)))

    def route_ui_video(self, params):
        root = self._ui_root(params)
        video = root / qa_session.VIDEO_FILE
        if not qa_session.is_contained_file(root, video):
            raise HttpError(404, "this session has no video")
        size = video.stat().st_size
        if size > MAX_VIDEO_BYTES:
            raise HttpError(413, "the video is too large for the editor")
        digest = hashlib.sha256()
        with video.open("rb") as handle:
            for block in iter(lambda: handle.read(READ_BLOCK), b""):
                digest.update(block)
        self._start(200, size, "video/webm", digest.hexdigest())
        if self.command != "HEAD":
            self._send_file(video, size)
        self.close_connection = True

    def _send_file(self, path: Path, size: int) -> None:
        sent = 0
        with path.open("rb") as handle:
            while sent < size:
                block = handle.read(min(READ_BLOCK, size - sent))
                if not block:
                    break
                self.wfile.write(block)
                sent += len(block)

    def route_ui_test(self, params):
        root = self._ui_root(params)
        framework = (parse_qs(urlsplit(self.path).query).get("framework") or [qa_codegen.PLAYWRIGHT])[0]
        if framework not in qa_codegen.FRAMEWORKS:
            raise HttpError(400, "unknown framework")
        self._reply(200, self._ui_call(lambda: qa_ui.generated_test(root, framework)))

    def route_ui_edit(self, params):
        root = self._ui_root(params)
        body = self._json_body()
        with self.ctx.session_lock:
            self._ui_call(lambda: qa_editor.edit(root, body))
            detail = self._ui_call(lambda: qa_ui.session_detail(root))
        self._reply(200, detail)

    def route_ui_manual_put(self, params):
        root = self._ui_root(params)
        body = self._json_body(qa_manual.MAX_BYTES)
        with self.ctx.session_lock:
            self._ui_call(lambda: qa_editor.save_manual_case(root, body))
            detail = self._ui_call(lambda: qa_ui.session_detail(root))
        self._reply(200, detail)

    def route_ui_manual_delete(self, params):
        root = self._ui_root(params)
        with self.ctx.session_lock:
            self._ui_call(lambda: qa_editor.delete_manual_case(root))
            detail = self._ui_call(lambda: qa_ui.session_detail(root))
        self._reply(200, detail)


# ------------------------------------------------------------------------------ server
class DaemonServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"  # on Windows SO_REUSEADDR would allow port hijacking

    def __init__(self, ctx: DaemonContext, host: str = LOOPBACK_HOST, port: int = DEFAULT_PORT):
        if host not in LOCAL_HOST_NAMES:
            raise ValueError(f"the daemon only binds {LOOPBACK_HOST}; refusing {host!r}")
        self.ctx = ctx
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__((LOOPBACK_HOST, port), Handler)
        ctx.port = self.server_address[1]
        ctx.stop = self.shutdown

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


def make_server(sessions_dir: Path, port: int = DEFAULT_PORT, host: str = LOOPBACK_HOST,
                extension_id: str = EXTENSION_ID, cfg: Path = None, logger=None) -> DaemonServer:
    """Build the production server: the signing key and pairing codes live in the config directory."""
    if not EXTENSION_ID_RE.match(extension_id):
        raise ValueError("invalid extension id")
    ensure_key(cfg)
    try:
        for session_id in qa_editor.recover_all(sessions_dir):
            (logger or (lambda _line: None))(f"recovered session {session_id} after an interrupted edit")
    except (OSError, qa_session.SessionError) as exc:
        (logger or (lambda _line: None))(f"session recovery failed: {exc}")
    ctx = DaemonContext(
        sessions_dir, KeyStore(cfg).get, {origin_for(extension_id)},
        pairing=PairingStore(cfg), logger=logger)
    return DaemonServer(ctx, host=host, port=port)


# ------------------------------------------------------------------------------ CLI helpers
def _open_log(cfg: Path):
    path = cfg / LOG_FILE
    cfg.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    return os.fdopen(fd, "a", encoding="utf-8")


def run_foreground(sessions_dir: Path, port: int, extension_id: str, cfg: Path = None) -> int:
    cfg = cfg or config_dir()
    log = _open_log(cfg)

    def logger(line: str) -> None:
        log.write(time.strftime("%Y-%m-%dT%H:%M:%S ") + line + "\n")
        log.flush()

    server = make_server(sessions_dir, port, LOOPBACK_HOST, extension_id, cfg, logger)
    state = load_state(cfg) or {}
    state.update({"port": server.ctx.port, "pid": os.getpid(), STATE_SESSIONS_KEY: str(sessions_dir),
                  "started_at": int(time.time())})
    save_state(state, cfg)
    logger(f"listening on {LOOPBACK_HOST}:{server.ctx.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger("interrupted")
    finally:
        server.server_close()
        state = load_state(cfg) or {}
        state["pid"] = None
        save_state(state, cfg)
    return 0


def probe(port: int, timeout: float = 2.0) -> bool:
    """True when a qa-squad daemon answers the health route on loopback."""
    try:
        conn = http.client.HTTPConnection(LOOPBACK_HOST, port, timeout=timeout)
        conn.request("GET", "/v1/health")
        reply = conn.getresponse()
        data = json.loads(reply.read(4096).decode("utf-8"))
        conn.close()
    except (OSError, ValueError, http.client.HTTPException):
        return False
    return reply.status == 200 and data.get("service") == SERVICE_NAME


def daemon_running(cfg: Path = None) -> bool:
    state = load_state(cfg) or {}
    return bool(state.get("pid")) and bool(state.get("port")) and probe(int(state["port"]))


def start_background(cli: Path, sessions_dir: Path, port: int, extension_id: str,
                     cfg: Path = None, wait: float = 8.0) -> bool:
    """Spawn `qa-cli daemon start --foreground` detached and wait until it answers."""
    cfg = cfg or config_dir()
    cfg.mkdir(parents=True, exist_ok=True, mode=0o700)
    command = [sys.executable, str(cli), "daemon", "start", "--foreground", "--port", str(port),
               "--sessions-dir", str(sessions_dir), "--extension-id", extension_id]
    flags = {"start_new_session": True} if os.name == "posix" else {
        "creationflags": getattr(subprocess, "DETACHED_PROCESS", 0)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    ensure_key(cfg)
    subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,  # noqa: S603
                     stderr=subprocess.DEVNULL, env=dict(os.environ, **{CONFIG_DIR_ENV: str(cfg)}),
                     **flags)
    deadline = time.time() + wait
    while time.time() < deadline:
        if daemon_running(cfg):
            return True
        time.sleep(0.1)
    return False


def verify_daemon(cfg: Path = None, timeout: float = 3.0) -> bool:
    """True when the process on the daemon port signs its replies with the daemon key (not a squatter)."""
    state = load_state(cfg) or {}
    key = key_bytes(state.get(KEY_FIELD))
    if not (state.get("port") and key):
        return False
    headers = sign_headers(key, "GET", "/v1/health")
    try:
        conn = http.client.HTTPConnection(LOOPBACK_HOST, int(state["port"]), timeout=timeout)
        conn.request("GET", "/v1/health", headers=headers)
        reply = conn.getresponse()
        body = reply.read(4096)
        signature = reply.getheader(RESPONSE_SIGNATURE_HEADER) or ""
        conn.close()
    except (OSError, ValueError, http.client.HTTPException):
        return False
    expected = response_signature(key, headers[NONCE_HEADER], reply.status, sha256_hex(body))
    return reply.status == 200 and hmac.compare_digest(signature.encode("ascii", "replace"), expected.encode("ascii"))


def _signed_exchange(state: dict, method: str, target: str, payload: dict, timeout: float = 5.0) -> dict:
    """One signed request with the daemon key; the reply must be signed back, else the peer is not the daemon."""
    key, body = key_bytes(state.get(KEY_FIELD)), json.dumps(payload).encode("utf-8")
    headers = {**sign_headers(key, method, target, body), LENGTH_HEADER: str(len(body))}
    try:
        conn = http.client.HTTPConnection(LOOPBACK_HOST, int(state["port"]), timeout=timeout)
        conn.request(method, target, body=body, headers=headers)
        reply = conn.getresponse()
        raw = reply.read(MAX_JSON_BYTES)
        signature = reply.getheader(RESPONSE_SIGNATURE_HEADER) or ""
        conn.close()
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise ValueError(f"the daemon did not answer: {exc}") from exc
    expected = response_signature(key, headers[NONCE_HEADER], reply.status, sha256_hex(raw))
    if not hmac.compare_digest(signature.encode("ascii", "replace"), expected.encode("ascii")):
        raise ValueError("the process on the daemon port did not prove it holds the daemon key")
    if reply.status != 200:
        raise ValueError(f"the daemon refused the request ({reply.status})")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError("the daemon sent an unreadable reply") from exc
    if not isinstance(value, dict):
        raise ValueError("the daemon sent an unreadable reply")
    return value


def ui_url(cfg: Path = None, ttl: int = UI_DEFAULT_TTL_SECONDS, now: float = None) -> str:
    """The address of the local UI. The fragment (never sent to a server) carries a key that expires.

    The key is asked of the running daemon with a signed request, and the reply has to be signed back:
    a process squatting on the port can neither answer nor learn a key (ADR 0010). Raises ValueError.
    """
    state = load_state(cfg) or {}
    if not (state.get("port") and key_bytes(state.get(KEY_FIELD))):
        raise ValueError("the daemon has no key or port yet; run 'qa-cli daemon start'")
    ttl = max(60, min(int(ttl), UI_MAX_TTL_SECONDS))
    expires = int((time.time() if now is None else now) + ttl)
    issued = _signed_exchange(state, "POST", UI_KEY_PATH, {"expires": expires})
    key = issued.get("key")
    if issued.get("expires") != expires or not (isinstance(key, str) and HEX_DIGEST_RE.match(key)):
        raise ValueError("the daemon sent an unusable key")
    return f"http://{LOOPBACK_HOST}:{int(state['port'])}/ui#k={key}&e={expires}"


def sweep_open_pages(folder: Path, max_age: float = UI_OPEN_STALE_SECONDS, now: float = None) -> None:
    """Remove redirect pages a previous run left behind (a killed command, a suspended machine)."""
    now = time.time() if now is None else now
    for page in folder.glob("*.html"):
        if page.is_file() and not page.is_symlink() and now - page.stat().st_mtime > max_age:
            page.unlink(missing_ok=True)


def write_open_page(url: str, cfg: Path = None) -> Path:
    """A private (0600, in a 0700 folder) HTML page that only redirects to `url`.

    The browser is started with the path of this page, so the key in `url` never appears in the
    command line (visible to every local user through `ps`).
    """
    folder = (cfg or config_dir()) / UI_OPEN_DIR
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name == "posix":
        os.chmod(folder, 0o700)
    sweep_open_pages(folder)
    page = folder / f"open-{secrets.token_hex(8)}.html"
    target = html.escape(url, quote=True)
    text = ('<!doctype html><meta charset="utf-8"><title>QA Squad</title>'
            f'<meta http-equiv="refresh" content="0;url={target}"><a href="{target}">Continue to the editor</a>\n')
    fd = os.open(page, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    return page


def open_ui(url: str, opener, cfg: Path = None, linger: float = UI_OPEN_LINGER_SECONDS) -> bool:
    """Open `url` through a throwaway redirect page; the page deletes itself after `linger` seconds.

    `opener` is `webbrowser.open`-like. Only the page path reaches the opener, and so the command line.
    """
    page = write_open_page(url, cfg)
    try:
        subprocess.Popen([sys.executable, "-I", "-c", OPEN_PAGE_CLEANER, str(page), str(linger)],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
        return bool(opener(page.as_uri()))
    except Exception:
        page.unlink(missing_ok=True)
        raise


def request_stop(cfg: Path = None, wait: float = 5.0) -> bool:
    """Ask the running daemon to stop (signed request); True once it no longer answers."""
    state = load_state(cfg) or {}
    port = state.get("port")
    key = key_bytes(state.get(KEY_FIELD))
    if not (port and key and probe(int(port))):
        return False
    target = "/v1/shutdown"
    conn = http.client.HTTPConnection(LOOPBACK_HOST, int(port), timeout=5)
    conn.request("POST", target, body=b"",
                 headers={**sign_headers(key, "POST", target), LENGTH_HEADER: "0"})
    conn.getresponse().read()
    conn.close()
    deadline = time.time() + wait
    while time.time() < deadline:
        if not probe(int(port), timeout=0.5):
            return True
        time.sleep(0.1)
    return False


def status_info(cfg: Path = None) -> dict:
    """What `daemon status` prints. The key is never part of it."""
    cfg = cfg or config_dir()
    state = load_state(cfg) or {}
    path = cfg / STATE_FILE
    mode = oct(path.stat().st_mode & 0o777) if path.exists() else None
    return {
        "running": daemon_running(cfg), "port": state.get("port"), "pid": state.get("pid"),
        STATE_SESSIONS_KEY: state.get(STATE_SESSIONS_KEY), "config_file": str(path), "config_mode": mode,
        "key_set": bool(state.get(KEY_FIELD)),
    }
